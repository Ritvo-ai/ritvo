"""Notifications of pending asks (docs/SPEC.md sections 5.2, rule 11, and 6.8)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import make_stack
from pydantic import ValidationError
from test_asks import T0, World, message

from ritvo.adapter_contract.signing import verify
from ritvo.config.schema import ServiceConfig
from ritvo.governance_os.escalation.asks import Asks
from ritvo.governance_os.service.notify import Notifier
from ritvo.governance_os.service.run import _notify_settings

KEY = "a-throwaway-notification-key"
URL = "https://hooks.example.org/ritvo?room=approvals"


class Receiver:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return httpx.Response(self.status)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


class Setup:
    def __init__(self, tmp_path: Path, status: int = 200, url: str = URL) -> None:
        self.world = World(tmp_path)
        self.asks = Asks(
            tmp_path / "notifying.db",
            self.world.config,
            self.world.ledger,
            lambda: self.world.seed,
            notify=True,
        )
        self.receiver = Receiver(status)
        self.now = [T0]
        self.notifier = Notifier(
            self.asks, url, KEY, lambda: self.now[0], client=self.receiver.client()
        )

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.receiver.seen]


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_an_opened_ask_is_notified_once_with_who_and_where(setup: Setup) -> None:
    eid = setup.asks.open(message(), T0)
    assert setup.notifier.deliver() == 1
    assert setup.notifier.deliver() == 0
    (sent,) = setup.bodies()
    assert sent["type"] == "ask.pending" and sent["escalation_id"] == eid
    assert (sent["step"], sent["role"], sent["people"], sent["tier"]) == (
        1,
        "desk_head",
        ["dana"],
        "high",
    )
    assert sent["link"] == "http://localhost:8740/approvals"
    assert sent["event_id"] == f"ntf-{eid}:1"


def test_a_notification_holds_no_parameters_principal_or_rationale(setup: Setup) -> None:
    setup.asks.open(message(parameters={"order_value": 500, "memo": "private-note"}), T0)
    setup.notifier.deliver()
    text = setup.receiver.seen[0].content.decode()
    assert "private-note" not in text and "u-1" not in text and "alice" not in text
    assert "parameters" not in text and "principal" not in text


def test_the_request_is_signed_with_the_key_over_the_path_and_query(setup: Setup) -> None:
    setup.asks.open(message(), T0)
    setup.notifier.deliver()
    request = setup.receiver.seen[0]
    key_id = verify(
        "POST",
        "/ritvo?room=approvals",
        request.content,
        dict(request.headers),
        {"governance-os": KEY.encode()},
        T0,
    )
    assert key_id == "governance-os" and str(request.url) == URL


def test_a_move_up_the_ladder_is_notified_for_the_new_role(setup: Setup) -> None:
    eid = setup.asks.open(message(), T0)
    setup.notifier.deliver()
    setup.now[0] = T0 + 5 * 60
    setup.asks.sweep(setup.now[0])
    assert setup.notifier.deliver() == 1
    second = setup.bodies()[-1]
    assert (second["step"], second["role"], second["people"]) == (2, "head_of_trading", ["hugo"])
    assert second["event_id"] == f"ntf-{eid}:2"


def test_a_resolved_ask_sends_nothing_more(setup: Setup) -> None:
    eid = setup.asks.open(message(), T0)
    setup.asks.resolve(eid, "dana", "approve", "within the band", T0 + 1)
    assert setup.notifier.deliver() == 0 and setup.receiver.seen == []


def test_an_ask_that_moved_on_is_dropped_not_sent(setup: Setup) -> None:
    setup.asks.open(message(), T0)
    setup.now[0] = T0 + 5 * 60
    setup.asks.sweep(setup.now[0])
    assert setup.notifier.deliver() == 1
    assert [b["step"] for b in setup.bodies()] == [2]


def test_a_failure_is_retried_on_a_schedule_and_then_given_up(tmp_path: Path) -> None:
    setup = Setup(tmp_path, status=500)
    setup.asks.open(message(), T0)
    waits = [0, 30, 120, 600, 1800]
    at = T0
    for wait in waits:
        at += wait
        setup.now[0] = at
        setup.notifier.deliver()
        setup.notifier.deliver()  # not due again at once
    assert len(setup.receiver.seen) == 5
    setup.now[0] = at + 7200
    setup.world.asks.sweep(setup.now[0])
    outcomes = [e.outcome for e in setup.world.entries() if e.event_id.startswith("ntf-")]
    assert outcomes == ["notification_failed"]


def test_a_success_is_written_to_the_ledger(setup: Setup) -> None:
    eid = setup.asks.open(message(), T0)
    setup.notifier.deliver()
    entry = next(e for e in setup.world.entries() if e.event_id == f"ntf-{eid}:1")
    assert (entry.type, entry.outcome) == ("admin", "notified")


def test_a_late_ask_is_not_delivered_early(setup: Setup) -> None:
    setup.now[0] = T0 - 10
    setup.asks.open(message(), T0)
    assert setup.notifier.deliver() == 0


def test_plain_http_to_a_public_host_is_not_used(tmp_path: Path) -> None:
    setup = Setup(tmp_path, url="http://hooks.example.org/x")
    setup.asks.open(message(), T0)
    assert setup.notifier.deliver() == 0 and setup.receiver.seen == []


def test_plain_http_to_a_private_host_is_used(tmp_path: Path) -> None:
    setup = Setup(tmp_path, url="http://10.0.0.5:9000/x")
    setup.asks.open(message(), T0)
    assert setup.notifier.deliver() == 1


def test_nothing_is_queued_without_a_webhook(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.asks.open(message(), T0)
    rows = world.asks._db.execute("SELECT COUNT(*) FROM outbox").fetchone()
    assert rows[0] == 0


def test_the_service_config_takes_secret_references_only() -> None:
    ServiceConfig.model_validate({"notify": {"url": "secret://a/b", "key": "secret://a/c"}})
    with pytest.raises(ValidationError):
        ServiceConfig.model_validate({"notify": {"url": "https://x.example", "key": "secret://a"}})


@pytest.mark.parametrize(
    ("data", "valid"),
    [
        ({}, True),
        ({"origin": "https://ritvo.example.org", "rp_id": "ritvo.example.org"}, True),
        ({"origin": "https://ritvo.example.org:8443", "rp_id": "example.org"}, True),
        ({"origin": "http://localhost:9000"}, True),
        ({"origin": "http://ritvo.example.org", "rp_id": "ritvo.example.org"}, False),
        ({"origin": "https://ritvo.example.org", "rp_id": "other.org"}, False),
        ({"origin": "https://ritvo.example.org", "rp_id": "localhost"}, False),
        ({"origin": "ritvo.example.org"}, False),
    ],
)
def test_the_origin_and_relying_party_are_checked(data: dict[str, Any], valid: bool) -> None:
    if valid:
        ServiceConfig.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            ServiceConfig.model_validate(data)


def test_notifications_are_off_when_the_references_do_not_resolve(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    notify = {"url": "secret://ritvo/notify/url", "key": "secret://ritvo/notify/key"}
    config = stack.config.model_copy(
        update={"service": ServiceConfig.model_validate({"notify": notify})}
    )
    assert _notify_settings(config, stack.secrets) == (None, None)
    stack.secrets.set("ritvo/notify/url", URL)
    stack.secrets.set("ritvo/notify/key", KEY)
    assert _notify_settings(config, stack.secrets) == (URL, KEY)
