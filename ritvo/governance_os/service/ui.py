"""The approvals page and its endpoints (docs/SPEC.md section 6.7)."""

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from ritvo.adapter_contract.grant import stamp
from ritvo.governance_os.escalation.asks import MAX_RATIONALE, Asks, ResolveError
from ritvo.governance_os.service.passkeys import PasskeyError, Passkeys
from ritvo.ledger.event import LedgerEvent
from ritvo.ledger.store import Ledger

log = logging.getLogger("ritvo.service")
HERE = Path(__file__).parent
COOKIE = "ritvo_session"
_TYPES = {
    "htmx.min.js": "application/javascript",
    "passkey.js": "application/javascript",
    "ritvo.css": "text/css",
}
STATIC = {name: ((HERE / "static" / name).read_bytes(), kind) for name, kind in _TYPES.items()}
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_env = Environment(
    loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"])
)


def _page(name: str, **context: Any) -> HTMLResponse:
    return HTMLResponse(_env.get_template(name).render(**context), headers=HEADERS)


def _json(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=HEADERS)


def _who(ask: dict[str, Any]) -> str:
    principal = ask["principal"]
    subject = principal.get("subject")
    actor = principal["actor"]["id"]
    owner = principal.get("owner")
    text = f"{actor} for {subject['id']}" if subject else f"{actor} (unattended)"
    return f"{text}; owner {owner}" if owner else text


