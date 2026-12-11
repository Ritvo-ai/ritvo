"""The ask lifecycle (docs/SPEC.md sections 5.2 and 5.4)."""

from pathlib import Path
from typing import Any

import pytest
from conftest import make_stack

from ritvo.adapter_contract.bundle import new_seed, private_key
from ritvo.adapter_contract.fingerprint import (
    escalation_id,
    parameter_hash,
    principal_digest,
    request_fingerprint,
)
from ritvo.adapter_contract.grant import grant_key_id, verify_grant
from ritvo.adapter_contract.messages import AskRequested
from ritvo.adapter_contract.principal import Principal
from ritvo.governance_os.escalation.asks import Asks, ResolveError
from ritvo.ledger.store import Ledger

T0 = 1_790_000_000.0
ROLES = {
    "policy_author": "alice",
    "escalation_reviewer": "bob",
    "desk_head": "dana",
    "head_of_trading": "hugo",
    "cro": ["carla", "ursula"],
    "category_owner": "cat",
    "finance": "fin",
    "ops_lead": "olga",
}


def edit(data: dict[str, Any]) -> None:
    data["roles"] = {**ROLES, "cool_off_minutes": 60}
    data["ladders"] = {
        "low": ["ops_lead"],
        "medium": ["ops_lead", "finance"],
        "high": ["category_owner", "finance"],
        "timeout_minutes": 5,
    }
    data["people"] = [{"id": "ursula", "subjects": [{"issuer": "corp-idp", "id": "u-1"}]}]
    data["tools"].append({"id": "ops.restart", "tier": "low", "approval_ttl_minutes": 60})
    for tool in data["tools"]:
        if tool["id"] == "ledger.adjust":
            tool["approval_ttl_minutes"] = 60


def principal(subject: str | None = "u-1", token_ref: str = "sha256:" + "1" * 64) -> Principal:
    return Principal.model_validate(
        {
            "mode": "attended" if subject else "unattended",
            "subject": {"id": subject, "issuer": "corp-idp"} if subject else None,
            "actor": {"id": "acme.research", "platform": None},
            "owner": "alice",
            "chain": [
                {"boundary": "mcp", "audience": "demo-mcp", "scopes": [], "token_ref": token_ref}
            ],
        }
    )


def message(
    tool: str = "broker.order",
    parameters: dict[str, Any] | None = None,
    who: Principal | None = None,
    event: str = "evt-1",
    source: str = "demo-mcp",
) -> AskRequested:
    who = who or principal()
    params = {"order_value": 500} if parameters is None else parameters
    return AskRequested(
        contract_version="0.2",
        type="ask.requested",
        event_id=event,
        timestamp="2026-11-30T10:00:00Z",
        source=source,
        request_fingerprint=request_fingerprint(who, tool, "tools/call", params),
        principal=who,
        boundary="mcp",
        tool=tool,
        action="tools/call",
        parameter_hash=parameter_hash(params),
        parameters=params,
        body_ref=None,
        policy_version=1,
        trace_id=None,
        linked_to=None,
    )


class World:
    def __init__(self, tmp_path: Path, change: Any = None) -> None:
        def both(data: dict[str, Any]) -> None:
            edit(data)
            if change is not None:
                change(data)

        self.config = make_stack(tmp_path, edit=both).config
        self.seed = new_seed()
        self.ledger = Ledger(tmp_path / "service-ledger.db")
        self.asks = Asks(tmp_path / "asks.db", self.config, self.ledger, lambda: self.seed)
        public = private_key(self.seed).public_key()
        self.keys = {grant_key_id(public): public}

    def entries(self) -> list[Any]:
        return [e.entry for e in self.ledger.entries()]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# Opening, joining, linking


def test_an_ask_opens_pending_at_step_one_with_the_band_ladder(world: World) -> None:
    eid = world.asks.open(message(parameters={"order_value": 500}), T0)
    ask = world.asks.get(eid, T0)
    assert ask is not None
    assert (ask["state"], ask["step"], ask["tier"]) == ("pending", 1, "high")
    assert ask["ladder"] == ["desk_head", "head_of_trading", "cro"]
    assert ask["parameters"] == {"order_value": 500}


