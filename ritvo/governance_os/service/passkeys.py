"""Passkeys for the approvals page: enrolment, login and decisions (docs/SPEC.md section 6.7).

Credentials are kept in their own SQLite file. Enrolment codes, challenges and sessions are held
in memory only, so a restart ends them.
"""

import hashlib
import json
import logging
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from ritvo.adapter_contract.canonical import canonical, sha256_hex

log = logging.getLogger("ritvo.service")

CODE_SECONDS = 600
CHALLENGE_SECONDS = 120
SESSION_SECONDS = 600
MAX_PENDING = 1000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS credentials (
  credential_id TEXT PRIMARY KEY, person TEXT NOT NULL, public_key BLOB NOT NULL,
  sign_count INTEGER NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS credentials_person ON credentials (person);
"""


class PasskeyError(Exception):
    """A passkey step is refused. The reason is for the log, never for the caller."""


@dataclass
class _Challenge:
    purpose: str
    person: str | None
    challenge: bytes
    expires: float
    nonce: str = ""


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def decision_challenge(
    identity: tuple[str, int, str], outcome: str, rationale: str | None, person: str, nonce: str
) -> bytes:
    """What a passkey signs to decide: the ask, the outcome, the rationale and who (6.7)."""
    escalation_id, attempt, fingerprint = identity
    text = rationale if rationale is not None and rationale.strip() else None
    return hashlib.sha256(
        canonical(
            {
                "escalation_id": escalation_id,
                "attempt": attempt,
                "fingerprint": fingerprint,
                "outcome": outcome,
                "rationale_sha256": sha256_hex(text.encode("utf-8")) if text is not None else None,
                "person": person,
                "nonce": nonce,
            }
        )
    ).digest()


class Passkeys:
    def __init__(self, path: Path, rp_id: str, origin: str) -> None:
        self._rp_id = rp_id
        self._origin = origin
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._codes: dict[str, tuple[str, float]] = {}
        self._challenges: dict[str, _Challenge] = {}
        self._sessions: dict[str, tuple[str, float]] = {}

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # codes

    def new_code(self, person: str, now: float) -> tuple[str, float]:
        """A single-use enrolment code for the person; any earlier one is void."""
        code = secrets.token_urlsafe(9)
        expires = now + CODE_SECONDS
        with self._lock:
            self._codes[person] = (_sha(code), expires)
        return code, expires

    def _code_ok(self, person: str, code: str, now: float) -> bool:
        held = self._codes.get(person)
        return held is not None and now < held[1] and secrets.compare_digest(held[0], _sha(code))

    # challenges

    def _issue(
        self, purpose: str, person: str | None, challenge: bytes, now: float, nonce: str = ""
    ) -> str:
        for key in [k for k, c in self._challenges.items() if c.expires <= now]:
            del self._challenges[key]
        while len(self._challenges) >= MAX_PENDING:
            del self._challenges[next(iter(self._challenges))]
        cid = secrets.token_urlsafe(18)
        self._challenges[cid] = _Challenge(
            purpose, person, challenge, now + CHALLENGE_SECONDS, nonce
        )
        return cid

    def _spend(self, cid: str, purpose: str, now: float) -> _Challenge:
        held = self._challenges.pop(cid, None)
        if held is None or held.purpose != purpose or now >= held.expires:
            raise PasskeyError("the challenge is unknown, spent, expired or for another step")
        return held

    def _credentials(self, person: str) -> list[PublicKeyCredentialDescriptor]:
        rows = self._db.execute(
            "SELECT credential_id FROM credentials WHERE person = ?", (person,)
        ).fetchall()
        return [PublicKeyCredentialDescriptor(id=base64url_to_bytes(row[0])) for row in rows]

    # enrolment

    def enrol_options(self, person: str, code: str, now: float) -> tuple[str, dict[str, Any]]:
        with self._lock:
            if not self._code_ok(person, code, now):
                raise PasskeyError("the enrolment code is wrong, used or expired")
            options = generate_registration_options(
                rp_id=self._rp_id,
                rp_name="Ritvo",
                user_id=person.encode("utf-8"),
                user_name=person,
                exclude_credentials=self._credentials(person),
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED,
                    user_verification=UserVerificationRequirement.REQUIRED,
                ),
            )
            cid = self._issue("enrol", person, options.challenge, now)
            return cid, dict(json.loads(options_to_json(options)))

    def enrol_verify(
        self, person: str, code: str, cid: str, credential: dict[str, Any], now: float
    ) -> None:
        with self._lock:
            held = self._spend(cid, "enrol", now)
            if held.person != person or not self._code_ok(person, code, now):
                raise PasskeyError("the enrolment code is wrong, used or expired")
            try:
                verified = verify_registration_response(
                    credential=credential,
                    expected_challenge=held.challenge,
                    expected_rp_id=self._rp_id,
                    expected_origin=self._origin,
                    require_user_verification=True,
                )
            except Exception as exc:
                raise PasskeyError(f"registration did not verify: {type(exc).__name__}") from None
            del self._codes[person]
            self._db.execute(
                "INSERT OR REPLACE INTO credentials VALUES (?, ?, ?, ?, ?)",
                (
                    bytes_to_base64url(verified.credential_id),
                    person,
                    verified.credential_public_key,
                    verified.sign_count,
                    now,
                ),
            )

    # login

    def login_options(self, now: float) -> tuple[str, dict[str, Any]]:
        with self._lock:
            options = generate_authentication_options(
                rp_id=self._rp_id, user_verification=UserVerificationRequirement.REQUIRED
            )
            cid = self._issue("login", None, options.challenge, now)
            return cid, dict(json.loads(options_to_json(options)))

    def _row(self, credential: dict[str, Any]) -> tuple[str, bytes, int]:
        row = self._db.execute(
            "SELECT person, public_key, sign_count FROM credentials WHERE credential_id = ?",
            (str(credential.get("id", "")),),
        ).fetchone()
        if row is None:
            raise PasskeyError("unknown credential")
        return str(row[0]), bytes(row[1]), int(row[2])

    def _verify(
        self, credential: dict[str, Any], challenge: bytes, person: str, key: bytes, count: int
    ) -> None:
        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=self._rp_id,
                expected_origin=self._origin,
                credential_public_key=key,
                credential_current_sign_count=count,
                require_user_verification=True,
            )
        except Exception as exc:
            raise PasskeyError(f"assertion did not verify: {type(exc).__name__}") from None
        self._db.execute(
            "UPDATE credentials SET sign_count = ? WHERE credential_id = ?",
            (verified.new_sign_count, credential["id"]),
        )

    def login_verify(self, cid: str, credential: dict[str, Any], now: float) -> str:
        """The person whose passkey signed the login challenge."""
        with self._lock:
            held = self._spend(cid, "login", now)
            person, key, count = self._row(credential)
            handle = (credential.get("response") or {}).get("userHandle")
            try:
                named = base64url_to_bytes(handle).decode("utf-8") if handle else None
            except (ValueError, TypeError):
                named = None
            if named != person:
                raise PasskeyError("the user handle is not the owner of the credential")
            self._verify(credential, held.challenge, person, key, count)
            return person

    # sessions

    def open_session(self, person: str, now: float) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            for key in [k for k, (_, ends) in self._sessions.items() if ends <= now]:
                del self._sessions[key]
            self._sessions[_sha(token)] = (person, now + SESSION_SECONDS)
        return token

    def session(self, token: str | None, now: float) -> str | None:
        if not token:
            return None
        with self._lock:
            held = self._sessions.get(_sha(token))
            if held is None or now >= held[1]:
                return None
            return held[0]

    def end_session(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._sessions.pop(_sha(token), None)

    # decisions

    def decision_options(
        self,
        person: str,
        identity: tuple[str, int, str],
        outcome: str,
        rationale: str | None,
        now: float,
    ) -> tuple[str, dict[str, Any]]:
        with self._lock:
            credentials = self._credentials(person)
            if not credentials:
                raise PasskeyError("the person has no passkey")
            nonce = secrets.token_urlsafe(16)
            challenge = decision_challenge(identity, outcome, rationale, person, nonce)
            options = generate_authentication_options(
                rp_id=self._rp_id,
                challenge=challenge,
                allow_credentials=credentials,
                user_verification=UserVerificationRequirement.REQUIRED,
            )
            cid = self._issue("decide", person, challenge, now, nonce)
            return cid, dict(json.loads(options_to_json(options)))

    def decision_verify(
        self,
        person: str,
        identity: tuple[str, int, str],
        outcome: str,
        rationale: str | None,
        cid: str,
        credential: dict[str, Any],
        now: float,
    ) -> None:
        """Verify an assertion over this ask, outcome and rationale, for this person."""
        with self._lock:
            held = self._spend(cid, "decide", now)
            if held.person != person:
                raise PasskeyError("the challenge was issued to another person")
            expected = decision_challenge(identity, outcome, rationale, person, held.nonce)
            if not secrets.compare_digest(expected, held.challenge):
                raise PasskeyError("the ask, outcome or rationale is not what was signed for")
            owner, key, count = self._row(credential)
            if owner != person:
                raise PasskeyError("the credential is not this person's")
            self._verify(credential, expected, person, key, count)
