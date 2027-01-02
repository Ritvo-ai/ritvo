"""The MCP middleware for the official Python SDK (docs/SPEC.md section 5.12).

`protect(server, "ritvo.yaml")` is the whole of adopting it, and `.remove()` the whole of
undoing it. It needs the `mcp` extra: `pip install ritvo[mcp]`.
"""

import asyncio
import inspect
import json
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.types import CallToolResult, ListToolsResult, TextContent

from ritvo.adapter_contract.fingerprint import parameter_hash, principal_digest
from ritvo.adapter_contract.grant import Grant, GrantError, peek
from ritvo.enforcement.evaluate import Result, ledger_event
from ritvo.enforcement.events import (
    ask_requested,
    call_denied,
    grant_used,
    inventory_reported,
    request_executed,
)
from ritvo.enforcement.grants import GrantStoreError, Request, check, only_digest_differs
from ritvo.enforcement.identity.tokens import TokenError
from ritvo.enforcement.refusal import (
    DEFAULT_TTL_MINUTES,
    escalation_of,
    grant_refused_body,
    refusal_body,
    stamp,
)
from ritvo.enforcement.runtime import Runtime, build_runtime
from ritvo.enforcement.self_report import SelfReport
from ritvo.ledger.event import LedgerEvent
from ritvo.secrets.access import Secrets

log = logging.getLogger("ritvo.enforcement")
ACTION = "tools/call"
GRANT_META_KEY = "ai.ritvo/grant"


class Protection:
    """What `protect` returns: the handle that undoes it."""

    def __init__(self, server: Any, runtime: Runtime, middleware: Any) -> None:
        self._server = server
        self.runtime = runtime
        self._middleware = middleware
        self._removed = False

    def refresh(self) -> bool:
        """Fetch the bundle from the decision service now."""
        return self.runtime.refresh(force=True)

    def remove(self) -> None:
        """Take the middleware out again and close what it opened. A second call does nothing."""
        if self._removed:
            return
        self._removed = True
        middleware = self._server.middleware
        if self._middleware in middleware:
            middleware.remove(self._middleware)
        self.runtime.close()


def _tool_ttl(runtime: Runtime, tool: str) -> int | None:
    bundle = runtime.store.bundle
    entry = next((t for t in bundle.tools if t.id == tool), None) if bundle else None
    return entry.approval_ttl_minutes if entry else None


def _error(body: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(body))],
        is_error=True,
        structured_content=body,
    )


def protect(server: Any, config_path: str | Path, secrets: Secrets | None = None) -> Protection:
    """Add Ritvo to an MCP server's middleware. Nothing else about the server changes."""
    runtime = build_runtime(Path(config_path), secrets)
    boundary = runtime.evaluator.boundary
    source = runtime.config.enforcement[0].id
    report = SelfReport(source)

    async def ritvo_middleware(ctx: Any, call_next: Any) -> Any:
        if ctx.method == "tools/list":
            answer = await call_next(ctx)
            _report_tools(runtime, report, answer, source)
            return answer
        if ctx.method != "tools/call":
            return await call_next(ctx)
        params = ctx.params or {}
        tool = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(tool, str) or not isinstance(arguments, dict):
            return await call_next(ctx)
        access = get_access_token()
        token = access.token if access is not None else None
        if runtime.store.is_stale():
            await anyio.to_thread.run_sync(runtime.refresh)
        now = runtime.clock()
        result = runtime.evaluator.evaluate(token, tool, ACTION, arguments)
        _record(runtime, result, tool, boundary, now)
        if result.action == "allow":
            return await call_next(ctx)
        if result.action == "ask":
            meta = params.get("_meta")
            presented = meta.get(GRANT_META_KEY) if isinstance(meta, dict) else None
            kind, found = await anyio.to_thread.run_sync(
                _find_grant, runtime, result, tool, arguments, presented, boundary, now
            )
            if kind == "refused":
                return _error(grant_refused_body(str(found)))
            if kind == "store":
                return _error({"error": "denied", "reason": "grant_store_unavailable"})
            if kind == "grant":
                assert isinstance(found, Grant)  # noqa: S101
                return await _run_with_grant(
                    runtime, ctx, call_next, result, found, tool, boundary, source
                )
        if result.action == "ask" and _was_rejected(runtime, result, tool, boundary, now):
            return _error({"error": "denied", "reason": "rejected"})
        _report(runtime, result, tool, arguments, boundary, source, now)
        if result.action == "ask":
            _wait_on(runtime, result, tool, now)
        return _error(refusal_body(result, _tool_ttl(runtime, tool), now))

    server.middleware.append(ritvo_middleware)
    _report_at_start(runtime, server, source)
    runtime.start_polling()
    return Protection(server, runtime, ritvo_middleware)


