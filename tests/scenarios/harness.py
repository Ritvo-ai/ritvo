"""An enforcement point and a decision service wired together, on one clock the test moves.

The MCP middleware runs inside a real MCP server; the decision service is the real application
built from the same ritvo.yaml by `build_service`. Approvers sign their requests with their own
keys. Every key and token here is throwaway and fictional.
"""

import json
import time
from pathlib import Path
from typing import Any

from conftest import ISS, NOW, Stack, make_stack, write_enforcement_files
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from pydantic import AnyHttpUrl
from starlette.testclient import TestClient

from ritvo.adapter_contract.bundle import new_seed, private_key
from ritvo.adapter_contract.grant import GRANT_KEY_PATH, grant_public_jwk
from ritvo.enforcement.mcp_middleware import protect, token_verifier
from ritvo.governance_os.service.approver_auth import (
    approver_jwk,
    approver_key_path,
    sign_approver,
)
from ritvo.governance_os.service.run import build_service

EP = "demo-mcp"
EP_KEY = "a-throwaway-hmac-key-for-tests"
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2026-07-28",
    "Mcp-Method": "tools/call",
}
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
APPROVERS = ("alice", "dana", "hugo", "carla", "ursula", "olga", "fin", "cat")


def _edit(data: dict[str, Any]) -> None:
    data["mode"] = "enforce"
    data["enforcement"] = [{"id": EP, "type": "mcp_middleware", "boundary": "mcp"}]
    for agent in data["agents"]:
        agent["owner"] = agent["owner"] or "dan"
    data["roles"] = {
        "policy_author": "alice",
        "escalation_reviewer": "bob",
        "desk_head": "dana",
        "head_of_trading": "hugo",
        "cro": ["carla", "ursula", "alice"],
        "category_owner": "cat",
        "finance": "fin",
        "ops_lead": "olga",
    }
    data["ladders"] = {
        "medium": ["ops_lead", "finance"],
        "high": ["category_owner", "finance"],
        "timeout_minutes": 5,
    }
    data["people"] = [{"id": "ursula", "subjects": [{"issuer": "corp-idp", "id": "u-1"}]}]
    data["identity"]["claims_map"]["chain"] = "chain"
    data["identity"]["jwks_leeway_seconds"] = 0
    for binding in data["bindings"]:
        if binding["tool"] == "ledger.adjust":
            binding["decision"] = "ask"
    data["decision_service"] = {
        "url": "http://localhost",
        "key_id": EP,
        "key": f"secret://ritvo/ep-keys/{EP}",
    }


class Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path
        self.clock = [NOW]
        self.ran: list[tuple[str, dict[str, Any]]] = []
        self.stack: Stack = make_stack(tmp_path, edit=_edit)
        config_path = write_enforcement_files(self.stack, tmp_path)
        secrets = self.stack.secrets
        secrets.set(GRANT_KEY_PATH, new_seed())
        secrets.set(f"ritvo/ep-keys/{EP}", EP_KEY)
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
        self.server = self._server(config_path)
        self.protection = protect(self.server, config_path, secrets=secrets)
        runtime = self.protection.runtime
        runtime.service = self.http  # type: ignore[assignment]  # httpx-compatible
        runtime.clock = lambda: self.clock[0]
        runtime.validator._clock = lambda: self.clock[0]
        assert runtime.config.mode == "enforce"

    def close(self) -> None:
        self.protection.remove()
        self.service.close()

    def _server(self, config_path: Path) -> MCPServer:
        server = MCPServer(
            "demo",
            token_verifier=token_verifier(config_path, self.stack.secrets),
            auth=AuthSettings(
                issuer_url=AnyHttpUrl(ISS),
                resource_server_url=AnyHttpUrl("http://localhost:8000/mcp"),
                validate_token_resource=False,
            ),
        )

        def tool(name: str) -> None:
            @server.tool(name=name)
            def run(order_value: int | None = None) -> str:
                self.ran.append((name, {"order_value": order_value}))
                return f"{name} ran"

        for name in ("broker.quote", "broker.order", "ledger.adjust"):
            tool(name)
        return server

    # time

    def advance(self, seconds: float) -> None:
        self.clock[0] += seconds

    # the agent's side

    def token(self, **claims: Any) -> str:
        claims.setdefault("iat", int(self.clock[0]))
        claims.setdefault("exp", int(self.clock[0]) + 3600)
        return self.stack.idp.mint(**claims)

    def call(
        self,
        token: str | None,
        tool: str,
        arguments: dict[str, Any] | None = None,
        grant: str | None = None,
    ) -> dict[str, Any]:
        meta = dict(META)
        if grant is not None:
            meta["ai.ritvo/grant"] = grant
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments or {}, "_meta": meta},
        }
        headers = {**HEADERS, "Mcp-Name": tool}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        with TestClient(
            self.server.streamable_http_app(), base_url="http://localhost:8000"
        ) as client:
            response = client.post("/mcp", json=body, headers=headers)
        if response.status_code != 200:
            return {"http_status": response.status_code}
        result: dict[str, Any] = response.json()["result"]
        return result

    # the approver's side

    def as_approver(self, person: str, method: str, path: str, body: Any = None) -> Any:
        content = b"" if body is None else json.dumps(body).encode("utf-8")
        headers = sign_approver(method, path, content, person, self.seeds[person], self.clock[0])
        return self.http.request(method, path, content=content or None, headers=headers)

    def approve(
        self, escalation_id: str, person: str, rationale: str | None = "within the band"
    ) -> Any:
        return self.as_approver(
            person,
            "POST",
            f"/v1/asks/{escalation_id}/resolve",
            {"outcome": "approve", "rationale": rationale},
        )

    def wait_for_ask(self, escalation_id: str) -> dict[str, Any]:
        """The ask, once the middleware's `ask.requested` has reached the service."""
        for _ in range(1000):
            found = self.service.asks.get(escalation_id, self.clock[0])
            if found is not None:
                return found
            time.sleep(0.01)
        raise AssertionError(f"{escalation_id} never reached the service")

    def wait_for_state(self, escalation_id: str, state: str) -> None:
        for _ in range(1000):
            found = self.service.asks.get(escalation_id, self.clock[0])
            if found is not None and found["state"] == state:
                return
            time.sleep(0.01)
        raise AssertionError(f"{escalation_id} never became {state}")

    def ep_ledger(self) -> list[Any]:
        return [e.entry for e in self.protection.runtime.ledger.entries()]

    def grant_token(self, escalation_id: str) -> str:
        doc = self.service.asks._load(escalation_id)
        assert doc is not None and doc["grant"] is not None
        return str(doc["grant"])


def body(result: dict[str, Any]) -> dict[str, Any]:
    content: dict[str, Any] = result["structuredContent"]
    return content
