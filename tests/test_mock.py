from pathlib import Path
from typing import Any

import pytest
from conftest import NOW, Stack, make_stack
from fastapi.testclient import TestClient

from ritvo.adapter_contract.bundle import new_seed
from ritvo.adapter_contract.canonical import canonical
from ritvo.adapter_contract.grant import peek
from ritvo.adapter_contract.messages import DecisionResolved, Message
from ritvo.governance_os.grants.mint import mint
from ritvo.governance_os.service.app import create_app
from ritvo.ledger.store import Ledger
from ritvo.mock_control_plane.gateway import MockGateway
from ritvo.mock_control_plane.link import HttpLink


class FakeLink:
    """The mock's connection to the service, recorded and never answered."""

    def __init__(self) -> None:
        self.sent: list[Message] = []

    def send(self, message: Message) -> bool:
        self.sent.append(message)
        return True

    def fetch(self, after: int) -> tuple[list[DecisionResolved], int] | None:
        return [], after

    def refresh_bundle(self) -> bool:
        return False


def _gateway(
    stack: Stack, tmp_path: Path, mode: str = "enforce"
) -> tuple[MockGateway, Ledger, list[Message], list[dict[str, Any]]]:
    ledger = Ledger(tmp_path / "mock.db")
    link = FakeLink()
    sent = link.sent
    calls: list[dict[str, Any]] = []

    def upstream(parameters: dict[str, Any]) -> dict[str, Any]:
        calls.append(parameters)
        return {"filled": True}

    gateway = MockGateway(
        stack.config,
        stack.evaluator(mode),
        ledger,
        {"broker.quote": upstream},
        link,
        clock=lambda: NOW,
    )
    return gateway, ledger, sent, calls


def test_an_allowed_call_reaches_the_upstream(stack: Stack, tmp_path: Path) -> None:
    gateway, ledger, sent, calls = _gateway(stack, tmp_path)
    response = gateway.call(stack.idp.mint(), "GET", "/quotes/ACME", {"symbol": "ACME"})
    assert (response.status, response.body) == (200, {"result": {"filled": True}})
    assert calls == [{"symbol": "ACME"}] and sent == []
    assert ledger.verify().entries == 1


def test_an_ask_is_refused_with_the_standard_body_and_an_event(
    stack: Stack, tmp_path: Path
) -> None:
    gateway, ledger, sent, calls = _gateway(stack, tmp_path)
    response = gateway.call(stack.idp.mint(), "POST", "/orders/1", {"order_value": 100})
    assert response.status == 403
    body = response.body
    assert body["error"] == "authority_required" and body["retry"] is True
    assert body["escalation_id"].startswith("esc-") and body["request_fingerprint"].startswith(
        "sha256:"
    )
    assert body["expires_at"] == "2027-01-15T08:15:00Z"
    assert calls == []
    assert [m.type for m in sent] == ["ask.requested"]
    assert ledger.entries()[0].entry.decision == "ask"


def test_the_same_request_gets_the_same_escalation_id(stack: Stack, tmp_path: Path) -> None:
    gateway, *_ = _gateway(stack, tmp_path)
    first = gateway.call(stack.idp.mint(), "POST", "/orders/1", {"order_value": 100})
    again = gateway.call(stack.idp.mint(), "POST", "/orders/1", {"order_value": 100})
    other = gateway.call(stack.idp.mint(), "POST", "/orders/1", {"order_value": 101})
    assert first.body["escalation_id"] == again.body["escalation_id"] != other.body["escalation_id"]


def test_a_deny_is_refused_with_an_event(stack: Stack, tmp_path: Path) -> None:
    gateway, ledger, sent, _ = _gateway(stack, tmp_path)
    response = gateway.call(stack.idp.mint(act={"sub": "acme.reporting"}), "POST", "/orders/1", {})
    assert (response.status, response.body["error"], response.body["reason"]) == (
        403,
        "denied",
        "authority_gap",
    )
    assert [m.type for m in sent] == ["call.denied"]
    assert ledger.entries()[0].entry.decision == "deny"


def test_a_bad_token_is_a_401_and_nothing_is_written(stack: Stack, tmp_path: Path) -> None:
    gateway, ledger, sent, _ = _gateway(stack, tmp_path)
    response = gateway.call(stack.idp.mint(aud="elsewhere"), "GET", "/quotes/ACME", {})
    assert (response.status, response.body) == (401, {"error": "wrong_audience"})
    assert ledger.entries() == [] and sent == []


