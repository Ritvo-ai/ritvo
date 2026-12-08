"""ritvo approver key and ritvo approve (docs/SPEC.md sections 6.2 and 6.3)."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from ritvo.adapter_contract.bundle import new_seed, private_key
from ritvo.config.schema import ID_PATTERN, Config
from ritvo.governance_os.service.approver_auth import (
    approver_jwk,
    approver_key_path,
    read_approver_keys,
    sign_approver,
)
from ritvo.secrets.access import Secrets
from ritvo.secrets.base import SecretError, SecretNotFound

_ID = re.compile(ID_PATTERN)


class ApprovalError(Exception):
    """A command cannot go on."""


@dataclass(frozen=True)
class KeyResult:
    person: str
    made: bool
    added: bool
    path: Path


def approver_key(config: Config, base: Path, person: str, secrets: Secrets) -> KeyResult:
    """Make the approver's key if there is none and add its public key to the service's file."""
    if not _ID.fullmatch(person):
        raise ApprovalError(f"{person[:40]!r} is not a person ID")
    try:
        try:
            seed = secrets.get(approver_key_path(person))
            made = False
        except SecretNotFound:
            seed = new_seed()
            secrets.set(approver_key_path(person), seed)
            made = True
        jwk = approver_jwk(person, private_key(seed).public_key())
    except SecretError as exc:
        raise ApprovalError(
            f"the approver key cannot be made or read: {type(exc).__name__}"
        ) from None
    path = base / config.service.approver_keys
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"keys": []}
    except (OSError, ValueError):
        raise ApprovalError(f"{path.name} cannot be read") from None
    if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
        raise ApprovalError(f"{path.name} is not a JWK set")
    existing = next(
        (k for k in data["keys"] if isinstance(k, dict) and k.get("kid") == person), None
    )
    if existing is not None:
        if existing.get("x") != jwk["x"]:
            raise ApprovalError(f"{path.name} already holds a different key for {person}")
        return KeyResult(person, made, False, path)
    data["keys"].append(jwk)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)
    return KeyResult(person, made, True, path)


def approver_of(config: Config, base: Path, secrets: Secrets, named: str | None) -> tuple[str, str]:
    """The approver and their key: `named`, or the only person in the service's file whose
    key this secrets store holds."""
    if named is not None:
        candidates = [named]
    else:
        candidates = list(read_approver_keys(base / config.service.approver_keys))
    found: list[tuple[str, str]] = []
    for person in candidates:
        try:
            found.append((person, secrets.get(approver_key_path(person))))
        except SecretError:
            continue
    if named is not None and not found:
        raise ApprovalError(
            f"there is no approver key for {named[:40]} here; run ritvo approver key"
        )
    if len(found) != 1:
        raise ApprovalError(
            "no approver key here; run ritvo approver key"
            if not found
            else "more than one approver key here; name the approver with --as"
        )
    return found[0]


class Client:
    """Signed requests to the decision service as one approver."""

    def __init__(self, url: str, person: str, seed: str) -> None:
        self._http = httpx.Client(base_url=url.rstrip("/"), timeout=10)
        self._person, self._seed = person, seed

    def close(self) -> None:
        self._http.close()

    def _send(self, method: str, path: str, body: bytes = b"") -> httpx.Response:
        headers = sign_approver(method, path, body, self._person, self._seed)
        try:
            return self._http.request(
                method,
                path,
                content=body or None,
                headers={**headers, "Content-Type": "application/json"},
            )
        except httpx.HTTPError:
            raise ApprovalError("the decision service cannot be reached") from None

    def _json(self, response: httpx.Response) -> Any:
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code == 401:
            raise ApprovalError("the service did not accept this approver's signature")
        if response.status_code >= 400:
            raise ApprovalError(str(data.get("error", f"status {response.status_code}")))
        return data

    def pending(self) -> list[dict[str, Any]]:
        return list(self._json(self._send("GET", "/v1/asks"))["asks"])

    def ask(self, escalation_id: str) -> dict[str, Any]:
        return dict(self._json(self._send("GET", f"/v1/asks/{escalation_id}")))

    def enrol_code(self) -> dict[str, Any]:
        return dict(self._json(self._send("POST", f"/v1/approvers/{self._person}/enrol")))

    def resolve(self, escalation_id: str, outcome: str, rationale: str | None) -> dict[str, Any]:
        body = json.dumps({"outcome": outcome, "rationale": rationale}).encode("utf-8")
        return dict(self._json(self._send("POST", f"/v1/asks/{escalation_id}/resolve", body)))


def describe(ask: dict[str, Any]) -> list[str]:
    """The lines an approver reads before deciding."""
    principal = ask["principal"]
    subject = principal.get("subject")
    who = (
        f"{principal['actor']['id']} for {subject['id']} ({subject['issuer']})"
        if subject
        else f"{principal['actor']['id']} (unattended)"
    )
    shown = ask["parameters"]
    parameters = json.dumps(shown) if shown is not None else ask["parameter_hash"]
    lines = [
        f"{ask['escalation_id']}  {ask['state']}  {ask['tier']} tier",
        f"  tool:       {ask['tool']}",
        f"  requested:  {who}; agent owner {principal.get('owner') or 'none'}",
        f"  parameters: {parameters}",
        f"  ladder:     step {ask['step']} of {' > '.join(ask['ladder'])}",
        f"  expires:    {ask['expires_at']}",
    ]
    if ask.get("linked_to"):
        lines.append(f"  linked to:  {ask['linked_to']}")
    for warning in ask.get("warnings", []):
        lines.append(f"  warning:    {warning}")
    return lines
