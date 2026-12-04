"""The mock control plane and a decision service wired together, on one clock the test moves.

The mock holds and releases; the service is the real application built by `build_service` from
the same ritvo.yaml. Approvers sign with their own keys. Every key and token is throwaway.
"""

import json
from pathlib import Path
from typing import Any

from conftest import Stack, make_stack, write_enforcement_files
from harness import APPROVERS, _edit
from starlette.testclient import TestClient

from ritvo.adapter_contract.bundle import new_seed, private_key
from ritvo.adapter_contract.grant import GRANT_KEY_PATH, grant_public_jwk
from ritvo.adapter_contract.messages import DecisionResolved, Message
from ritvo.governance_os.service.approver_auth import (
    approver_jwk,
    approver_key_path,
    sign_approver,
)
from ritvo.governance_os.service.run import build_service
from ritvo.ledger.store import Ledger
from ritvo.mock_control_plane.gateway import MockGateway, Response
from ritvo.mock_control_plane.link import HttpLink

SOURCE = "mock-gateway"
KEY = "a-throwaway-hmac-key-for-the-mock"
ORDER = {"order_value": 500}


def _edit_mock(data: dict[str, Any]) -> None:
    _edit(data)
    data["enforcement"] = [{"id": SOURCE, "type": "mock", "boundary": "mcp"}]
    data["decision_service"]["key_id"] = SOURCE
    data["decision_service"]["key"] = f"secret://ritvo/ep-keys/{SOURCE}"


class Wire:
    """The link, with a switch that takes the decision service away."""

    def __init__(self, link: HttpLink) -> None:
        self._link = link
        self.down = False
        self.sent: list[Message] = []
        self.refreshes = 0

    def send(self, message: Message) -> bool:
        if self.down:
            return False
        self.sent.append(message)
        return self._link.send(message)

    def fetch(self, after: int) -> tuple[list[DecisionResolved], int] | None:
        return None if self.down else self._link.fetch(after)

    def refresh_bundle(self) -> bool:
        self.refreshes += 1
        return False if self.down else self._link.refresh_bundle()


class MockHarness:
    def __init__(self, tmp_path: Path, **config_changes: Any) -> None:
        self.stack: Stack = make_stack(tmp_path, edit=_edit_mock, **config_changes)
        self.clock = self.stack.clock
        config_path = write_enforcement_files(self.stack, tmp_path)
        secrets = self.stack.secrets
        secrets.set(GRANT_KEY_PATH, new_seed())
        secrets.set(f"ritvo/ep-keys/{SOURCE}", KEY)
        grant_public = private_key(secrets.get(GRANT_KEY_PATH)).public_key()
        (tmp_path / "ritvo-grant-keys.json").write_text(
            json.dumps({"keys": [grant_public_jwk(grant_public)]}), encoding="utf-8"
        )
        self.seeds = {person: new_seed() for person in APPROVERS}
        for person, seed in self.seeds.items():
            secrets.set(approver_key_path(person), seed)
        (tmp_path / "ritvo-approver-keys.json").write_text(
            json.dumps(
                {
                    "keys": [
                        approver_jwk(p, private_key(s).public_key()) for p, s in self.seeds.items()
                    ]
                }
            ),
            encoding="utf-8",
        )
        self.service = build_service(config_path, secrets, clock=lambda: self.clock[0])
        self.http = TestClient(self.service.app, base_url="http://localhost")
        evaluator = self.stack.evaluator("enforce")
        self.wire = Wire(
            HttpLink(
                self.http,  # type: ignore[arg-type]  # httpx-compatible
                SOURCE,
                KEY.encode("utf-8"),
                evaluator.store,
                lambda: self.clock[0],
            )
        )
        self.ran: list[tuple[str, dict[str, Any]]] = []
        self.ledger = Ledger(tmp_path / "mock.db")

        def upstream(name: str) -> Any:
            def run(parameters: dict[str, Any]) -> dict[str, Any]:
                self.ran.append((name, parameters))
                return {"ran": name}

            return run

        self.gateway = MockGateway(
            self.stack.config,
            evaluator,
            self.ledger,
            {name: upstream(name) for name in ("broker.quote", "broker.order", "ledger.adjust")},
            self.wire,
            source=SOURCE,
            clock=lambda: self.clock[0],
        )

    def close(self) -> None:
        self.service.close()
        self.ledger.close()

    def advance(self, seconds: float) -> None:
        self.clock[0] += seconds

    # the agent's side

    def token(self, **claims: Any) -> str:
        claims.setdefault("iat", int(self.clock[0]))
        claims.setdefault("exp", int(self.clock[0]) + 3600)
        return self.stack.idp.mint(**claims)

    def order(self, token: str, parameters: dict[str, Any] | None = None) -> Response:
        return self.gateway.call(
            token, "POST", "/orders/1", ORDER if parameters is None else parameters
        )

    # the approver's side

    def as_approver(self, person: str, method: str, path: str, body: Any = None) -> Any:
        content = b"" if body is None else json.dumps(body).encode("utf-8")
        headers = sign_approver(method, path, content, person, self.seeds[person], self.clock[0])
        return self.http.request(method, path, content=content or None, headers=headers)

    def approve(self, escalation_id: str, person: str, rationale: str | None = "ok") -> Any:
        return self.as_approver(
            person,
            "POST",
            f"/v1/asks/{escalation_id}/resolve",
            {"outcome": "approve", "rationale": rationale},
        )

    def ask(self, escalation_id: str) -> dict[str, Any]:
        found = self.service.asks.get(escalation_id, self.clock[0])
        assert found is not None
        return found

    def mock_ledger(self) -> list[Any]:
        return [e.entry for e in self.ledger.entries()]

    def service_ledger(self) -> list[Any]:
        return [e.entry for e in self.service.ledger.entries()]


def eid(response: Response) -> str:
    assert response.body["error"] == "authority_required", response
    return str(response.body["escalation_id"])