@pytest.mark.parametrize(
    ("parameters", "ladder"),
    [
        ({"order_value": 10000}, ["desk_head", "head_of_trading", "cro"]),
        ({"order_value": 10001}, ["head_of_trading", "cro"]),
        ({"order_value": 90000}, ["cro"]),
        ({}, ["cro"]),
        ({"order_value": "lots"}, ["cro"]),
    ],
)
def test_the_band_is_chosen_by_the_parameter(
    world: World, parameters: dict[str, Any], ladder: list[str]
) -> None:
    eid = world.asks.open(message(parameters=parameters), T0)
    assert world.asks.get(eid, T0)["ladder"] == ladder  # type: ignore[index]


def test_the_escalation_id_covers_the_fingerprint_and_the_token(world: World) -> None:
    sent = message()
    eid = world.asks.open(sent, T0)
    assert eid == escalation_id(sent.request_fingerprint, principal_digest(sent.principal))
    assert eid.startswith("esc-") and len(eid) == 16


def test_the_same_request_joins_the_ask(world: World) -> None:
    first = world.asks.open(message(event="e1"), T0)
    second = world.asks.open(message(event="e2"), T0 + 10)
    assert first == second
    assert len(world.asks.pending_for("dana", T0 + 10)) == 1


def test_an_ask_that_has_ended_is_asked_again_as_the_next_attempt(world: World) -> None:
    eid = world.asks.open(message(event="e1"), T0)
    assert world.asks.get(eid, T0)["attempt"] == 1  # type: ignore[index]
    world.asks.sweep(T0 + 15 * 60)  # the ttl passes
    assert world.asks.get(eid, T0 + 15 * 60)["state"] == "expired"  # type: ignore[index]
    assert world.asks.open(message(event="e2"), T0 + 15 * 60) == eid
    second = world.asks.get(eid, T0 + 15 * 60)
    assert second is not None and (second["attempt"], second["state"]) == (2, "pending")
    assert second["linked_to"] is None  # the earlier attempt has ended
    # the ask of attempt 2 is answered by its own decision, and its entries are its own
    world.asks.resolve(eid, "dana", "approve", "ok", T0 + 15 * 60 + 1)
    assert world.entries()[-1].event_id == f"{eid}:2:approved"
    ids = [i["message"]["event_id"] for i in world.asks.decisions_after("demo-mcp", 0)[0]]
    assert ids == [f"dec-{eid}", f"dec-{eid}:2"]


def test_a_used_ask_is_asked_again_as_the_next_attempt(world: World) -> None:
    eid = world.asks.open(message(event="e1"), T0)
    done = world.asks.resolve(eid, "dana", "approve", "ok", T0)
    world.asks.grant_used(done["grant_id"], T0)
    assert world.asks.open(message(event="e2"), T0 + 1) == eid
    assert world.asks.get(eid, T0 + 1)["attempt"] == 2  # type: ignore[index]


def test_a_rejected_request_joins_the_rejected_ask_for_the_ttl_then_asks_again(
    world: World,
) -> None:
    eid = world.asks.open(message(event="e1"), T0)
    world.asks.resolve(eid, "dana", "reject", None, T0 + 60)
    assert world.asks.open(message(event="e2"), T0 + 60 + 15 * 60 - 1) == eid
    assert world.asks.get(eid, T0)["attempt"] == 1  # type: ignore[index]
    assert world.asks.get(eid, T0)["state"] == "rejected"  # type: ignore[index]
    assert world.asks.open(message(event="e3"), T0 + 60 + 15 * 60) == eid
    assert world.asks.get(eid, T0)["attempt"] == 2  # type: ignore[index]


def test_an_approved_ask_whose_grant_is_unused_is_joined(world: World) -> None:
    eid = world.asks.open(message(event="e1"), T0)
    world.asks.resolve(eid, "dana", "approve", "ok", T0)
    world.asks.open(message(event="e2"), T0 + 1)
    assert world.asks.get(eid, T0 + 1)["attempt"] == 1  # type: ignore[index]


def test_a_new_token_opens_a_new_ask_linked_to_the_first(world: World) -> None:
    first = world.asks.open(message(), T0)
    second = world.asks.open(message(who=principal(token_ref="sha256:" + "2" * 64)), T0 + 1)
    assert first != second
    assert world.asks.get(second, T0 + 1)["linked_to"] == first  # type: ignore[index]
    assert world.asks.get(first, T0 + 1)["state"] == "pending"  # type: ignore[index]


def test_changed_parameters_or_another_tool_link_to_the_open_ask(world: World) -> None:
    first = world.asks.open(message(parameters={"order_value": 1}), T0)
    second = world.asks.open(message(parameters={"order_value": 2}), T0 + 1)
    third = world.asks.open(message(tool="ledger.adjust", parameters={}), T0 + 2)
    assert world.asks.get(second, T0 + 2)["linked_to"] == first  # type: ignore[index]
    assert world.asks.get(third, T0 + 2)["linked_to"] == second  # type: ignore[index]


