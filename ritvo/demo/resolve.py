"""The demo's second pass: one ask, resolved by a scripted approver (docs/SPEC.md section 6.6).

It wires the decision service and the middleware together, as the test harness does. The service
listens on loopback for the length of the pass. Every key is made for the run and thrown away.
"""

import json
import logging
import os
import secrets as random
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import uvicorn
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.testclient import TestClient

from ritvo.adapter_contract.bundle import new_seed, private_key
from ritvo.cli.onboarding import apply_config
from ritvo.config.load import load_config
from ritvo.demo.common import DemoError, call_tool, load_server, make_workspace, token_for
from ritvo.enforcement.runtime import ENV_FILE_VARIABLE
from ritvo.governance_os.service.approver_auth import (
    approver_jwk,
    approver_key_path,
    sign_approver,
)
from ritvo.governance_os.service.run import Service, build_service
from ritvo.ledger.store import Ledger
from ritvo.secrets.access import Secrets
from ritvo.secrets.providers import EnvFileProvider

WAIT_SECONDS = 10.0
PAUSE_SECONDS = 0.1


@dataclass(frozen=True)
class Resolve:
    """The `resolve` section of calls.yaml."""

    call: dict[str, Any]
    approver: str
    rationale: str
    refused_approver: str | None


@dataclass(frozen=True)
class ResolveResult:
    tool: str
    escalation_id: str
    refused_approver: str | None
    refusal: str | None
    approver: str
    rationale: str
    workspace: Path


def read_resolve(data: Any) -> Resolve:
    try:
        call, approver, rationale = data["call"], data["approver"], data["rationale"]
        refused = data.get("refused_approver")
        if not (isinstance(call, dict) and "agent" in call and "tool" in call):
            raise TypeError
        people = [approver] if refused is None else [approver, refused]
        if not all(isinstance(text, str) and text for text in [*people, rationale]):
            raise TypeError
    except (KeyError, TypeError, AttributeError):
        raise DemoError(
            "resolve in calls.yaml needs a call (with agent and tool), an approver and a rationale"
        ) from None
    return Resolve(call, approver, rationale, refused)


@contextmanager
def _quiet() -> Iterator[None]:
    """Leave out the routine log lines of a second set of keys; warnings still show."""
    log = logging.getLogger("ritvo")
    level = log.level
    log.setLevel(logging.WARNING)
    try:
        yield
    finally:
        log.setLevel(level)


