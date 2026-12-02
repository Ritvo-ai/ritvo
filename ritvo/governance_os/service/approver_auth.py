"""Approver signatures on requests to the decision service (docs/SPEC.md section 6.2).

Each approver signs with their own Ed25519 key; the service holds only their public keys. The
signed string is the one the enforcement-point HMAC covers (section 6.1).
"""

import base64
import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ritvo.adapter_contract.bundle import b64url, private_key, unb64url
from ritvo.adapter_contract.canonical import sha256_hex
from ritvo.adapter_contract.signing import MAX_SKEW_SECONDS, SignatureError

HEADER_APPROVER = "Ritvo-Approver"
HEADER_TIMESTAMP = "Ritvo-Timestamp"
HEADER_SIGNATURE = "Ritvo-Signature"


def approver_key_path(person: str) -> str:
    return f"ritvo/approvers/{person}"


def _string(method: str, path: str, timestamp: str, body: bytes) -> bytes:
    return "\n".join((method.upper(), path, timestamp, sha256_hex(body))).encode("utf-8")


def sign_approver(
    method: str, path: str, body: bytes, person: str, seed: str, now: float | None = None
) -> dict[str, str]:
    timestamp = str(int(time.time() if now is None else now))
    signature = private_key(seed).sign(_string(method, path, timestamp, body))
    return {
        HEADER_APPROVER: person,
        HEADER_TIMESTAMP: timestamp,
        HEADER_SIGNATURE: b64url(signature),
    }


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    return next((value for key, value in headers.items() if key.lower() == wanted), None)


def verify_approver(
    method: str,
    path: str,
    body: bytes,
    headers: Mapping[str, str],
    keys: Mapping[str, Ed25519PublicKey],
    now: float,
) -> str:
    """The person who signed a request that verifies and is on time, else SignatureError."""
    person = _header(headers, HEADER_APPROVER)
    timestamp = _header(headers, HEADER_TIMESTAMP)
    signature = _header(headers, HEADER_SIGNATURE)
    if person is None or timestamp is None or signature is None:
        raise SignatureError("the request is not signed by an approver")
    key = keys.get(person)
    if key is None:
        raise SignatureError("no key for this approver")
    try:
        sent = int(timestamp)
    except ValueError:
        raise SignatureError("the timestamp is not whole seconds") from None
    if abs(now - sent) > MAX_SKEW_SECONDS:
        raise SignatureError("the timestamp is more than 5 minutes from this clock")
    try:
        key.verify(
            base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)),
            _string(method, path, timestamp, body),
        )
    except (InvalidSignature, ValueError):
        raise SignatureError("the approver's signature does not verify") from None
    return person


def approver_jwk(person: str, public: Ed25519PublicKey) -> dict[str, str]:
    raw = public.public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {"kty": "OKP", "crv": "Ed25519", "kid": person, "x": b64url(raw)}


def read_approver_keys(path: Path) -> dict[str, Ed25519PublicKey]:
    """The approvers' public keys by person ID. A missing or unreadable file holds none."""
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found: dict[str, Ed25519PublicKey] = {}
    for jwk in data.get("keys", []) if isinstance(data, dict) else []:
        if isinstance(jwk, dict) and jwk.get("kty") == "OKP" and jwk.get("crv") == "Ed25519":
            try:
                found[str(jwk["kid"])] = Ed25519PublicKey.from_public_bytes(unb64url(jwk["x"]))
            except (KeyError, ValueError):
                continue
    return found
