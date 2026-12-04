"""Grants at an enforcement point: checked, held and used once (docs/SPEC.md sections 4.5, 5.12).

One SQLite file (`grants.path`) keeps the grants used, the grants held for later, the asks this
enforcement point waits on and the cursor of the decisions it has fetched.
"""

import sqlite3
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ritvo.adapter_contract.grant import Grant, GrantError, peek, seconds_of, verify_grant

_SCHEMA = """
CREATE TABLE IF NOT EXISTS used (grant_id TEXT PRIMARY KEY, used_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS held (
  grant_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, token TEXT NOT NULL,
  expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS held_fingerprint ON held (fingerprint);
CREATE TABLE IF NOT EXISTS waiting (
  escalation_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, expires_at REAL NOT NULL,
  ttl_seconds REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rejected (escalation_id TEXT PRIMARY KEY, until REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY CHECK (id = 1), after INTEGER NOT NULL);
"""


class GrantStoreError(Exception):
    """The grant store cannot be read or written."""


@dataclass(frozen=True)
class Request:
    """What a grant is checked against."""

    fingerprint: str
    principal_digest: str
    tool: str
    parameter_hash: str


def check(
    token: str,
    request: Request,
    audience: str,
    keys: Mapping[str, Ed25519PublicKey],
    now: float,
    used: "GrantStore",
) -> Grant:
    """The grant if it passes every check of section 4.5, in order; else GrantError."""
    grant = verify_grant(token, keys)
    if grant.audience != audience:
        raise GrantError("grant_wrong_audience")
    if (
        grant.request_fingerprint != request.fingerprint
        or grant.principal_digest != request.principal_digest
        or grant.tool != request.tool
        or grant.parameter_hash != request.parameter_hash
    ):
        raise GrantError("grant_mismatch")
    if now >= seconds_of(grant.expires_at):
        raise GrantError("grant_expired")
    if used.is_used(grant.grant_id):
        raise GrantError("grant_used")
    return grant


def only_digest_differs(grant: Grant, request: Request) -> bool:
    return (
        grant.request_fingerprint == request.fingerprint
        and grant.tool == request.tool
        and grant.parameter_hash == request.parameter_hash
        and grant.principal_digest != request.principal_digest
    )


class GrantStore:
    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        try:
            self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
            self._db.executescript(_SCHEMA)
        except sqlite3.Error as exc:
            raise GrantStoreError(f"cannot open the grant store {path.name}: {exc}") from None

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _run(self, sql: str, args: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
        try:
            with self._lock:
                return self._db.execute(sql, args).fetchall()
        except sqlite3.Error as exc:
            raise GrantStoreError(str(exc)) from None

    # used

    def is_used(self, grant_id: str) -> bool:
        return bool(self._run("SELECT 1 FROM used WHERE grant_id = ?", (grant_id,)))

    def mark_used(self, grant_id: str, now: float) -> None:
        """Record a grant as used, committed before the call runs. A second use is grant_used."""
        try:
            with self._lock:
                self._db.execute(
                    "INSERT INTO used (grant_id, used_at) VALUES (?, ?)", (grant_id, now)
                )
        except sqlite3.IntegrityError:
            raise GrantError("grant_used") from None
        except sqlite3.Error as exc:
            raise GrantStoreError(str(exc)) from None
        self._run("DELETE FROM held WHERE grant_id = ?", (grant_id,))

    # held

    def hold(self, token: str) -> None:
        """Keep a grant fetched from the decision service. A malformed one is not kept."""
        try:
            grant = peek(token)
        except GrantError:
            return
        self._run(
            "INSERT OR IGNORE INTO held (grant_id, fingerprint, token, expires_at)"
            " VALUES (?, ?, ?, ?)",
            (grant.grant_id, grant.request_fingerprint, token, seconds_of(grant.expires_at)),
        )

    def held_for(self, fingerprint: str) -> list[str]:
        rows = self._run(
            "SELECT token FROM held WHERE fingerprint = ? ORDER BY rowid", (fingerprint,)
        )
        return [str(row[0]) for row in rows]

    def drop(self, token: str) -> None:
        self._run("DELETE FROM held WHERE token = ?", (token,))

    # waiting

    def wait_on(
        self, escalation_id: str, fingerprint: str, expires_at: float, ttl_seconds: float
    ) -> None:
        self._run(
            "INSERT INTO waiting (escalation_id, fingerprint, expires_at, ttl_seconds)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT (escalation_id) DO UPDATE SET expires_at = excluded.expires_at,"
            " ttl_seconds = excluded.ttl_seconds",
            (escalation_id, fingerprint, expires_at, ttl_seconds),
        )

    def ttl_of(self, escalation_id: str) -> float | None:
        """The approval TTL, in seconds, of the ask this point waits on."""
        rows = self._run(
            "SELECT ttl_seconds FROM waiting WHERE escalation_id = ?", (escalation_id,)
        )
        return float(rows[0][0]) if rows else None  # type: ignore[arg-type]

    # rejected

    def reject(self, escalation_id: str, until: float) -> None:
        """Refuse this escalation ID, with no new ask, until `until` (section 5.12)."""
        self._run(
            "INSERT INTO rejected (escalation_id, until) VALUES (?, ?)"
            " ON CONFLICT (escalation_id) DO UPDATE SET until = excluded.until",
            (escalation_id, until),
        )

    def rejected(self, escalation_id: str, now: float) -> bool:
        rows = self._run("SELECT until FROM rejected WHERE escalation_id = ?", (escalation_id,))
        if not rows:
            return False
        if now < float(rows[0][0]):  # type: ignore[arg-type]
            return True
        self._run("DELETE FROM rejected WHERE escalation_id = ?", (escalation_id,))
        return False

    def close_wait(self, escalation_id: str) -> None:
        self._run("DELETE FROM waiting WHERE escalation_id = ?", (escalation_id,))

    def waiting(self, now: float, fingerprint: str | None = None) -> bool:
        """Whether an ask is open, for this fingerprint if one is given."""
        if fingerprint is None:
            rows = self._run("SELECT 1 FROM waiting WHERE expires_at > ? LIMIT 1", (now,))
        else:
            rows = self._run(
                "SELECT 1 FROM waiting WHERE expires_at > ? AND fingerprint = ? LIMIT 1",
                (now, fingerprint),
            )
        return bool(rows)

    # cursor

    def cursor(self) -> int:
        rows = self._run("SELECT after FROM cursor WHERE id = 1")
        return int(rows[0][0]) if rows else 0  # type: ignore[call-overload]

    def set_cursor(self, after: int) -> None:
        self._run(
            "INSERT INTO cursor (id, after) VALUES (1, ?)"
            " ON CONFLICT (id) DO UPDATE SET after = excluded.after",
            (after,),
        )