@contextmanager
def _loopback_only() -> Iterator[None]:
    """Keep a proxy set in the environment away from the loopback service."""
    names = ("NO_PROXY", "no_proxy")
    previous = {name: os.environ.get(name) for name in names}
    for name in names:
        os.environ[name] = ",".join(filter(None, [previous[name], "127.0.0.1"]))
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@contextmanager
def _serving(service: Service, listener: socket.socket) -> Iterator[None]:
    server = uvicorn.Server(uvicorn.Config(service.app, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + WAIT_SECONDS
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise DemoError("the decision service did not start")
            time.sleep(PAUSE_SECONDS)
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=WAIT_SECONDS)


def run_resolve(folder: Path, workspace: Path, resolve: Resolve) -> ResolveResult:
    with _quiet():
        config_path, key = make_workspace(folder, workspace)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    try:
        with _quiet(), _loopback_only():
            return _resolve(config_path, key, port, listener, resolve)
    finally:
        listener.close()


def _enforce(config_path: Path, port: int) -> None:
    """Switch the workspace copy to enforce and give it a decision service."""
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    point = data["enforcement"][0]["id"]
    data["mode"] = "enforce"
    data["decision_service"] = {
        "url": f"http://127.0.0.1:{port}",
        "key_id": point,
        "key": f"secret://ritvo/ep-keys/{point}",
    }
    data["service"] = {**(data.get("service") or {}), "port": port}
    config_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _resolve(
    config_path: Path,
    key: Ed25519PrivateKey,
    port: int,
    listener: socket.socket,
    resolve: Resolve,
) -> ResolveResult:
    _enforce(config_path, port)
    config = load_config(config_path)
    store = Secrets(EnvFileProvider(Path(os.environ[ENV_FILE_VARIABLE])))
    store.set(f"ritvo/ep-keys/{config.enforcement[0].id}", random.token_urlsafe(32))
    people = [p for p in (resolve.approver, resolve.refused_approver) if p is not None]
    seeds = {person: new_seed() for person in people}
    for person, seed in seeds.items():
        store.set(approver_key_path(person), seed)
    keys = [approver_jwk(p, private_key(s).public_key()) for p, s in seeds.items()]
    (config_path.parent / config.service.approver_keys).write_text(
        json.dumps({"keys": keys}), encoding="utf-8"
    )
    apply_config(config_path)
    service = build_service(config_path, store)
    try:
        with (
            _serving(service, listener),
            httpx.Client(
                base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False
            ) as approvals,
        ):
            return _steps(config_path, key, approvals, service.ledger, seeds, resolve)
    finally:
        service.close()


def _steps(
    config_path: Path,
    key: Ed25519PrivateKey,
    approvals: httpx.Client,
    service_ledger: Ledger,
    seeds: dict[str, str],
    resolve: Resolve,
) -> ResolveResult:
    server, protection = load_server(config_path)

    def as_approver(person: str, method: str, path: str, body: Any = None) -> httpx.Response:
        content = b"" if body is None else json.dumps(body).encode("utf-8")
        headers = sign_approver(method, path, content, person, seeds[person])
        return approvals.request(method, path, content=content or None, headers=headers)

    try:
        issuer = load_config(config_path).identity.issuers[0]  # type: ignore[union-attr]
        # One token for every send, because a grant is bound to it.
        token = token_for(issuer, key, resolve.call)
        with TestClient(server.streamable_http_app(), base_url="http://localhost:8000") as client:

            def send() -> dict[str, Any]:
                response = call_tool(client, token, resolve.call, 1)
                if response.status_code != 200:
                    raise DemoError(f"the call was refused with http {response.status_code}")
                result: dict[str, Any] = response.json()["result"]
                return result

            first = _refusal(send())
            if first is None or first.get("error") != "authority_required":
                raise DemoError("the call did not raise an ask")
            eid = str(first["escalation_id"])

            deadline = time.monotonic() + WAIT_SECONDS
            path = f"/v1/asks/{eid}"
            while as_approver(resolve.approver, "GET", path).status_code != 200:
                if time.monotonic() > deadline:
                    raise DemoError("the ask did not reach the decision service")
                time.sleep(PAUSE_SECONDS)

            decision = {"outcome": "approve", "rationale": resolve.rationale}
            refusal = None
            if resolve.refused_approver is not None:
                answer = as_approver(resolve.refused_approver, "POST", f"{path}/resolve", decision)
                if answer.status_code == 200:
                    raise DemoError(
                        f"{resolve.refused_approver} was allowed to approve and should not be"
                    )
                refusal = str(answer.json().get("error"))

            answer = as_approver(resolve.approver, "POST", f"{path}/resolve", decision)
            if answer.status_code != 200:
                raise DemoError(f"the approval was refused: {answer.json().get('error')}")

            deadline = time.monotonic() + WAIT_SECONDS
            while (again := _refusal(send())) is not None:
                if again.get("error") != "authority_required" or time.monotonic() > deadline:
                    raise DemoError(f"the approved call did not run: {again.get('error')}")
                time.sleep(PAUSE_SECONDS)

            # The grant's use and the outcome are sent without being waited on (section 5.12).
            deadline = time.monotonic() + WAIT_SECONDS
            while not {"accepted", "success"} <= {
                item.entry.outcome for item in service_ledger.entries()
            }:
                if time.monotonic() > deadline:
                    raise DemoError("the service did not record that the approved call ran")
                time.sleep(PAUSE_SECONDS)
        if not (protection.runtime.ledger.verify().ok and service_ledger.verify().ok):
            raise DemoError("a ledger of the resolved ask does not verify")
    finally:
        protection.remove()
    return ResolveResult(
        str(resolve.call["tool"]),
        eid,
        resolve.refused_approver,
        refusal,
        resolve.approver,
        resolve.rationale,
        config_path.parent,
    )


def _refusal(result: dict[str, Any]) -> dict[str, Any] | None:
    """The refusal body of a tool result, or None when the tool ran."""
    if not result.get("isError"):
        return None
    try:
        body = json.loads(result["content"][0]["text"])
    except (KeyError, IndexError, TypeError, ValueError):
        raise DemoError("the tool itself failed") from None
    return body if isinstance(body, dict) else {}
