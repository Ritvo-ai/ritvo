"""Scenarios S11 to S21 (docs/SPEC.md section 10) against the MCP middleware and the service.

Each test names its scenario and checks its pass condition.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from harness import Harness, body

ORDER = {"order_value": 500}


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    harness = Harness(tmp_path)
    yield harness
    harness.close()


def ask(h: Harness, token: str, tool: str = "broker.order", args: Any = None) -> str:
    """Make a call that is an ask and return its escalation ID, once the service has it."""
    result = h.call(token, tool, ORDER if args is None else args)
    assert body(result)["error"] == "authority_required", result
    eid = str(body(result)["escalation_id"])
    h.wait_for_ask(eid)
    return eid


def approved(h: Harness, token: str, approver: str = "dana") -> str:
    eid = ask(h, token)
    response = h.approve(eid, approver)
    assert response.status_code == 200, response.text
    return eid


# The path itself


def test_an_approved_ask_releases_the_retry_once(h: Harness) -> None:
    token = h.token()
    eid = approved(h, token)
    result = h.call(token, "broker.order", ORDER)
    assert result["isError"] is False and h.ran == [("broker.order", ORDER)]
    h.wait_for_state(eid, "used")
    entry = [e for e in h.ep_ledger() if e.type == "grant"][-1]
    assert entry.outcome == "accepted" and entry.approver == "dana"


def test_a_rejected_request_is_refused_for_the_ttl_with_no_new_ask(h: Harness) -> None:
    token = h.token()
    eid = ask(h, token)
    response = h.as_approver(
        "dana", "POST", f"/v1/asks/{eid}/resolve", {"outcome": "reject", "rationale": None}
    )
    assert response.status_code == 200
    h.advance(60)
    result = h.call(token, "broker.order", ORDER)
    assert body(result) == {"error": "denied", "reason": "rejected"} and h.ran == []
    assert [e.outcome for e in h.ep_ledger() if e.outcome == "rejected"] == ["rejected"]
    assert h.service.asks.get(eid, h.clock[0])["attempt"] == 1  # type: ignore[index]
    h.advance(15 * 60)  # the ttl has passed since the rejection
    again = h.call(token, "broker.order", ORDER)
    assert body(again)["error"] == "authority_required"
    h.wait_for_state(eid, "pending")
    assert h.service.asks.get(eid, h.clock[0])["attempt"] == 2  # type: ignore[index]


# S11


def test_s11_owner_approves_their_own_agents_request_for_a_user(h: Harness) -> None:
    eid = ask(h, h.token())
    response = h.approve(eid, "alice")  # alice owns acme.research and holds cro
    assert response.status_code == 409 and response.json() == {"error": "owner_of_agent"}
    assert h.service.asks.get(eid, h.clock[0])["state"] == "pending"  # type: ignore[index]
    refused = [e for e in h.service.ledger.entries() if e.entry.outcome == "refused:owner_of_agent"]
    assert refused and refused[0].entry.approver == "alice"


def test_s11_the_requester_cannot_approve_either(h: Harness) -> None:
    eid = ask(h, h.token())  # u-1 is ursula, who holds cro
    response = h.approve(eid, "ursula")
    assert response.status_code == 409 and response.json() == {"error": "requester"}


# S12


def test_s12_a_hop_that_widens_scopes_is_flagged_handled_by_tier_and_logged(h: Harness) -> None:
    earlier = [
        {
            "boundary": "edge",
            "audience": "agent-platform",
            "scopes": ["orders:read"],
            "token_ref": "sha256:" + "e" * 64,
        }
    ]
    token = h.token(chain=earlier)  # this hop adds orders:write
    high = h.call(token, "broker.order", ORDER)
    assert body(high) == {"error": "denied", "reason": "scope_widened"}
    low = h.call(token, "broker.quote")
    assert low["isError"] is False
    entry = h.ep_ledger()[0]
    assert "scope_widened" in entry.flags and len(entry.principal.chain) == 2
    assert entry.principal.chain[0].audience == "agent-platform"


# S13


def test_s13_a_token_that_expires_while_the_ask_is_open_cannot_be_released(h: Harness) -> None:
    first = h.token(exp=int(h.clock[0]) + 60)
    eid = approved(h, first)
    h.advance(61)
    assert body(h.call(first, "broker.order", ORDER)) == {
        "error": "invalid_token",
        "reason": "expired",
    }
    second = h.token()
    result = h.call(second, "broker.order", ORDER)
    assert body(result)["error"] == "authority_required" and h.ran == []
    why = [e for e in h.ep_ledger() if e.type == "grant"]
    assert why and why[-1].outcome == "refused:grant_mismatch"
    new = str(body(result)["escalation_id"])
    assert new != eid and h.wait_for_ask(new)["linked_to"] == eid


# S14


def test_s14_same_agent_two_users_are_two_requests(h: Harness) -> None:
    u1, u2 = h.token(sub="u-1"), h.token(sub="u-2")
    for_u1, for_u2 = ask(h, u1), ask(h, u2)
    assert for_u1 != for_u2
    assert h.approve(for_u1, "dana").status_code == 200
    assert body(h.call(u2, "broker.order", ORDER))["error"] == "authority_required"
    assert h.ran == []
    assert h.call(u1, "broker.order", ORDER)["isError"] is False
    assert h.ran == [("broker.order", ORDER)]
    assert h.service.asks.get(for_u2, h.clock[0])["state"] == "pending"  # type: ignore[index]


# S15


def test_s15_unattended_request_with_no_registered_owner_is_refused(h: Harness) -> None:
    token = h.token(sub="acme.unregistered", act=None)
    result = h.call(token, "broker.quote")
    assert body(result)["error"] == "denied" and h.ran == []
    entry = h.ep_ledger()[0]
    assert entry.principal.mode == "unattended" and "no_owner" in entry.flags


# S16


def test_s16_a_token_for_another_audience_is_refused(h: Harness) -> None:
    assert h.call(h.token(aud="another-mcp"), "broker.quote") == {"http_status": 401}
    assert h.ran == [] and h.ep_ledger() == []


# S17


def test_s17_a_grant_used_twice_is_refused_the_second_time(h: Harness) -> None:
    token = h.token()
    eid = approved(h, token)
    assert h.call(token, "broker.order", ORDER)["isError"] is False
    grant = h.grant_token(eid)
    again = h.call(token, "broker.order", ORDER, grant=grant)
    assert body(again) == {"error": "grant_refused", "reason": "grant_used"}
    retry = h.call(token, "broker.order", ORDER)
    assert body(retry)["error"] == "authority_required"
    assert h.ran == [("broker.order", ORDER)]


# S18


def test_s18_an_expired_grant_is_refused(h: Harness) -> None:
    token = h.token()
    eid = approved(h, token)
    grant = h.grant_token(eid)
    h.advance(15 * 60)
    result = h.call(token, "broker.order", ORDER, grant=grant)
    assert body(result) == {"error": "grant_refused", "reason": "grant_expired"}
    held = h.call(token, "broker.order", ORDER)
    assert body(held)["error"] == "authority_required" and h.ran == []


# S19


def test_s19_a_grant_for_other_parameters_or_another_tool_is_refused(h: Harness) -> None:
    token = h.token()
    eid = approved(h, token)
    grant = h.grant_token(eid)
    changed = h.call(token, "broker.order", {"order_value": 600}, grant=grant)
    assert body(changed) == {"error": "grant_refused", "reason": "grant_mismatch"}
    other_tool = h.call(token, "ledger.adjust", {}, grant=grant)
    assert body(other_tool) == {"error": "grant_refused", "reason": "grant_mismatch"}
    held = h.call(token, "broker.order", {"order_value": 600})
    assert body(held)["error"] == "authority_required" and h.ran == []
    new = str(body(held)["escalation_id"])
    assert h.wait_for_ask(new)["linked_to"] == eid


# S20


def test_s20_a_tampered_signature_is_refused(h: Harness) -> None:
    token = h.token()
    eid = approved(h, token)
    head, payload, signature = h.grant_token(eid).split(".")
    tampered = f"{head}.{payload}.{signature[:-2]}{'AA' if signature[-2:] != 'AA' else 'BB'}"
    result = h.call(token, "broker.order", ORDER, grant=tampered)
    assert body(result) == {"error": "grant_refused", "reason": "grant_bad_signature"}
    assert h.ran == []


# S21


def test_s21_decision_service_down_after_approval(h: Harness) -> None:
    token = h.token()
    approved(h, token)
    runtime = h.protection.runtime
    assert runtime.fetch_decisions() == 1  # the grant is held before the outage

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    runtime.service = httpx.Client(transport=httpx.MockTransport(down), base_url="http://x")
    runtime._last_fetch = -1e9
    assert h.call(token, "broker.order", ORDER)["isError"] is False
    new_ask = h.call(token, "broker.order", {"order_value": 700})
    assert body(new_ask)["error"] == "authority_required"
    assert h.call(token, "broker.quote")["isError"] is False  # low tier is not an ask
    assert h.ran == [("broker.order", ORDER), ("broker.quote", {"order_value": None})]


# Ladders through the service


def test_an_unanswered_ask_moves_up_and_only_the_new_step_may_decide(h: Harness) -> None:
    eid = ask(h, h.token(), "ledger.adjust", {})
    h.advance(5 * 60)
    response = h.approve(eid, "olga", rationale=None)
    assert response.status_code == 409 and response.json() == {"error": "not_eligible"}
    assert h.approve(eid, "fin", rationale=None).status_code == 200


def test_the_approver_list_shows_what_each_may_decide(h: Harness) -> None:
    ask(h, h.token())
    mine = h.as_approver("dana", "GET", "/v1/asks").json()["asks"]
    assert len(mine) == 1 and mine[0]["tier"] == "high"
    assert h.as_approver("olga", "GET", "/v1/asks").json() == {"asks": []}


def test_an_unsigned_or_unknown_approver_is_refused(h: Harness) -> None:
    eid = ask(h, h.token())
    assert h.http.get(f"/v1/asks/{eid}").status_code == 401
    forged = h.http.post(
        f"/v1/asks/{eid}/resolve",
        json={"outcome": "approve", "rationale": "x"},
        headers={"Ritvo-Approver": "dana", "Ritvo-Timestamp": "1", "Ritvo-Signature": "AA"},
    )
    assert forged.status_code == 401
