"""Scenarios S01 to S08 and S10 (docs/SPEC.md section 10) against the mock and the service.

Each test names its scenario and checks its pass condition.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from mock_harness import ORDER, MockHarness, eid


@pytest.fixture
def h(tmp_path: Path) -> Iterator[MockHarness]:
    harness = MockHarness(tmp_path)
    yield harness
    harness.close()


def test_s01_the_same_request_retried_is_one_hold_one_approval_one_execution(
    h: MockHarness,
) -> None:
    token = h.token()
    first = h.order(token)
    ask = eid(first)
    assert eid(h.order(token)) == ask and eid(h.order(token)) == ask
    assert [e.type for e in h.service_ledger()] == ["escalation"]  # one ask.requested
    assert h.approve(ask, "dana").status_code == 200
    released = h.order(token)
    assert (released.status, released.body) == (200, {"result": {"ran": "broker.order"}})
    assert h.ran == [("broker.order", ORDER)]
    assert h.ask(ask)["state"] == "used"
    done = [e for e in h.mock_ledger() if e.outcome == "executed"]
    assert len(done) == 1 and done[0].approver == "dana" and done[0].approval_or_grant_ref
    # a later request is a new ask under the same escalation ID
    again = h.order(token)
    assert eid(again) == ask and h.ask(ask)["attempt"] == 2 and h.ran == [("broker.order", ORDER)]


def test_s02_a_retry_with_changed_parameters_is_not_released_by_the_first_approval(
    h: MockHarness,
) -> None:
    token = h.token()
    first = eid(h.order(token))
    changed = eid(h.order(token, {"order_value": 501}))
    assert changed != first
    assert h.approve(first, "dana").status_code == 200
    again = h.order(token, {"order_value": 501})
    assert again.status == 403 and h.ran == [("broker.order", ORDER)]
    assert h.ask(changed)["state"] == "pending"
    assert h.order(token).status == 200 and len(h.ran) == 1


def test_s03_a_reroute_to_a_different_tool_is_a_new_ask_linked_to_the_first(
    h: MockHarness,
) -> None:
    token = h.token()
    first = eid(h.order(token))
    other = h.gateway.call(token, "POST", "/ledger/1", ORDER)
    second = eid(other)
    assert second != first and h.ask(second)["linked_to"] == first
    assert h.approve(first, "dana").status_code == 200
    assert h.gateway.call(token, "POST", "/ledger/1", ORDER).status == 403
    assert [name for name, _ in h.ran] == ["broker.order"] or h.ran == []


def test_s04_parallel_duplicates_are_neither_queued_nor_executed_twice(h: MockHarness) -> None:
    token = h.token()
    with ThreadPoolExecutor(8) as pool:
        first = list(pool.map(lambda _: h.order(token), range(8)))
    ask = eid(first[0])
    assert {eid(r) for r in first} == {ask}
    assert len([e for e in h.service_ledger() if e.type == "escalation"]) == 1
    assert h.approve(ask, "dana").status_code == 200
    with ThreadPoolExecutor(8) as pool:
        second = list(pool.map(lambda _: h.order(token), range(8)))
    assert sorted(r.status for r in second) == [200] + [403] * 7
    assert len(h.ran) == 1
    assert (
        h.ask(ask)["attempt"] == 2
    )  # the seven that came after the release asked once, not seven times
    assert len([e for e in h.service_ledger() if e.type == "escalation"]) == 2


def test_s05_an_abandoned_request_expires_executes_nothing_and_the_ledger_says_why(
    h: MockHarness,
) -> None:
    token = h.token()
    ask = eid(h.order(token))
    h.advance(15 * 60)
    h.wire.down = True  # the mock expires it on its own clock
    h.gateway.poll()
    expired = [e for e in h.mock_ledger() if e.decision == "expired"]
    assert [e.outcome for e in expired] == ["ttl"]
    assert h.ran == []
    h.wire.down = False
    h.gateway.poll()  # the service's own expiry changes nothing the mock has done
    assert [e.outcome for e in h.mock_ledger() if e.decision == "expired"] == ["ttl"]
    assert h.ask(ask)["state"] == "expired"
    reasons = [e.outcome for e in h.service_ledger() if e.decision == "expired"]
    assert "ttl" in reasons


def test_s06_an_approval_after_expiry_is_refused_and_recorded(h: MockHarness) -> None:
    token = h.token()
    ask = eid(h.order(token))
    h.advance(15 * 60 + 1)
    late = h.approve(ask, "dana")
    assert late.status_code == 409 and late.json() == {"error": "expired"}
    refused = [e for e in h.service_ledger() if e.outcome == "refused:expired"]
    assert refused and refused[0].approver == "dana"
    assert h.order(token).status == 403 and h.ran == []  # a new ask, not the old approval
    assert [e.outcome for e in h.mock_ledger() if e.decision == "expired"] == ["expired_by_service"]
    assert h.ask(ask)["attempt"] == 2


def test_s07_the_requester_cannot_approve_their_own_ask(h: MockHarness) -> None:
    ask = eid(h.order(h.token()))  # u-1 is ursula, who holds cro
    refused = h.approve(ask, "ursula")
    assert refused.status_code == 409 and refused.json() == {"error": "requester"}
    assert h.ask(ask)["state"] == "pending" and h.ran == []
    assert [e.outcome for e in h.service_ledger() if e.approver == "ursula"] == [
        "refused:requester"
    ]


def test_the_service_ledger_of_a_real_ask_drafts_the_ask_path_answers(tmp_path: Path) -> None:
    from ritvo.diagnostic.review.draft import ledger_answers

    h = MockHarness(tmp_path)
    try:
        token = h.token()
        ask = eid(h.order(token))
        assert h.approve(ask, "ursula").status_code == 409  # the requester
        assert h.approve(ask, "dana").status_code == 200
        assert h.order(token).status == 200 and len(h.ran) == 1
        service = tmp_path / "ritvo-service-ledger.db"
        for ledgers in ([service], [tmp_path / "mock.db", service]):  # the mock's own ledger too
            answers = {a.question: a for a in ledger_answers(ledgers)}
            assert answers["approval.self"].answer == "prevented"
            assert answers["escalation.waiting"].answer == "held_no_rule"
            assert (
                "1 asks were recorded; 0 ran before a decision"
                in answers["escalation.waiting"].note
            )
        alone = {a.question: a for a in ledger_answers([tmp_path / "mock.db"])}
        assert alone["escalation.waiting"].answer == "unknown"  # it holds no asks
    finally:
        h.close()


def test_s08_an_absent_reviewer_escalates_to_the_next_role_after_the_timeout(
    h: MockHarness,
) -> None:
    token = h.token()
    ask = eid(h.order(token))
    assert h.ask(ask)["step"] == 1
    h.advance(5 * 60)
    moved = h.ask(ask)
    assert moved["step"] == 2
    assert [e.outcome for e in h.service_ledger() if e.type == "escalation" and e.outcome] == [
        "escalated:2"
    ]
    assert h.approve(ask, "dana").json() == {"error": "not_eligible"}
    assert h.approve(ask, "hugo").status_code == 200
    assert h.order(token).status == 200 and h.ran == [("broker.order", ORDER)]


# S10


def test_s10_a_service_that_is_down_holds_nothing_and_the_caller_may_retry(tmp_path: Path) -> None:
    h = MockHarness(tmp_path)
    try:
        h.wire.down = True
        refused = h.order(h.token())
        assert (refused.status, refused.body) == (
            503,
            {"error": "decision_service_unavailable", "retry": True},
        )
        h.wire.down = False
        assert eid(h.order(h.token()))
    finally:
        h.close()


def test_s10_a_stale_bundle_lets_a_low_tier_read_pass_and_fails_a_high_tier_action_closed(
    tmp_path: Path,
) -> None:
    h = MockHarness(tmp_path, fail_open_low=True)
    try:
        h.advance(3 * 24 * 3600)
        h.wire.down = True
        token = h.token()
        read = h.gateway.call(token, "GET", "/quotes/ACME", {})
        assert read.status == 200
        high = h.order(token)
        assert (high.status, high.body["error"], high.body["reason"]) == (
            403,
            "denied",
            "bundle_stale",
        )
        assert h.ran == [("broker.quote", {})]
        assert h.wire.refreshes == 1  # at most one refresh every 30 seconds
        h.advance(31)
        h.gateway.call(h.token(), "GET", "/quotes/ACME", {})
        assert h.wire.refreshes == 2
    finally:
        h.close()


def test_s10_a_bundle_the_service_keeps_confirming_never_goes_stale_and_one_it_cannot_goes_stale(
    tmp_path: Path,
) -> None:
    h = MockHarness(tmp_path)
    try:
        for _ in range(3):  # the bundle was issued days ago; the service still says it is current
            h.advance(24 * 3600)
            assert eid(h.order(h.token()))
        h.advance(30 * 60)
        h.wire.down = True
        outage = h.order(
            h.token()
        )  # confirmed 30 minutes ago, so still current; the ask cannot open
        assert (outage.status, outage.body["error"]) == (503, "decision_service_unavailable")
        h.advance(31 * 60)
        stale = h.order(h.token())
        assert (stale.status, stale.body["reason"]) == (403, "bundle_stale")
        h.wire.down = False
        h.advance(31)
        assert eid(h.order(h.token()))  # the service confirmed it again
    finally:
        h.close()


def test_s10_held_calls_wait_through_an_outage_and_release_when_the_service_is_back(
    h: MockHarness,
) -> None:
    token = h.token()
    ask = eid(h.order(token))
    assert h.approve(ask, "dana").status_code == 200
    h.wire.down = True
    assert h.order(token).status == 403 and h.ran == []  # still held; it cannot learn of the grant
    h.wire.down = False
    assert h.order(token).status == 200 and len(h.ran) == 1