def test_two_users_are_never_folded_or_linked(world: World) -> None:
    first = world.asks.open(message(), T0)
    second = world.asks.open(message(who=principal(subject="u-2")), T0)
    assert first != second
    assert world.asks.get(second, T0)["linked_to"] is None  # type: ignore[index]


def test_an_unmatched_subject_is_warned_above_low(world: World) -> None:
    eid = world.asks.open(message(who=principal(subject="u-9")), T0)
    assert world.asks.get(eid, T0)["warnings"] == ["subject_unmatched"]  # type: ignore[index]
    low = world.asks.open(message(tool="ops.restart", who=principal(subject="u-9")), T0)
    assert world.asks.get(low, T0)["warnings"] == []  # type: ignore[index]


def test_an_unknown_tool_is_high(world: World) -> None:
    eid = world.asks.open(message(tool="mystery.tool", parameters={}), T0)
    ask = world.asks.get(eid, T0)
    assert ask["tier"] == "high" and ask["ladder"] == ["category_owner", "finance"]  # type: ignore[index]


def test_an_ask_with_no_usable_ladder_expires_at_once(tmp_path: Path) -> None:
    def no_holders(data: dict[str, Any]) -> None:
        data["roles"] = {"policy_author": "alice"}

    world = World(tmp_path, no_holders)
    eid = world.asks.open(message(), T0)
    assert world.asks.get(eid, T0)["state"] == "expired"  # type: ignore[index]
    items, _ = world.asks.decisions_after("demo-mcp", 0)
    assert items[0]["message"]["outcome"] == "expire"
    assert world.entries()[-1].outcome == "no_ladder"


# Timeouts and expiry


def test_an_unanswered_step_moves_up_after_its_timeout(world: World) -> None:
    eid = world.asks.open(message(tool="ledger.adjust", parameters={}), T0)
    assert world.asks.get(eid, T0 + 299)["step"] == 1  # type: ignore[index]
    ask = world.asks.get(eid, T0 + 300)
    assert ask["step"] == 2 and ask["state"] == "pending"  # type: ignore[index]
    moved = [e for e in world.entries() if e.type == "escalation"]
    assert moved[-1].outcome == "escalated:2" and moved[-1].triggering_rule == "timeout"
    assert moved[-1].event_id == f"{eid}:step-2"


def test_an_earlier_role_cannot_decide_after_the_ask_moves_up(world: World) -> None:
    eid = world.asks.open(message(tool="ledger.adjust", parameters={}), T0)
    world.asks.sweep(T0 + 300)
    with pytest.raises(ResolveError) as caught:
        world.asks.resolve(eid, "olga", "approve", None, T0 + 301)
    assert caught.value.code == "not_eligible"
    assert world.asks.resolve(eid, "fin", "approve", None, T0 + 301)["state"] == "approved"


def test_the_last_step_timing_out_expires_the_ask(world: World) -> None:
    eid = world.asks.open(message(tool="ledger.adjust", parameters={}), T0)
    ask = world.asks.get(eid, T0 + 600)
    assert ask["state"] == "expired"  # type: ignore[index]
    assert world.entries()[-1].outcome == "ladder_exhausted"


def test_the_ttl_expires_an_ask_before_the_ladder(world: World) -> None:
    eid = world.asks.open(message(), T0)  # 15 minute TTL, three 5 minute steps
    assert world.asks.get(eid, T0 + 899)["step"] == 3  # type: ignore[index]
    assert world.asks.get(eid, T0 + 900)["state"] == "expired"  # type: ignore[index]
    assert world.entries()[-1].outcome == "ttl"


def test_an_approval_after_expiry_is_refused_and_recorded(world: World) -> None:
    eid = world.asks.open(message(), T0)
    with pytest.raises(ResolveError) as caught:
        world.asks.resolve(eid, "carla", "approve", "fine", T0 + 901)
    assert caught.value.code == "expired"
    last = world.entries()[-1]
    assert last.outcome == "refused:expired" and last.approver == "carla"


# Who may decide


def test_a_later_role_may_decide_early(world: World) -> None:
    eid = world.asks.open(message(), T0)
    done = world.asks.resolve(eid, "carla", "approve", "within limits", T0 + 5)
    assert done["state"] == "approved"
    token = world.asks._load(eid)["grant"]  # type: ignore[index]
    assert verify_grant(token, world.keys).ladder_step == 3