def _grant_entry(
    runtime: Runtime,
    result: Result,
    tool: str,
    boundary: Any,
    now: float,
    outcome: str,
    grant: Grant | None,
) -> None:
    runtime.ledger.append(
        LedgerEvent(
            event_id=f"evt-{uuid.uuid4().hex}",
            timestamp=stamp(now),
            type="grant",
            principal=result.principal,
            boundary=boundary,
            tool=tool,
            action=ACTION,
            parameter_fingerprint=result.fingerprint,
            policy_version=result.policy_version,
            mode=result.mode,
            approver=grant.approver if grant is not None else None,
            approval_or_grant_ref=grant.grant_id if grant is not None else None,
            outcome=outcome,
        )
    )


def _report_tools(runtime: Runtime, report: SelfReport, answer: Any, source: str) -> None:
    """Send what the server offers when it changes. It never changes or delays the answer."""
    if runtime.service is None:
        return
    timestamp = stamp(runtime.clock())
    try:
        inventory = report.seen(answer, timestamp)
        if inventory is None:
            return
        message = inventory_reported(inventory, source, f"evt-{uuid.uuid4().hex}", timestamp)
    except Exception:
        log.warning("the server's tools could not be reported")
        return
    _send_later(runtime, message)


def _report_at_start(runtime: Runtime, server: Any, source: str) -> None:
    """Report the tools registered so far. A low-level Server cannot list them without a client."""
    listing = getattr(server, "list_tools", None)
    if runtime.service is None or not inspect.iscoroutinefunction(listing):
        return
    timestamp = stamp(runtime.clock())
    try:
        # In a thread of its own, because `protect` may be called inside a running event loop.
        with ThreadPoolExecutor(max_workers=1) as pool:
            tools = pool.submit(anyio.run, listing).result()
        # A report of its own, so the first `tools/list` sends again if this one is lost.
        inventory = SelfReport(source).seen(ListToolsResult(tools=tools), timestamp)
        if inventory is not None:
            runtime.send(
                inventory_reported(inventory, source, f"evt-{uuid.uuid4().hex}", timestamp)
            )
    except Exception:
        log.warning("the server's tools could not be reported")


def _send_later(runtime: Runtime, message: Any) -> None:
    if runtime.service is None:
        return
    asyncio.get_running_loop().create_task(_send(runtime, message))


def _use(runtime: Runtime, grant: Grant, now: float) -> tuple[str, Any]:
    try:
        runtime.grants.mark_used(grant.grant_id, now)
    except GrantError as exc:
        return "refused", exc.code
    except GrantStoreError:
        log.warning("the grant store cannot be written; the call is refused")
        return "store", None
    return "grant", grant


def _find_grant(
    runtime: Runtime,
    result: Result,
    tool: str,
    arguments: dict[str, Any],
    presented: Any,
    boundary: Any,
    now: float,
) -> tuple[str, Any]:
    """A grant that releases this ask: the one presented, or one held (section 5.12)."""
    assert result.principal is not None and result.fingerprint is not None  # noqa: S101
    request = Request(
        result.fingerprint, principal_digest(result.principal), tool, parameter_hash(arguments)
    )
    if presented is not None:
        token = presented if isinstance(presented, str) else ""
        try:
            grant = check(token, request, runtime.audience, runtime.grant_keys, now, runtime.grants)
        except GrantError as exc:
            _grant_entry(runtime, result, tool, boundary, now, f"refused:{exc.code}", None)
            _refused_event(runtime, token, request.fingerprint, now)
            return "refused", exc.code
        except GrantStoreError:
            return "store", None
        return _use(runtime, grant, now)
    runtime.fetch_for(result.fingerprint)
    try:
        held = runtime.grants.held_for(result.fingerprint)
    except GrantStoreError:
        log.warning("the grant store cannot be read")
        return "none", None
    for token in held:
        try:
            grant = check(token, request, runtime.audience, runtime.grant_keys, now, runtime.grants)
        except GrantError as exc:
            if exc.code in ("grant_expired", "grant_used", "grant_malformed"):
                runtime.grants.drop(token)
            elif exc.code == "grant_mismatch" and only_digest_differs(peek(token), request):
                _grant_entry(
                    runtime, result, tool, boundary, now, "refused:grant_mismatch", peek(token)
                )
            continue
        except GrantStoreError:
            return "store", None
        return _use(runtime, grant, now)
    return "none", None


def _refused_event(runtime: Runtime, token: str, fingerprint: str, now: float) -> None:
    """`grant.used` with `refused`, when the grant's ID can be read."""
    if runtime.service is None:
        return
    try:
        grant_id = peek(token).grant_id
    except GrantError:
        return
    message = grant_used(
        fingerprint, grant_id, "refused", runtime.audience, f"evt-{uuid.uuid4().hex}", stamp(now)
    )
    try:
        runtime.send(message)
    except Exception:
        log.warning("an event could not be sent")


