"""The grant: a signed, single-use approval (docs/SPEC.md section 4.5).

The Governance OS signs a grant; an enforcement point verifies it with a public key only.
"""

import base64
import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import Field, StrictInt, StrictStr, ValidationError

from ritvo.adapter_contract.bundle import b64url, private_key, unb64url
from ritvo.adapter_contract.principal import Model, Sha256Ref, Timestamp

GRANT_KEY_PATH = "ritvo/grant-signing-key"
TYP = "ritvo-grant"
GrantId = Annotated[StrictStr, Field(pattern=r"^g-[0-9a-f]{16}$")]
WholeSeconds = Annotated[StrictStr, Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")]


class GrantError(Exception):
    """A grant fails its check. `code` is one of section 4.5."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Grant(Model):
    grant_id: GrantId
    request_fingerprint: Sha256Ref
    principal_digest: Sha256Ref
    tool: StrictStr
    parameter_hash: Sha256Ref
    approver: StrictStr
    ladder_step: Annotated[StrictInt, Field(ge=1)]
    issued_at: WholeSeconds
    expires_at: WholeSeconds
    audience: StrictStr
    single_use: Literal[True]


def stamp(seconds: float) -> str:
    """RFC 3339 in UTC, whole seconds, ending `Z`."""
    return datetime.fromtimestamp(int(seconds), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def seconds_of(timestamp: Timestamp) -> float:
    """Unix seconds of an RFC 3339 UTC time ending `Z`."""
    text = timestamp.rstrip("Z")
    whole, _, fraction = text.partition(".")
    base = datetime.strptime(whole, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC).timestamp()
    return base + (float("0." + fraction) if fraction else 0.0)


def grant_key_id(public: Ed25519PublicKey) -> str:
    """`grt-` and the first 8 hex characters of the SHA-256 of the public key."""
    raw = public.public_bytes(Encoding.Raw, PublicFormat.Raw)
    return "grt-" + hashlib.sha256(raw).hexdigest()[:8]


def grant_public_jwk(public: Ed25519PublicKey) -> dict[str, str]:
    raw = public.public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {"kty": "OKP", "crv": "Ed25519", "kid": grant_key_id(public), "x": b64url(raw)}


def _segment(value: Any) -> str:
    return b64url(json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8"))


def sign_grant(grant: Grant, seed: str) -> str:
    """The grant as a compact JWS signed with Ed25519."""
    key = private_key(seed)
    header = {"alg": "EdDSA", "kid": grant_key_id(key.public_key()), "typ": TYP}
    signing_input = _segment(header) + "." + _segment(grant.model_dump(mode="json"))
    return signing_input + "." + b64url(key.sign(signing_input.encode("ascii")))


def _json_segment(segment: str) -> Any:
    try:
        return json.loads(unb64url(segment).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise GrantError("grant_malformed") from None


def peek(token: str) -> Grant:
    """The payload, read without checking the signature. Only for keeping a grant to check later."""
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3:
        raise GrantError("grant_malformed")
    try:
        return Grant.model_validate(_json_segment(parts[1]))
    except ValidationError:
        raise GrantError("grant_malformed") from None


def verify_grant(token: str, keys: Mapping[str, Ed25519PublicKey]) -> Grant:
    """The payload of a well-formed grant whose signature verifies with a trusted key."""
    grant = peek(token)
    header_part, payload_part, signature_part = token.split(".")
    header = _json_segment(header_part)
    if not isinstance(header, dict) or set(header) != {"alg", "kid", "typ"}:
        raise GrantError("grant_malformed")
    if header["alg"] != "EdDSA" or header["typ"] != TYP or not isinstance(header["kid"], str):
        raise GrantError("grant_malformed")
    key = keys.get(header["kid"])
    if key is None:
        raise GrantError("grant_bad_signature")
    try:
        signature = base64.urlsafe_b64decode(signature_part + "=" * (-len(signature_part) % 4))
        key.verify(signature, f"{header_part}.{payload_part}".encode("ascii"))
    except (InvalidSignature, ValueError):
        raise GrantError("grant_bad_signature") from None
    return grant