def test_an_unknown_route_is_a_404(stack: Stack, tmp_path: Path) -> None:
    gateway, *_ = _gateway(stack, tmp_path)
    assert gateway.call(stack.idp.mint(), "GET", "/nothing", {}).status == 404
    assert gateway.resolve_tool("DELETE", "/quotes/ACME") is None
    assert gateway.resolve_tool("GET", "/quotes/ACME") == "broker.quote"


def test_observe_mode_passes_an_ask_and_records_what_enforce_would_do(
    stack: Stack, tmp_path: Path
) -> None:
    gateway, ledger, sent, _ = _gateway(stack, tmp_path, "observe")
    response = gateway.call(stack.idp.mint(), "POST", "/orders/1", {"order_value": 100})
    assert response.status == 200 and sent == []
    entry = ledger.entries()[0].entry
    assert (entry.mode, entry.decision, entry.would_decide) == ("observe", "allow", "ask")


def test_the_mock_sends_its_events_to_the_service(stack: Stack, tmp_path: Path) -> None:
    key = b"the-hmac-key-of-ep-1-not-real"
    service_ledger = Ledger(tmp_path / "service.db")
    client = TestClient(
        create_app(service_ledger, {"mock-gateway": key}, None, {"keys": []}, clock=lambda: NOW)
    )
    evaluator = stack.evaluator()
    link = HttpLink(client, "mock-gateway", key, evaluator.store, lambda: NOW)  # type: ignore[arg-type]
    ledger = Ledger(tmp_path / "mock.db")
    gateway = MockGateway(stack.config, evaluator, ledger, {}, link, clock=lambda: NOW)
    first = gateway.call(stack.idp.mint(), "POST", "/orders/1", {"order_value": 100})
    gateway.call(stack.idp.mint(act={"sub": "acme.reporting"}), "POST", "/orders/1", {})
    assert first.status == 403
    types = [e.entry.type for e in service_ledger.entries()]
    assert types == ["escalation", "decision"]
    assert service_ledger.verify().ok and canonical({}) == b"{}"


def test_the_mock_stays_crude() -> None:
    """It holds no credentials and does no proxying: its source must not mention them."""
    source = (
        Path(__file__).resolve().parents[1] / "ritvo" / "mock_control_plane" / "gateway.py"
    ).read_text()
    code = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith(("#", '"""'))
    )
    for word in ("httpx", "requests", "keyring", "secret://", "Secrets", "budget"):
        assert word not in code
    assert make_stack is not None and pytest is not None


# Hold and release (docs/SPEC.md section 6.4)


class ScriptedLink(FakeLink):
    """A link whose decisions the test supplies."""

    def __init__(self) -> None:
        super().__init__()
        self.accept = True
        self.pending: list[DecisionResolved] = []
        self.reachable = True

    def send(self, message: Message) -> bool:
        self.sent.append(message)
        return self.accept

    def fetch(self, after: int) -> tuple[list[DecisionResolved], int] | None:
        if not self.reachable:
            return None
        found, self.pending = self.pending, []
        return found, after + len(found)


def _held(
    stack: Stack, tmp_path: Path, clock: list[float]
) -> tuple[MockGateway, ScriptedLink, list[dict[str, Any]], Ledger]:
    ledger = Ledger(tmp_path / "held.db")
    link = ScriptedLink()
    ran: list[dict[str, Any]] = []

    def upstream(parameters: dict[str, Any]) -> dict[str, Any]:
        ran.append(parameters)
        return {"filled": True}

    gateway = MockGateway(
        stack.config,
        stack.evaluator(),
        ledger,
        {"broker.order": upstream},
        link,
        clock=lambda: clock[0],
    )
    return gateway, link, ran, ledger


def _grant(held: Any) -> tuple[Any, str]:
    return mint(
        fingerprint=held["request_fingerprint"],
        digest="sha256:" + "1" * 64,
        tool="broker.order",
        parameter_hash="sha256:" + "2" * 64,
        approver="dana",
        ladder_step=1,
        audience="mock-gateway",
        ttl_minutes=15,
        now=NOW,
        seed=new_seed(),
    )


def _decision(held: Any, outcome: str, at: str = "2027-01-15T08:01:00Z") -> DecisionResolved:
    grant = _grant(held)[1] if outcome == "approve" else None
    return DecisionResolved(
        contract_version="0.2",
        type="decision.resolved",
        event_id="dec-1",
        timestamp=at,
        source="governance-os",
        request_fingerprint=held["request_fingerprint"],
        escalation_id=held["escalation_id"],
        outcome=outcome,  # type: ignore[arg-type]
        approver="dana",
        rationale_ref=None,
        grant=grant,
    )


