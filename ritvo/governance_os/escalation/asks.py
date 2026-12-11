"""The ask store and the ask lifecycle (docs/SPEC.md section 5.2).

Asks are kept in their own SQLite file, apart from the ledger. Every change of state is written
to the service's ledger and, where section 5.2 says so, becomes a `decision.resolved` message for
the enforcement point that raised the ask.
"""

import json
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ritvo.adapter_contract.canonical import canonical, sha256_hex
from ritvo.adapter_contract.fingerprint import accountable_human, escalation_id, principal_digest
from ritvo.adapter_contract.grant import seconds_of, stamp
from ritvo.adapter_contract.messages import AskRequested, DecisionResolved
from ritvo.adapter_contract.principal import Principal
from ritvo.config.schema import Config
from ritvo.governance_os.escalation.ladder import (
    ladder_for,
    tier_of,
    timeout_minutes,
    ttl_minutes,
    usable,
)
from ritvo.governance_os.grants.mint import mint
from ritvo.governance_os.roles.authority import cooling_off, person_of, refusal, rules_digest
from ritvo.ledger.event import LedgerEvent
from ritvo.ledger.redact import REDACTOR
from ritvo.ledger.store import Ledger

MAX_RATIONALE = 2000
PAGE = 100
NOTIFY_RETRY_SECONDS = (30, 120, 600, 1800)
NOTIFY_TRIES = 5
NOTIFY_BATCH = 20

_SCHEMA = """
CREATE TABLE IF NOT EXISTS asks (
  escalation_id TEXT NOT NULL, attempt INTEGER NOT NULL, party TEXT NOT NULL,
  state TEXT NOT NULL, requested_at REAL NOT NULL, doc TEXT NOT NULL,
  PRIMARY KEY (escalation_id, attempt)
);
CREATE INDEX IF NOT EXISTS asks_state ON asks (state);
CREATE INDEX IF NOT EXISTS asks_party ON asks (party);
CREATE TABLE IF NOT EXISTS decisions (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, ask_id TEXT NOT NULL UNIQUE,
  source TEXT NOT NULL, message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE,
  escalation_id TEXT NOT NULL, attempt INTEGER NOT NULL, step INTEGER NOT NULL,
  body TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued'
);
CREATE TABLE IF NOT EXISTS rules (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, digest TEXT NOT NULL, since REAL NOT NULL
);
"""