def test_someone_off_the_ladder_is_not_eligible(world: World) -> None:
    eid = world.asks.open(message(), T0)
    with pytest.raises(ResolveError) as caught:
        world.asks.resolve(eid, "bob", "approve", "x", T0)
    assert caught.value.code == "not_eligible"


def test_the_agents_owner_cannot_approve_above_low(tmp_path: Path) -> None:
    def owner_is_cro(data: dict[str, Any]) -> None:
        data["roles"]["cro"] = ["alice"]

    world = World(tmp_path, owner_is_cro)
    eid = world.asks.open(message(), T0)
    with pytest.raises(ResolveError) as caught:
        world.asks.resolve(eid, "alice", "approve", "mine", T0)
    assert caught.value.code == "owner_of_agent"


def test_the_requester_cannot_approve_above_low_through_people(world: World) -> None:
    eid = world.asks.open(message(), T0)  # u-1 is ursula, who holds cro
    with pytest.raises(ResolveError) as caught:
        world.asks.resolve(eid, "ursula", "approve", "mine", T0)
    assert caught.value.code == "requester"


def test_the_requester_is_also_matched_by_id(tmp_path: Path) -> None:
    def subject_is_person(data: dict[str, Any]) -> None:
        data["roles"]["cro"] = ["u-7"]

    world = World(tmp_path, subject_is_person)
    eid = world.asks.open(message(who=principal(subject="u-7")), T0)
    with pytest.raises(ResolveError) as caught:
        world.asks.resolve(eid, "u-7", "approve", "mine", T0)
    assert caught.value.code == "requester"


def test_the_low_tier_has_no_separation_of_duties(tmp_path: Path) -> None:
    def owner_runs_ops(data: dict[str, Any]) -> None:
        data["roles"]["ops_lead"] = ["alice"]

    world = World(tmp_path, owner_runs_ops)
    eid = world.asks.open(message(tool="ops.restart", parameters={}), T0)
    assert world.asks.resolve(eid, "alice", "approve", None, T0)["state"] == "approved"


def test_a_high_approval_needs_a_rationale(world: World) -> None:
    eid = world.asks.open(message(), T0)
    for rationale in (None, "   "):
        with pytest.raises(ResolveError) as caught:
            world.asks.resolve(eid, "dana", "approve", rationale, T0)
        assert caught.value.code == "rationale_required"
    assert world.asks.resolve(eid, "dana", "reject", None, T0)["state"] == "rejected"


def test_a_rationale_over_2000_characters_is_refused(world: World) -> None:
    eid = world.asks.open(message(), T0)
    with pytest.raises(ValueError):
        world.asks.resolve(eid, "dana", "approve", "x" * 2001, T0)


def test_a_resolved_ask_is_not_open(world: World) -> None:
    eid = world.asks.open(message(), T0)
    world.asks.resolve(eid, "dana", "reject", None, T0)
    with pytest.raises(ResolveError) as caught:
        world.asks.resolve(eid, "hugo", "approve", "x", T0)
    assert caught.value.code == "not_open"
    with pytest.raises(ResolveError) as missing:
        world.asks.resolve("esc-000000000000", "hugo", "approve", "x", T0)
    assert missing.value.code == "not_found"


def test_pending_for_lists_only_what_a_person_may_decide(world: World) -> None:
    world.asks.open(message(), T0)
    assert len(world.asks.pending_for("dana", T0)) == 1
    assert world.asks.pending_for("bob", T0) == []
    assert world.asks.pending_for("ursula", T0) == []  # the requester


# Approval, grants and decisions


def test_an_approval_mints_a_grant_bound_to_the_ask(world: World) -> None:
    sent = message()
    eid = world.asks.open(sent, T0)
    done = world.asks.resolve(eid, "dana", "approve", "inside the band", T0 + 30)
    token = world.asks._load(eid)["grant"]  # type: ignore[index]
    grant = verify_grant(token, world.keys)
    assert grant.grant_id == done["grant_id"]
    assert grant.request_fingerprint == sent.request_fingerprint
    assert grant.principal_digest == principal_digest(sent.principal)
    assert (grant.approver, grant.ladder_step, grant.audience) == ("dana", 1, "demo-mcp")
    assert done["rationale_ref"].startswith("sha256:") and "rationale" not in done
    entry = world.entries()[-1]
    assert (entry.type, entry.decision, entry.approver) == ("resolution", "approved", "dana")
    assert entry.approval_or_grant_ref == grant.grant_id and entry.event_id == f"{eid}:approved"


