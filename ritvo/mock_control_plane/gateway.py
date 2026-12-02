"""The mock gateway: identify the caller, evaluate, refuse or pass, hold, release, write the ledger.

It does no provider proxying, spend enforcement or credential custody, and must not be given any.
It holds a call that needs an approval, in memory, and runs it once when the decision service
says it is approved (docs/SPEC.md section 6.4).
"""

import fnmatch
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from ritvo.adapter_contract.grant import GrantError, peek, seconds_of
from ritvo.adapter_contract.messages import DecisionResolved, Message
from ritvo.config.schema import Config
from ritvo.enforcement.evaluate import Evaluator, Result, ledger_event
from ritvo.enforcement.events import (
    ask_requested,
    call_denied,
    request_executed,
    request_expired,
)
from ritvo.enforcement.refusal import DEFAULT_TTL_MINUTES, ask_body, escalation_of, stamp
from ritvo.ledger.event import LedgerEvent
from ritvo.ledger.store import Ledger

Upstream = Callable[[dict[str, Any]], Any]
REFRESH_SECONDS = 30


class Link(Protocol):
    """The mock's whole connection to the decision service (section 6.4)."""

    def send(self, message: Message) -> bool:
        """True only when the service accepted the message."""

    def fetch(self, after: int) -> tuple[list[DecisionResolved], int] | None:
        """The decisions after a cursor and the new cursor; None when the service is down."""

    def refresh_bundle(self) -> bool:
        """Ask for the latest bundle."""


@dataclass(frozen=True)
class Response:
    status: int
    body: dict[str, Any]


@dataclass
class _Held:
    escalation_id: str
    result: Result
    tool: str
    action: str
    parameters: dict[str, Any]
    expires_at: float
    state: str = "held"
    until: float = 0.0
    response: Response | None = None