def add_ui(
    app: FastAPI,
    asks: Asks,
    passkeys: Passkeys,
    ledger: Ledger,
    origin: str,
    clock: Callable[[], float],
) -> None:
    secure = origin.startswith("https://")

    def refuse(exc: Exception) -> JSONResponse:
        log.warning("passkey step refused: %s", exc)
        return _json({"error": "passkey_refused"}, 401)

    async def body_of(request: Request) -> dict[str, Any] | None:
        if request.headers.get("origin") != origin:
            return None
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    forbidden = _json({"error": "forbidden_origin"}, 403)
    invalid = _json({"error": "invalid_request"}, 400)
    no_session = _json({"error": "invalid_session"}, 401)

    def person_of(request: Request) -> str | None:
        return passkeys.session(request.cookies.get(COOKIE), clock())

    def record(kind: str, person: str, now: float) -> None:
        ledger.append(
            LedgerEvent(
                event_id=f"pk-{kind}-{person}-{int(now * 1000)}"[:128],
                timestamp=stamp(now),
                type="admin",
                approver=person,
                outcome=f"passkey_{kind}",
            )
        )

    @app.get("/ui/static/{name}")
    async def static(name: str) -> Response:
        asset = STATIC.get(name)
        if asset is None:
            return Response(status_code=404)
        headers = {**HEADERS, "Cache-Control": "no-cache"}
        return Response(asset[0], media_type=asset[1], headers=headers)

    @app.get("/approvals")
    async def approvals(request: Request) -> Response:
        return _page("approvals.html", person=person_of(request))

    @app.get("/enrol")
    async def enrol_page() -> Response:
        return _page("enrol.html", person=None)

    # enrolment

    @app.post("/ui/enrol/options")
    async def enrol_options(request: Request) -> Response:
        data = await body_of(request)
        if data is None:
            return forbidden
        person, code = data.get("person"), data.get("code")
        if not isinstance(person, str) or not isinstance(code, str):
            return invalid
        try:
            cid, options = passkeys.enrol_options(person, code, clock())
        except PasskeyError as exc:
            return refuse(exc)
        return _json({"challenge_id": cid, "options": options})

    @app.post("/ui/enrol/verify")
    async def enrol_verify(request: Request) -> Response:
        data = await body_of(request)
        if data is None:
            return forbidden
        person, code = data.get("person"), data.get("code")
        cid, credential = data.get("challenge_id"), data.get("credential")
        if not (
            isinstance(person, str)
            and isinstance(code, str)
            and isinstance(cid, str)
            and isinstance(credential, dict)
        ):
            return invalid
        now = clock()
        try:
            passkeys.enrol_verify(person, code, cid, credential, now)
        except PasskeyError as exc:
            return refuse(exc)
        record("enrolled", person, now)
        return _json({"enrolled": True})

    # login

    @app.post("/ui/login/options")
    async def login_options(request: Request) -> Response:
        if await body_of(request) is None:
            return forbidden
        cid, options = passkeys.login_options(clock())
        return _json({"challenge_id": cid, "options": options})

    @app.post("/ui/login/verify")
    async def login_verify(request: Request) -> Response:
        data = await body_of(request)
        if data is None:
            return forbidden
        cid, credential = data.get("challenge_id"), data.get("credential")
        if not isinstance(cid, str) or not isinstance(credential, dict):
            return invalid
        now = clock()
        try:
            person = passkeys.login_verify(cid, credential, now)
        except PasskeyError as exc:
            return refuse(exc)
        record("login", person, now)
        response = _json({"person": person})
        response.set_cookie(
            COOKIE,
            passkeys.open_session(person, now),
            max_age=600,
            httponly=True,
            samesite="strict",
            secure=secure,
            path="/",
        )
        return response

    @app.post("/ui/logout")
    async def logout(request: Request) -> Response:
        if await body_of(request) is None:
            return forbidden
        passkeys.end_session(request.cookies.get(COOKIE))
        response = _json({"signed_out": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    # reading

    @app.get("/ui/asks")
    async def list_asks(request: Request) -> Response:
        person = person_of(request)
        if person is None:
            return no_session
        return _page("asks.html", asks=asks.pending_for(person, clock()))

    @app.get("/ui/asks/{escalation_id}")
    async def read_ask(request: Request, escalation_id: str) -> Response:
        if person_of(request) is None:
            return no_session
        ask = asks.get(escalation_id, clock())
        if ask is None:
            return _json({"error": "not_found"}, 404)
        step = ask["step"]
        return _page(
            "ask.html",
            ask=ask,
            who=_who(ask),
            role=ask["ladder"][step - 1] if 0 < step <= len(ask["ladder"]) else "",
            parameters=json.dumps(ask["parameters"], indent=2, sort_keys=True),
        )

    # deciding

    def decision_input(data: dict[str, Any]) -> tuple[str, str | None] | None:
        outcome, rationale = data.get("outcome"), data.get("rationale")
        if outcome not in ("approve", "reject"):
            return None
        if rationale is not None and (
            not isinstance(rationale, str) or len(rationale) > MAX_RATIONALE
        ):
            return None
        return str(outcome), rationale

    @app.post("/ui/asks/{escalation_id}/challenge")
    async def challenge(request: Request, escalation_id: str) -> Response:
        data = await body_of(request)
        if data is None:
            return forbidden
        person = person_of(request)
        if person is None:
            return no_session
        decided = decision_input(data)
        if decided is None:
            return invalid
        now = clock()
        identity = asks.identity(escalation_id, now)
        if identity is None:
            return _json({"error": "not_found"}, 404)
        try:
            cid, options = passkeys.decision_options(person, identity, *decided, now)
        except PasskeyError as exc:
            return refuse(exc)
        return _json({"challenge_id": cid, "options": options})

    @app.post("/ui/asks/{escalation_id}/decide")
    async def decide(request: Request, escalation_id: str) -> Response:
        data = await body_of(request)
        if data is None:
            return forbidden
        person = person_of(request)
        if person is None:
            return no_session
        decided = decision_input(data)
        cid, credential = data.get("challenge_id"), data.get("credential")
        if decided is None or not isinstance(cid, str) or not isinstance(credential, dict):
            return invalid
        now = clock()
        identity = asks.identity(escalation_id, now)
        if identity is None:
            return _json({"error": "not_found"}, 404)
        try:
            passkeys.decision_verify(person, identity, *decided, cid, credential, now)
        except PasskeyError as exc:
            return refuse(exc)
        try:
            done = asks.resolve(escalation_id, person, decided[0], decided[1], now)
        except ResolveError as exc:
            return _json({"error": exc.code}, 404 if exc.code == "not_found" else 409)
        return _json(done)