class ResolveError(Exception):
    """An approver's decision is refused. `code` is one of section 5.2, rule 6."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _party(principal: dict[str, Any]) -> str:
    model = Principal.model_validate(principal)
    return canonical({"human": accountable_human(model), "actor": model.actor.id}).decode()


def ask_id(ask: dict[str, Any]) -> str:
    """The ID of an ask: its escalation ID, and `:<attempt>` above attempt 1 (section 5.2)."""
    attempt = ask["attempt"]
    return ask["escalation_id"] if attempt == 1 else f"{ask['escalation_id']}:{attempt}"


def view(ask: dict[str, Any]) -> dict[str, Any]:
    """An ask as the API shows it. The rationale text is never shown."""
    step_expires = ask["step_started_at"] + ask["timeout_minutes"] * 60
    return {
        "escalation_id": ask["escalation_id"],
        "attempt": ask["attempt"],
        "state": ask["state"],
        "tool": ask["tool"],
        "action": ask["action"],
        "tier": ask["tier"],
        "parameters": ask["parameters"],
        "parameter_hash": ask["parameter_hash"],
        "principal": ask["principal"],
        "requested_at": stamp(ask["requested_at"]),
        "expires_at": stamp(ask["expires_at"]),
        "ladder": ask["ladder"],
        "step": ask["step"],
        "step_expires_at": stamp(step_expires) if ask["state"] == "pending" else None,
        "linked_to": ask["linked_to"],
        "warnings": ask["warnings"],
        "approver": ask["approver"],
        "rationale_ref": ask["rationale_ref"],
        "grant_id": ask["grant_id"],
    }


class Asks:
    def __init__(
        self,
        path: Path,
        config: Config,
        ledger: Ledger,
        grant_seed: Callable[[], str],
        notify: bool = False,
    ) -> None:
        self._notify = notify
        self._config = config
        self._ledger = ledger
        self._seed = grant_seed
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # storage

    def _load(self, eid: str) -> dict[str, Any] | None:
        """The latest attempt with this escalation ID."""
        row = self._db.execute(
            "SELECT doc FROM asks WHERE escalation_id = ? ORDER BY attempt DESC LIMIT 1", (eid,)
        ).fetchone()
        return None if row is None else dict(json.loads(row[0]))

    def _save(self, ask: dict[str, Any], new: bool = False) -> None:
        doc = json.dumps(ask, sort_keys=True)
        if new:
            self._db.execute(
                "INSERT INTO asks (escalation_id, attempt, party, state, requested_at, doc)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    ask["escalation_id"],
                    ask["attempt"],
                    ask["party"],
                    ask["state"],
                    ask["requested_at"],
                    doc,
                ),
            )
        else:
            self._db.execute(
                "UPDATE asks SET state = ?, doc = ? WHERE escalation_id = ? AND attempt = ?",
                (ask["state"], doc, ask["escalation_id"], ask["attempt"]),
            )

    def _open_asks(self) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT doc FROM asks WHERE state IN ('pending', 'approved') ORDER BY requested_at"
        ).fetchall()
        return [dict(json.loads(row[0])) for row in rows]

    # cool-off (section 5.4)

    def rules_since(self, now: float) -> float:
        """When the service first held the authority rules it holds now. Records a change."""
        with self._lock:
            digest = rules_digest(self._config)
            row = self._db.execute(
                "SELECT digest, since FROM rules ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            if row is not None and row[0] == digest:
                return float(row[1])
            self._db.execute("INSERT INTO rules (digest, since) VALUES (?, ?)", (digest, now))
            return now

    # notifications (section 6.8)

    def _queue(self, ask: dict[str, Any], at: float) -> None:
        """Queue the notification for the step the ask is pending at."""
        if not self._notify or ask["state"] != "pending":
            return
        role = ask["ladder"][ask["step"] - 1]
        eid = f"ntf-{ask_id(ask)}:{ask['step']}"
        body = {
            "notification_version": 1,
            "event_id": eid,
            "type": "ask.pending",
            "escalation_id": ask["escalation_id"],
            "attempt": ask["attempt"],
            "tier": ask["tier"],
            "tool": ask["tool"],
            "role": role,
            "people": list(self._config.role_holders().get(role, [])),
            "step": ask["step"],
            "step_expires_at": stamp(ask["step_started_at"] + ask["timeout_minutes"] * 60),
            "expires_at": stamp(ask["expires_at"]),
            "link": self._config.service.page_origin + "/approvals",
        }
        self._db.execute(
            "INSERT OR IGNORE INTO outbox"
            " (event_id, escalation_id, attempt, step, body, next_at) VALUES (?, ?, ?, ?, ?, ?)",
            (eid, ask["escalation_id"], ask["attempt"], ask["step"], canonical(body).decode(), at),
        )

    def due_notifications(self, now: float) -> list[dict[str, Any]]:
        """Notifications to send now. One whose ask has moved on is dropped, not returned."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, escalation_id, attempt, step, body FROM outbox"
                " WHERE state = 'queued' AND next_at <= ? ORDER BY id LIMIT ?",
                (now, NOTIFY_BATCH),
            ).fetchall()
            due: list[dict[str, Any]] = []
            for row_id, eid, attempt, step, body in rows:
                ask = self._load(eid)
                if (
                    ask is None
                    or ask["attempt"] != attempt
                    or ask["state"] != "pending"
                    or ask["step"] != step
                ):
                    self._db.execute("UPDATE outbox SET state = 'dropped' WHERE id = ?", (row_id,))
                    continue
                due.append({"id": row_id, "body": body})
            return due

    def notification_result(self, row_id: int, delivered: bool, now: float) -> None:
        """Record a delivery: done, to be retried, or given up (a ledger entry for the ends)."""
        with self._lock:
            row = self._db.execute(
                "SELECT event_id, tries FROM outbox WHERE id = ?", (row_id,)
            ).fetchone()
            if row is None:
                return
            event_id, tries = row[0], row[1] + 1
            if delivered or tries >= NOTIFY_TRIES:
                state = "delivered" if delivered else "failed"
                self._db.execute(
                    "UPDATE outbox SET state = ?, tries = ? WHERE id = ?", (state, tries, row_id)
                )
                self._ledger.append(
                    LedgerEvent(
                        event_id=event_id,
                        timestamp=stamp(now),
                        type="admin",
                        outcome="notified" if delivered else "notification_failed",
                    )
                )
                return
            self._db.execute(
                "UPDATE outbox SET tries = ?, next_at = ? WHERE id = ?",
                (tries, now + NOTIFY_RETRY_SECONDS[tries - 1], row_id),
            )

    # ledger and decisions

    def _write(self, ask: dict[str, Any], suffix: str, at: float, **fields: Any) -> None:
        self._ledger.append(
            LedgerEvent(
                event_id=f"{ask_id(ask)}:{suffix}",
                timestamp=stamp(at),
                principal=Principal.model_validate(ask["principal"]),
                tool=ask["tool"],
                action=ask["action"],
                parameter_fingerprint=ask["fingerprint"],
                policy_version=ask["policy_version"],
                **fields,
            )
        )

    def _refused(self, ask: dict[str, Any], person: str, code: str, at: float) -> None:
        self._ledger.append(
            LedgerEvent(
                event_id=f"{ask_id(ask)}:refused:{int(at * 1000)}:{person}"[:128],
                timestamp=stamp(at),
                type="resolution",
                principal=Principal.model_validate(ask["principal"]),
                tool=ask["tool"],
                action=ask["action"],
                parameter_fingerprint=ask["fingerprint"],
                policy_version=ask["policy_version"],
                approver=person,
                outcome=f"refused:{code}",
            )
        )

    def _decide(self, ask: dict[str, Any], outcome: str, at: float) -> None:
        message = DecisionResolved(
            contract_version="0.2",
            type="decision.resolved",
            event_id=f"dec-{ask_id(ask)}",
            timestamp=stamp(at),
            source="governance-os",
            request_fingerprint=ask["fingerprint"],
            escalation_id=ask["escalation_id"],
            outcome=outcome,  # type: ignore[arg-type]
            approver=ask["approver"],
            rationale_ref=ask["rationale_ref"],
            grant=ask["grant"] if outcome == "approve" else None,
        )
        self._db.execute(
            "INSERT OR IGNORE INTO decisions (ask_id, source, message) VALUES (?, ?, ?)",
            (ask_id(ask), ask["source"], json.dumps(message.model_dump(mode="json"))),
        )

    def _expire(self, ask: dict[str, Any], reason: str, at: float) -> None:
        ask["state"] = "expired"
        ask["expired_reason"] = reason
        self._save(ask)
        self._write(ask, "expired", at, type="resolution", decision="expired", outcome=reason)
        if reason != "grant_expired":
            self._decide(ask, "expire", at)

    # the lifecycle

    def open(self, message: AskRequested, now: float) -> str:
        """Open an ask, or join the one this request already has (rules 1 to 5)."""
        principal = message.principal.model_dump(mode="json")
        digest = principal_digest(message.principal)
        eid = escalation_id(message.request_fingerprint, digest)
        with self._lock:
            self._sweep(now)
            latest = self._load(eid)
            attempt = 1
            if latest is not None:
                if self._joins(latest, now):
                    return eid
                attempt = latest["attempt"] + 1
            config = self._config
            tier = tier_of(config, message.tool)
            ladder = ladder_for(config, message.tool, message.parameters)
            warnings: list[str] = []
            if (
                tier in ("medium", "high")
                and principal["subject"] is not None
                and person_of(config, principal["subject"]) is None
            ):
                warnings.append("subject_unmatched")
            party = _party(principal)
            linked = self._db.execute(
                "SELECT escalation_id FROM asks"
                " WHERE party = ? AND state IN ('pending', 'approved')"
                " ORDER BY requested_at DESC, rowid DESC LIMIT 1",
                (party,),
            ).fetchone()
            ask: dict[str, Any] = {
                "escalation_id": eid,
                "attempt": attempt,
                "party": party,
                "state": "pending",
                "fingerprint": message.request_fingerprint,
                "principal": principal,
                "principal_digest": digest,
                "tool": message.tool,
                "action": message.action,
                "tier": tier,
                "parameters": REDACTOR.value(message.parameters)
                if message.parameters is not None
                else None,
                "parameter_hash": message.parameter_hash,
                "policy_version": message.policy_version,
                "source": message.source,
                "ladder": ladder,
                "step": 1,
                "step_started_at": now,
                "timeout_minutes": timeout_minutes(config),
                "ttl_minutes": ttl_minutes(config, message.tool),
                "requested_at": now,
                "expires_at": now + ttl_minutes(config, message.tool) * 60,
                "linked_to": linked[0] if linked is not None else None,
                "warnings": warnings,
                "approver": None,
                "rationale_ref": None,
                "rationale": None,
                "grant": None,
                "grant_id": None,
                "grant_expires_at": None,
                "expired_reason": None,
                "rejected_at": None,
            }
            self._save(ask, new=True)
            if not ladder or not usable(config, ladder):
                self._expire(ask, "no_ladder", now)
            else:
                self._queue(ask, now)
            return eid

    @staticmethod
    def _joins(ask: dict[str, Any], now: float) -> bool:
        """Whether a request with this escalation ID joins `ask` instead of opening a new one."""
        if ask["state"] in ("pending", "approved"):
            return True
        return bool(
            ask["state"] == "rejected" and now < ask["rejected_at"] + ask["ttl_minutes"] * 60
        )

    def _advance(self, ask: dict[str, Any], now: float) -> None:
        """Apply the timeouts and expiries that have passed by `now` (rules 4 and 7)."""
        if ask["state"] == "approved":
            if ask["grant_expires_at"] is not None and now >= ask["grant_expires_at"]:
                self._expire(ask, "grant_expired", ask["grant_expires_at"])
            return
        while ask["state"] == "pending":
            step_ends = ask["step_started_at"] + ask["timeout_minutes"] * 60
            if ask["expires_at"] <= step_ends:
                if now < ask["expires_at"]:
                    return
                self._expire(ask, "ttl", ask["expires_at"])
                return
            if now < step_ends:
                return
            if ask["step"] >= len(ask["ladder"]):
                self._expire(ask, "ladder_exhausted", step_ends)
                return
            ask["step"] += 1
            ask["step_started_at"] = step_ends
            self._save(ask)
            self._queue(ask, step_ends)
            self._write(
                ask,
                f"step-{ask['step']}",
                step_ends,
                type="escalation",
                decision="ask",
                triggering_rule="timeout",
                outcome=f"escalated:{ask['step']}",
            )

    def _sweep(self, now: float) -> None:
        for ask in self._open_asks():
            self._advance(ask, now)

    def sweep(self, now: float) -> None:
        with self._lock:
            self._sweep(now)

    def get(self, eid: str, now: float) -> dict[str, Any] | None:
        with self._lock:
            self._sweep(now)
            ask = self._load(eid)
            return None if ask is None else view(ask)

    def identity(self, eid: str, now: float) -> tuple[str, int, str] | None:
        """The escalation ID, attempt and fingerprint of the latest ask with this ID."""
        with self._lock:
            self._sweep(now)
            ask = self._load(eid)
            return None if ask is None else (eid, ask["attempt"], ask["fingerprint"])

    def pending_for(self, person: str, now: float) -> list[dict[str, Any]]:
        with self._lock:
            self._sweep(now)
            return [
                view(ask)
                for ask in self._open_asks()
                if ask["state"] == "pending" and refusal(self._config, ask, person)[1] is None
            ]

    def resolve(
        self, eid: str, person: str, outcome: str, rationale: str | None, now: float
    ) -> dict[str, Any]:
        """Approve or reject a pending ask (rules 6 to 8). Refusals are recorded and raised."""
        if rationale is not None and len(rationale) > MAX_RATIONALE:
            raise ValueError("the rationale is longer than 2000 characters")
        text = rationale if rationale is not None and rationale.strip() else None
        with self._lock:
            self._sweep(now)
            ask = self._load(eid)
            if ask is None:
                raise ResolveError("not_found")
            code: str | None = None
            step: int | None = None
            if ask["state"] != "pending":
                code = "expired" if ask["state"] == "expired" else "not_open"
            else:
                step, code = refusal(self._config, ask, person)
                if (
                    code is None
                    and outcome == "approve"
                    and ask["tier"] != "low"
                    and cooling_off(self._config, person, self.rules_since(now), now)
                ):
                    code = "cool_off"
                if code is None and outcome == "approve" and ask["tier"] == "high" and not text:
                    code = "rationale_required"
            if code is not None:
                self._refused(ask, person, code, now)
                raise ResolveError(code)
            assert step is not None  # noqa: S101
            ask["approver"] = person
            ask["rationale"] = text
            ask["rationale_ref"] = (
                "sha256:" + sha256_hex(text.encode("utf-8")) if text is not None else None
            )
            if outcome == "approve":
                grant, token = mint(
                    fingerprint=ask["fingerprint"],
                    digest=ask["principal_digest"],
                    tool=ask["tool"],
                    parameter_hash=ask["parameter_hash"],
                    approver=person,
                    ladder_step=step,
                    audience=ask["source"],
                    ttl_minutes=ask["ttl_minutes"],
                    now=now,
                    seed=self._seed(),
                )
                ask.update(
                    state="approved",
                    grant=token,
                    grant_id=grant.grant_id,
                    grant_expires_at=seconds_of(grant.expires_at),
                )
                self._save(ask)
                self._write(
                    ask,
                    "approved",
                    now,
                    type="resolution",
                    decision="approved",
                    approver=person,
                    approval_or_grant_ref=grant.grant_id,
                    outcome=ask["rationale_ref"],
                )
                self._decide(ask, "approve", now)
            else:
                ask["state"] = "rejected"
                ask["rejected_at"] = now
                self._save(ask)
                self._write(
                    ask,
                    "rejected",
                    now,
                    type="resolution",
                    decision="rejected",
                    approver=person,
                    outcome=ask["rationale_ref"],
                )
                self._decide(ask, "reject", now)
            return view(ask)

    def grant_used(self, grant_id: str, now: float) -> None:
        """An enforcement point accepted the grant: the ask is `used`."""
        with self._lock:
            row = self._db.execute(
                "SELECT doc FROM asks"
                " WHERE state = 'approved' AND json_extract(doc, '$.grant_id') = ?",
                (grant_id,),
            ).fetchone()
            if row is None:
                return
            ask = dict(json.loads(row[0]))
            ask["state"] = "used"
            self._save(ask)

    def decisions_after(self, source: str, after: int) -> tuple[list[dict[str, Any]], int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, message FROM decisions WHERE source = ? AND seq > ?"
                " ORDER BY seq LIMIT ?",
                (source, after, PAGE),
            ).fetchall()
        items = [{"seq": int(seq), "message": json.loads(text)} for seq, text in rows]
        return items, (items[-1]["seq"] if items else after)
