"""The decision service application (docs/SPEC.md section 6.2)."""

import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from ritvo.adapter_contract.grant import stamp
from ritvo.adapter_contract.messages import (
    AskRequested,
    ContractError,
    GrantUsed,
    InventoryReported,
    Message,
    RequestExecuted,
    decode,
)
from ritvo.adapter_contract.signing import HEADER_SIGNATURE, SignatureError, sign_response, verify
from ritvo.governance_os.escalation.asks import Asks, ResolveError
from ritvo.governance_os.service.approver_auth import verify_approver
from ritvo.governance_os.service.events import OUTBOUND, to_ledger_event
from ritvo.governance_os.service.inventories import ReportError, keep_report, read_report
from ritvo.governance_os.service.passkeys import Passkeys
from ritvo.governance_os.service.ui import add_ui
from ritvo.ledger.store import Ledger

log = logging.getLogger("ritvo.service")


def _grant_released(message: Message) -> str | None:
    """The ID of a grant this message says an enforcement point accepted (section 6.2)."""
    if isinstance(message, GrantUsed) and message.outcome == "accepted":
        return message.grant_id
    if isinstance(message, RequestExecuted):
        return message.grant_id
    return None


def create_app(
    ledger: Ledger,
    keys: Mapping[str, bytes],
    bundle_path: Path | None,
    jwks: dict[str, Any],
    clock: Callable[[], float] = time.time,
    asks: Asks | None = None,
    approver_keys: Mapping[str, Ed25519PublicKey] | None = None,
    passkeys: Passkeys | None = None,
    origin: str = "http://localhost:8740",
    inventories: Mapping[str, Path] | None = None,
) -> FastAPI:
    """The service. `keys` are the HMAC keys of the enforcement points, by `key_id`.

    Without `asks` the service has only the phase 1 endpoints.
    """
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def signed_path(request: Request) -> str:
        query = request.url.query
        return request.url.path + (f"?{query}" if query else "")

    def refuse_signature(exc: Exception) -> JSONResponse:
        # The reason is for the operator's log, not for the caller.
        log.warning("request refused: %s", exc)
        return JSONResponse({"error": "invalid_signature"}, status_code=401)

    async def authenticate(request: Request) -> tuple[bytes, JSONResponse | None]:
        body, _, refused = await authenticated(request)
        return body, refused

    async def authenticated(request: Request) -> tuple[bytes, str, JSONResponse | None]:
        body = await request.body()
        try:
            key_id = verify(
                request.method, signed_path(request), body, request.headers, keys, clock()
            )
        except SignatureError as exc:
            return body, "", refuse_signature(exc)
        return body, key_id, None

    async def approver(request: Request) -> tuple[bytes, str, JSONResponse | None]:
        body = await request.body()
        try:
            person = verify_approver(
                request.method,
                signed_path(request),
                body,
                request.headers,
                approver_keys or {},
                clock(),
            )
        except SignatureError as exc:
            return body, "", refuse_signature(exc)
        return body, person, None

    @app.post("/v1/events")
    async def events(request: Request) -> Response:
        body, key_id, refused = await authenticated(request)
        if refused is not None:
            return refused
        try:
            message = decode(body)
        except ContractError as exc:
            log.warning("message refused: %s", exc)
            return JSONResponse({"error": "invalid_message"}, status_code=400)
        if message.type in OUTBOUND:
            return JSONResponse(
                {"error": f"{message.type} is sent by the Governance OS, not to it"},
                status_code=400,
            )
        if message.source != key_id:
            log.warning("message refused: its source is not the key that signed it")
            return JSONResponse({"error": "invalid_message"}, status_code=400)
        report = None
        if isinstance(message, InventoryReported):
            try:
                report = read_report(message.inventory, key_id)
            except ReportError as exc:
                log.warning("message refused: %s", exc)
                return JSONResponse({"error": "invalid_message"}, status_code=400)
        duplicate = ledger.contains(message.event_id)
        written = ledger.append(to_ledger_event(message))
        kept_at = (inventories or {}).get(key_id)
        if report is not None and kept_at is not None and not duplicate:
            keep_report(report, kept_at)
        if asks is not None and not duplicate:
            if isinstance(message, AskRequested):
                asks.open(message, clock())
            elif (used := _grant_released(message)) is not None:
                asks.grant_used(used, clock())
        return JSONResponse({"accepted": True, "duplicate": duplicate, "seq": written.seq})

    @app.get("/v1/bundles/latest")
    async def bundle(request: Request) -> Response:
        _, key_id, refused = await authenticated(request)
        if refused is not None:
            return refused
        if bundle_path is None or not bundle_path.is_file():
            return JSONResponse({"error": "no bundle has been published"}, status_code=404)
        data = bundle_path.read_bytes()
        etag = '"' + hashlib.sha256(data).hexdigest() + '"'
        proof = request.headers[HEADER_SIGNATURE]
        if request.headers.get("if-none-match") == etag:
            headers = {"ETag": etag, **sign_response(proof, 304, etag, keys[key_id])}
            return Response(status_code=304, headers=headers)
        headers = {"ETag": etag, **sign_response(proof, 200, etag, keys[key_id])}
        return Response(data, media_type="application/json", headers=headers)

    @app.get("/v1/keys")
    async def public_keys() -> Response:
        return Response(json.dumps(jwks), media_type="application/json")

    if asks is None:
        return app

    if passkeys is not None:
        add_ui(app, asks, passkeys, ledger, origin, clock)

    @app.get("/v1/decisions")
    async def decisions(request: Request, after: int = 0) -> Response:
        _, key_id, refused = await authenticated(request)
        if refused is not None:
            return refused
        asks.sweep(clock())
        items, next_after = asks.decisions_after(key_id, max(after, 0))
        return JSONResponse({"decisions": items, "next": next_after})

    @app.get("/v1/asks")
    async def list_asks(request: Request) -> Response:
        _, person, refused = await approver(request)
        if refused is not None:
            return refused
        return JSONResponse({"asks": asks.pending_for(person, clock())})

    @app.get("/v1/asks/{escalation_id}")
    async def read_ask(request: Request, escalation_id: str) -> Response:
        _, _, refused = await approver(request)
        if refused is not None:
            return refused
        found = asks.get(escalation_id, clock())
        if found is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse(found)

    @app.post("/v1/asks/{escalation_id}/resolve")
    async def resolve(request: Request, escalation_id: str) -> Response:
        body, person, refused = await approver(request)
        if refused is not None:
            return refused
        try:
            data = json.loads(body.decode("utf-8"))
            outcome, rationale = data["outcome"], data.get("rationale")
            if outcome not in ("approve", "reject") or not (
                rationale is None or isinstance(rationale, str)
            ):
                raise ValueError
            done = asks.resolve(escalation_id, person, outcome, rationale, clock())
        except ResolveError as exc:
            status = 404 if exc.code == "not_found" else 409
            return JSONResponse({"error": exc.code}, status_code=status)
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        return JSONResponse(done)

    @app.post("/v1/approvers/{person}/enrol")
    async def enrol(request: Request, person: str) -> Response:
        _, signer, refused = await approver(request)
        if refused is not None:
            return refused
        if signer != person:
            return JSONResponse({"error": "not_you"}, status_code=403)
        if passkeys is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        code, expires = passkeys.new_code(person, clock())
        return JSONResponse({"code": code, "expires_at": stamp(expires)})

    return app