class MockGateway:
    def __init__(
        self,
        config: Config,
        evaluator: Evaluator,
        ledger: Ledger,
        upstreams: dict[str, Upstream],
        link: Link | None = None,
        source: str = "mock-gateway",
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._evaluator = evaluator
        self._ledger = ledger
        self._upstreams = upstreams
        self._link = link
        self._source = source
        self._clock = clock
        self._lock = threading.RLock()
        self._held: dict[str, _Held] = {}
        self._cursor = 0
        self._last_refresh = float("-inf")

    def resolve_tool(self, method: str, path: str) -> str | None:
        """The tool whose `match` has this method and a path pattern that fits."""
        for tool in self._config.tools:
            match = tool.match
            if match and match.method == method and fnmatch.fnmatch(path, match.path):
                return tool.id
        return None

    def call(self, token: str, method: str, path: str, parameters: dict[str, Any]) -> Response:
        tool = self.resolve_tool(method, path)
        if tool is None:
            return Response(404, {"error": "no_route"})
        action = f"{method} {path}"
        boundary = self._evaluator.boundary
        now = self._clock()
        self._refresh(now)
        event_id = f"evt-{uuid.uuid4().hex}"
        result = self._evaluator.evaluate(token, tool, action, parameters)
        if result.principal is not None:
            self._ledger.append(ledger_event(result, tool, action, boundary, event_id, stamp(now)))
        if result.action == "refuse":
            return Response(401, {"error": result.reason})
        if result.action == "ask":
            return self._ask(result, tool, action, parameters, now)
        if result.action == "deny":
            if self._link is not None:
                self._link.send(
                    call_denied(
                        result,
                        tool,
                        action,
                        parameters,
                        boundary,
                        self._source,
                        f"deny-{event_id}",
                        stamp(now),
                    )
                )
            return Response(403, {"error": "denied", "reason": result.reason})
        upstream = self._upstreams.get(tool)
        return Response(200, {"result": upstream(parameters) if upstream else {"ok": True}})

    def poll(self) -> None:
        """Fetch decisions now, apply them, and expire what has passed its time."""
        with self._lock:
            self._poll(self._clock())

    # holding

    def _ask(
        self, result: Result, tool: str, action: str, parameters: dict[str, Any], now: float
    ) -> Response:
        eid = escalation_of(result)
        body = ask_body(result, self._ttl(tool), now)
        if self._link is None:
            return Response(403, body)
        with self._lock:
            if eid in self._held:
                self._poll(now)
            held = self._held.get(eid)
            if held is not None and held.state == "released":
                del self._held[eid]
                assert held.response is not None  # noqa: S101
                return held.response
            if held is not None and held.state == "rejected":
                if now < held.until:
                    return Response(403, {"error": "denied", "reason": "rejected"})
                del self._held[eid]
            elif held is not None and held.state == "held":
                return Response(403, body)
            message = ask_requested(
                result,
                tool,
                action,
                parameters,
                self._evaluator.boundary,
                self._source,
                f"ask-evt-{uuid.uuid4().hex}",
                stamp(now),
            )
            if not self._link.send(message):
                return Response(503, {"error": "decision_service_unavailable", "retry": True})
            expires_at = now + (self._ttl(tool) * 60)
            self._held[eid] = _Held(eid, result, tool, action, parameters, expires_at)
            return Response(403, body)

    def _poll(self, now: float) -> None:
        if self._link is not None:
            fetched = self._link.fetch(self._cursor)
            if fetched is not None:
                decisions, self._cursor = fetched
                for decision in decisions:
                    self._apply(decision, now)
        self._expire_due(now)

    def _apply(self, decision: DecisionResolved, now: float) -> None:
        held = self._held.get(decision.escalation_id)
        if (
            held is None
            or held.result.fingerprint != decision.request_fingerprint
            or held.state not in ("held", "expired")
        ):
            return
        if decision.outcome == "approve":
            if held.state == "expired" or now >= held.expires_at:
                self._late(held, decision, now)
            else:
                self._release(held, decision, now)
        elif held.state == "held" and decision.outcome == "reject":
            held.state = "rejected"
            held.until = seconds_of(decision.timestamp) + self._ttl(held.tool) * 60
        elif held.state == "held" and decision.outcome == "expire":
            self._expire(held, "expired_by_service", now)

    def _release(self, held: _Held, decision: DecisionResolved, now: float) -> None:
        started = time.monotonic()
        upstream = self._upstreams.get(held.tool)
        outcome = "success"
        try:
            response = Response(
                200, {"result": upstream(held.parameters) if upstream else {"ok": True}}
            )
        except Exception:
            outcome = "error"
            response = Response(502, {"error": "upstream_error"})
        latency = int((time.monotonic() - started) * 1000)
        held.state, held.response = "released", response
        grant_id = _grant_id(decision.grant)
        self._write(
            held,
            now,
            decision="approved",
            approver=decision.approver,
            approval_or_grant_ref=grant_id,
            outcome="executed" if outcome == "success" else "execution_error",
        )
        self._tell(
            request_executed(
                held.result.fingerprint or "",
                grant_id,
                outcome,
                latency,
                self._source,
                f"evt-{uuid.uuid4().hex}",
                stamp(now),
            )
        )

    def _late(self, held: _Held, decision: DecisionResolved, now: float) -> None:
        """An approval that came after the held call's time: refused and recorded."""
        held.state = "expired"
        self._write(held, now, approver=decision.approver, outcome="refused:late_approval")
        self._tell(
            request_expired(
                held.result.fingerprint or "",
                "late_approval",
                self._source,
                f"evt-{uuid.uuid4().hex}",
                stamp(now),
            )
        )

    def _expire(self, held: _Held, reason: str, now: float) -> None:
        held.state = "expired"
        self._write(held, now, decision="expired", outcome=reason)
        self._tell(
            request_expired(
                held.result.fingerprint or "",
                reason,
                self._source,
                f"evt-{uuid.uuid4().hex}",
                stamp(now),
            )
        )

    def _expire_due(self, now: float) -> None:
        for held in self._held.values():
            if held.state == "held" and now >= held.expires_at:
                self._expire(held, "ttl", now)

    def _write(self, held: _Held, now: float, **fields: Any) -> None:
        result = held.result
        self._ledger.append(
            LedgerEvent(
                event_id=f"evt-{uuid.uuid4().hex}",
                timestamp=stamp(now),
                type="resolution",
                principal=result.principal,
                boundary=self._evaluator.boundary,
                tool=held.tool,
                action=held.action,
                parameter_fingerprint=result.fingerprint,
                policy_version=result.policy_version,
                mode=result.mode,
                **fields,
            )
        )

    def _tell(self, message: Message) -> None:
        """An event that is sent if the service can be reached and otherwise dropped."""
        if self._link is not None:
            self._link.send(message)

    # the bundle

    def _refresh(self, now: float) -> None:
        """Ask for a bundle when the one held is missing or stale, at most every 30 seconds."""
        if self._link is None or not self._evaluator.store.is_stale():
            return
        if now - self._last_refresh < REFRESH_SECONDS:
            return
        self._last_refresh = now
        self._link.refresh_bundle()

    def _ttl(self, tool: str) -> int:
        bundle = self._evaluator.store.bundle
        entry = next((t for t in bundle.tools if t.id == tool), None) if bundle else None
        return entry.approval_ttl_minutes or DEFAULT_TTL_MINUTES if entry else DEFAULT_TTL_MINUTES


def _grant_id(token: str | None) -> str | None:
    """The ID in a grant's payload. The mock does not check the grant."""
    if token is None:
        return None
    try:
        return peek(token).grant_id
    except GrantError:
        return None