def test_decisions_are_fetched_by_their_enforcement_point_only(world: World) -> None:
    mine = world.asks.open(message(), T0)
    other = world.asks.open(message(who=principal(subject="u-2"), source="other-ep"), T0)
    world.asks.resolve(mine, "dana", "approve", "ok", T0)
    world.asks.resolve(other, "dana", "reject", None, T0)
    items, after = world.asks.decisions_after("demo-mcp", 0)
    assert [i["message"]["escalation_id"] for i in items] == [mine]
    assert items[0]["message"]["grant"] and after == items[0]["seq"]
    assert world.asks.decisions_after("demo-mcp", after) == ([], after)


def test_a_used_grant_closes_the_ask(world: World) -> None:
    eid = world.asks.open(message(), T0)
    done = world.asks.resolve(eid, "dana", "approve", "ok", T0)
    world.asks.grant_used(done["grant_id"], T0)
    assert world.asks.get(eid, T0)["state"] == "used"  # type: ignore[index]


def test_an_unused_grant_expires_without_a_decision_message(world: World) -> None:
    eid = world.asks.open(message(), T0)
    world.asks.resolve(eid, "dana", "approve", "ok", T0)
    assert world.asks.get(eid, T0 + 15 * 60)["state"] == "expired"  # type: ignore[index]
    assert world.entries()[-1].outcome == "grant_expired"
    items, _ = world.asks.decisions_after("demo-mcp", 0)
    assert [i["message"]["outcome"] for i in items] == ["approve"]


def test_the_service_ledger_verifies_and_holds_no_rationale(world: World) -> None:
    eid = world.asks.open(message(), T0)
    world.asks.resolve(eid, "dana", "approve", "the secret reason", T0)
    assert world.ledger.verify().ok
    assert "the secret reason" not in "".join(world.ledger.export())


# Cool-off


def _author_is_dana(data: dict[str, Any]) -> None:
    data["roles"]["policy_author"] = "dana"


def _refusal_code(world: World, eid: str, person: str, at: float) -> str:
    with pytest.raises(ResolveError) as caught:
        world.asks.resolve(eid, person, "approve", "checked", at)
    return caught.value.code


def test_a_policy_author_waits_after_the_rules_change(tmp_path: Path) -> None:
    world = World(tmp_path, _author_is_dana)
    world.asks.rules_since(T0 - 59 * 60)
    eid = world.asks.open(message(), T0)
    assert _refusal_code(world, eid, "dana", T0) == "cool_off"
    assert [e.outcome for e in world.entries() if e.approver == "dana"] == ["refused:cool_off"]
    assert world.asks.resolve(eid, "dana", "approve", "checked", T0 + 60)["state"] == "approved"


def test_a_policy_author_may_reject_while_cooling_off(tmp_path: Path) -> None:
    world = World(tmp_path, _author_is_dana)
    eid = world.asks.open(message(), T0)
    assert world.asks.resolve(eid, "dana", "reject", None, T0)["state"] == "rejected"


def test_cool_off_does_not_hold_anyone_else_or_the_low_tier(tmp_path: Path) -> None:
    world = World(tmp_path, _author_is_dana)
    eid = world.asks.open(message(), T0)
    assert world.asks.resolve(eid, "carla", "approve", "checked", T0)["state"] == "approved"

    def author_runs_ops(data: dict[str, Any]) -> None:
        data["roles"]["policy_author"] = "olga"
        data["roles"]["ops_lead"] = ["olga"]

    (tmp_path / "low").mkdir()
    low = World(tmp_path / "low", author_runs_ops)
    eid = low.asks.open(message(tool="ops.restart", parameters={}), T0)
    assert low.asks.resolve(eid, "olga", "approve", None, T0)["state"] == "approved"


def test_the_clock_restarts_only_when_the_rules_change(tmp_path: Path) -> None:
    world = World(tmp_path, _author_is_dana)
    assert world.asks.rules_since(T0) == T0
    assert world.asks.rules_since(T0 + 500) == T0
    again = Asks(tmp_path / "asks.db", world.config, world.ledger, lambda: world.seed)
    assert again.rules_since(T0 + 900) == T0
    changed = world.config.model_copy(update={"bindings": []})
    after = Asks(tmp_path / "asks.db", changed, world.ledger, lambda: world.seed)
    assert after.rules_since(T0 + 1000) == T0 + 1000
    again.close()
    after.close()