def test_a_late_approval_is_refused_recorded_and_reported(stack: Stack, tmp_path: Path) -> None:
    clock = [NOW]
    gateway, link, ran, ledger = _held(stack, tmp_path, clock)
    token = stack.idp.mint()
    first = gateway.call(token, "POST", "/orders/1", {"order_value": 100})
    clock[0] += 15 * 60 - 1
    stack.clock[0] = clock[0]
    link.pending = [_decision(first.body, "approve")]
    clock[0] += 2  # the approval is read after the held call's time
    stack.clock[0] = clock[0]
    gateway.poll()
    assert ran == []
    refused = [e.entry for e in ledger.entries() if e.entry.outcome == "refused:late_approval"]
    assert refused and refused[0].approver == "dana"
    expired = [m for m in link.sent if m.type == "request.expired"]
    assert [m.reason for m in expired] == ["late_approval"]


def test_a_decision_for_another_request_is_ignored(stack: Stack, tmp_path: Path) -> None:
    clock = [NOW]
    gateway, link, ran, _ = _held(stack, tmp_path, clock)
    token = stack.idp.mint()
    first = gateway.call(token, "POST", "/orders/1", {"order_value": 100})
    other = {**first.body, "request_fingerprint": "sha256:" + "0" * 64}
    link.pending = [
        _decision(other, "approve"),
        _decision({**first.body, "escalation_id": "esc-x"}, "approve"),
    ]
    gateway.poll()
    assert ran == []
    assert gateway.call(token, "POST", "/orders/1", {"order_value": 100}).status == 403


def test_a_rejection_refuses_the_request_for_the_ttl_then_asks_again(
    stack: Stack, tmp_path: Path
) -> None:
    clock = [NOW]
    gateway, link, _, _ = _held(stack, tmp_path, clock)
    token = stack.idp.mint()
    first = gateway.call(token, "POST", "/orders/1", {"order_value": 100})
    link.pending = [_decision(first.body, "reject", "2027-01-15T08:01:00Z")]
    refused = gateway.call(token, "POST", "/orders/1", {"order_value": 100})
    assert (refused.status, refused.body) == (403, {"error": "denied", "reason": "rejected"})
    assert [m.type for m in link.sent] == ["ask.requested"]
    clock[0] = NOW + 60 + 15 * 60  # 8:16, the ttl after the rejection
    again = gateway.call(token, "POST", "/orders/1", {"order_value": 100})
    assert again.body["error"] == "authority_required"
    assert [m.type for m in link.sent] == ["ask.requested", "ask.requested"]


def test_the_service_expiring_a_held_request_is_recorded(stack: Stack, tmp_path: Path) -> None:
    clock = [NOW]
    gateway, link, ran, ledger = _held(stack, tmp_path, clock)
    token = stack.idp.mint()
    first = gateway.call(token, "POST", "/orders/1", {"order_value": 100})
    link.pending = [_decision(first.body, "expire")]
    gateway.poll()
    assert [e.entry.outcome for e in ledger.entries() if e.entry.decision == "expired"] == [
        "expired_by_service"
    ]
    assert [m.reason for m in link.sent if m.type == "request.expired"] == ["expired_by_service"]
    assert ran == []


def test_a_service_that_does_not_accept_the_ask_holds_nothing(stack: Stack, tmp_path: Path) -> None:
    clock = [NOW]
    gateway, link, _, _ = _held(stack, tmp_path, clock)
    token = stack.idp.mint()
    link.accept = False
    refused = gateway.call(token, "POST", "/orders/1", {"order_value": 100})
    assert (refused.status, refused.body) == (
        503,
        {"error": "decision_service_unavailable", "retry": True},
    )
    link.accept = True
    assert gateway.call(token, "POST", "/orders/1", {"order_value": 100}).status == 403
    assert [m.type for m in link.sent] == ["ask.requested", "ask.requested"]


def test_a_release_runs_the_held_parameters_and_reports_the_grant(
    stack: Stack, tmp_path: Path
) -> None:
    clock = [NOW]
    gateway, link, ran, ledger = _held(stack, tmp_path, clock)
    token = stack.idp.mint()
    first = gateway.call(token, "POST", "/orders/1", {"order_value": 100})
    decision = _decision(first.body, "approve")
    grant = peek(decision.grant or "")
    link.pending = [decision]
    released = gateway.call(token, "POST", "/orders/1", {"order_value": 100})
    assert (released.status, released.body) == (200, {"result": {"filled": True}})
    assert ran == [{"order_value": 100}]
    done = [m for m in link.sent if m.type == "request.executed"]
    assert len(done) == 1 and done[0].grant_id == grant.grant_id and done[0].outcome == "success"
    entry = next(e.entry for e in ledger.entries() if e.entry.outcome == "executed")
    assert entry.approval_or_grant_ref == grant.grant_id
