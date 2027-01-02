"""What both passes of the demo share (docs/SPEC.md section 6.6)."""

import importlib.util
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jwt.algorithms import OKPAlgorithm
from starlette.testclient import TestClient

from ritvo.adapter_contract.bundle import new_seed
from ritvo.enforcement.runtime import ENV_FILE_VARIABLE
from ritvo.secrets.access import Secrets
from ritvo.secrets.providers import EnvFileProvider

PLACEHOLDER = "file://__JWKS_URL__"
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2026-07-28",
    "Mcp-Method": "tools/call",
}
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "ritvo-demo", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


class DemoError(Exception):
    """The demo folder cannot be run."""


def make_workspace(folder: Path, workspace: Path) -> tuple[Path, Ed25519PrivateKey]:
    """Copy the folder's server and config, with a throwaway identity provider and signing key."""
    key = Ed25519PrivateKey.generate()
    jwk = json.loads(OKPAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": "demo-idp", "use": "sig", "alg": "EdDSA"})
    jwks = workspace / "jwks.json"
    jwks.write_text(json.dumps({"keys": [jwk]}), encoding="utf-8")
    for name in ("server.py", "ritvo.yaml"):
        shutil.copy(folder / name, workspace / name)
    config_path = workspace / "ritvo.yaml"
    text = config_path.read_text(encoding="utf-8")
    if PLACEHOLDER not in text:
        raise DemoError(f"ritvo.yaml must name its key set {PLACEHOLDER}")
    config_path.write_text(text.replace(PLACEHOLDER, jwks.as_uri()), encoding="utf-8")
    env_file = workspace / "secrets.env"
    os.environ[ENV_FILE_VARIABLE] = str(env_file)
    Secrets(EnvFileProvider(env_file)).set("ritvo/bundle-signing-key", new_seed())
    return config_path, key


def load_server(config_path: Path) -> tuple[Any, Any]:
    """The workspace's `server` and `protection`."""
    spec = importlib.util.spec_from_file_location(
        "ritvo_demo_server", config_path.parent / "server.py"
    )
    if spec is None or spec.loader is None:
        raise DemoError("server.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    os.environ["RITVO_CONFIG"] = str(config_path)
    spec.loader.exec_module(module)
    server, protection = getattr(module, "server", None), getattr(module, "protection", None)
    if server is None or protection is None:
        raise DemoError("server.py must define server and protection (the result of protect)")
    return server, protection


def token_for(issuer: Any, key: Ed25519PrivateKey, call: dict[str, Any]) -> str:
    agent, user = str(call["agent"]), call.get("user")
    claims: dict[str, Any] = {
        "iss": issuer.issuer or issuer.name,
        "aud": issuer.audience,
        "sub": str(user) if user else agent,
        "scope": str(call.get("scope", "")),
        "exp": int(time.time()) + 600,
    }
    if user:
        claims["act"] = {"sub": agent}
    return jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": "demo-idp"})


def call_tool(client: TestClient, token: str, call: dict[str, Any], number: int) -> Any:
    body = {
        "jsonrpc": "2.0",
        "id": number,
        "method": "tools/call",
        "params": {"name": call["tool"], "arguments": call.get("arguments") or {}, "_meta": META},
    }
    headers = {**HEADERS, "Mcp-Name": str(call["tool"]), "Authorization": f"Bearer {token}"}
    return client.post("/mcp", json=body, headers=headers)