async def _run_with_grant(
    runtime: Runtime,
    ctx: Any,
    call_next: Any,
    result: Result,
    grant: Grant,
    tool: str,
    boundary: Any,
    source: str,
) -> Any:
    started = time.monotonic()
    outcome = await call_next(ctx)
    latency = int((time.monotonic() - started) * 1000)
    now = runtime.clock()
    _grant_entry(runtime, result, tool, boundary, now, "accepted", grant)
    is_error = (
        outcome.get("isError") if isinstance(outcome, dict) else getattr(outcome, "is_error", False)
    )
    fingerprint = result.fingerprint or ""
    _send_later(
        runtime,
        grant_used(
            fingerprint, grant.grant_id, "accepted", source, f"evt-{uuid.uuid4().hex}", stamp(now)
        ),
    )
    _send_later(
        runtime,
        request_executed(
            fingerprint,
            grant.grant_id,
            "error" if is_error else "success",
            latency,
            source,
            f"evt-{uuid.uuid4().hex}",
            stamp(now),
        ),
    )
    return outcome


def _was_rejected(runtime: Runtime, result: Result, tool: str, boundary: Any, now: float) -> bool:
    """An ask rejected within the tool's TTL is refused, with no new ask (section 5.12)."""
    try:
        if not runtime.grants.rejected(escalation_of(result), now):
            return False
    except GrantStoreError:
        log.warning("the grant store cannot be read")
        return False
    runtime.ledger.append(
        LedgerEvent(
            event_id=f"evt-{uuid.uuid4().hex}",
            timestamp=stamp(now),
            type="decision",
            principal=result.principal,
            boundary=boundary,
            tool=tool,
            action=ACTION,
            parameter_fingerprint=result.fingerprint,
            policy_version=result.policy_version,
            mode=result.mode,
            decision="deny",
            outcome="rejected",
        )
    )
    return True


def _wait_on(runtime: Runtime, result: Result, tool: str, now: float) -> None:
    """Record an ask this point raised, so it fetches the decision (section 5.12)."""
    if runtime.service is None or result.principal is None or result.fingerprint is None:
        return
    ttl = _tool_ttl(runtime, tool) or DEFAULT_TTL_MINUTES
    try:
        runtime.grants.wait_on(escalation_of(result), result.fingerprint, now + ttl * 60, ttl * 60)
    except GrantStoreError:
        log.warning("the grant store cannot be written")


def _record(runtime: Runtime, result: Result, tool: str, boundary: Any, now: float) -> None:
    """One ledger entry for a call with a principal, or an observed call that had no token."""
    if result.principal is None and result.reason != "no_token":
        return
    event_id = f"evt-{uuid.uuid4().hex}"
    runtime.ledger.append(ledger_event(result, tool, ACTION, boundary, event_id, stamp(now)))


def _report(
    runtime: Runtime,
    result: Result,
    tool: str,
    arguments: dict[str, Any],
    boundary: Any,
    source: str,
    now: float,
) -> None:
    """Send the event for an ask or a deny. It is never waited on and never changes the outcome."""
    if runtime.service is None or result.principal is None:
        return
    event_id = f"evt-{uuid.uuid4().hex}"
    if result.action == "ask":
        message: Any = ask_requested(
            result, tool, ACTION, arguments, boundary, source, event_id, stamp(now)
        )
    elif result.action == "deny":
        message = call_denied(
            result, tool, ACTION, arguments, boundary, source, event_id, stamp(now)
        )
    else:
        return
    asyncio.get_running_loop().create_task(_send(runtime, message))


async def _send(runtime: Runtime, message: Any) -> None:
    try:
        await anyio.to_thread.run_sync(runtime.send, message)
    except Exception:
        log.warning("an event could not be sent")


class _RitvoVerifier(TokenVerifier):
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            validated = self._runtime.validator.validate(token)
        except TokenError:
            return None
        claims = validated.claims
        subject = claims.get(validated.issuer.claims_map.subject.split(".")[0])
        scope = claims.get(validated.issuer.claims_map.scopes.split(".")[0], "")
        scopes = scope.split() if isinstance(scope, str) else list(scope)
        return AccessToken(
            token=token,
            client_id=str(subject),
            scopes=[str(item) for item in scopes],
            expires_at=int(claims["exp"]),
            resource=validated.issuer.audience,
            subject=str(subject) if subject is not None else None,
            claims=claims,
        )


def token_verifier(config_path: str | Path, secrets: Secrets | None = None) -> TokenVerifier:
    """A token verifier for a server that has none, built from the same ritvo.yaml."""
    runtime = build_runtime(Path(config_path), secrets)
    runtime.close()  # only the validator is used, so no ledger, grant store or client stays open
    return _RitvoVerifier(runtime)
