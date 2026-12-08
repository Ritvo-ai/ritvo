"""The approvals page and its passkeys (docs/SPEC.md section 6.7)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from authenticator import UP, Authenticator
from harness import Harness, body

from ritvo.governance_os.service.ui import _env

ORIGIN = "http://localhost:8740"
ORDER = {"order_value": 500}
JSON = {"Origin": ORIGIN}


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    harness = Harness(tmp_path)
    yield harness
    harness.close()


def post(h: Harness, path: str, data: Any, origin: str | None = ORIGIN) -> Any:
    headers = {"Origin": origin} if origin is not None else {}
    return h.http.post(path, json=data, headers=headers)


def enrol(h: Harness, person: str) -> Authenticator:
    """Enrol a passkey the way an approver does: a code from a signed request, then the page."""
    issued = h.as_approver(person, "POST", f"/v1/approvers/{person}/enrol")
    assert issued.status_code == 200, issued.text
    code = issued.json()["code"]
    start = post(h, "/ui/enrol/options", {"person": person, "code": code})
    assert start.status_code == 200, start.text
    key = Authenticator(person)
    done = post(
        h,
        "/ui/enrol/verify",
        {
            "person": person,
            "code": code,
            "challenge_id": start.json()["challenge_id"],
            "credential": key.create(start.json()["options"]),
        },
    )
    assert done.status_code == 200, done.text
    return key


def login(h: Harness, key: Authenticator) -> None:
    start = post(h, "/ui/login/options", {})
    done = post(
        h,
        "/ui/login/verify",
        {
            "challenge_id": start.json()["challenge_id"],
            "credential": key.get(start.json()["options"]),
        },
    )
    assert done.status_code == 200, done.text
    assert done.json() == {"person": key.person}


def ask(h: Harness) -> str:
    result = h.call(h.token(), "broker.order", ORDER)
    eid = str(body(result)["escalation_id"])
    h.wait_for_ask(eid)
    return eid


def challenge(h: Harness, eid: str, outcome: str, rationale: str | None) -> Any:
    return post(h, f"/ui/asks/{eid}/challenge", {"outcome": outcome, "rationale": rationale})


def decide(
    h: Harness,
    key: Authenticator,
    eid: str,
    outcome: str = "approve",
    rationale: str | None = "within the band",
    **sign: Any,
) -> Any:
    start = challenge(h, eid, outcome, rationale)
    assert start.status_code == 200, start.text
    return post(
        h,
        f"/ui/asks/{eid}/decide",
        {
            "outcome": outcome,
            "rationale": rationale,
            "challenge_id": start.json()["challenge_id"],
            "credential": key.get(start.json()["options"], **sign),
        },
    )


# Enrolment


def test_a_passkey_is_enrolled_with_a_one_time_code(h: Harness) -> None:
    enrol(h, "dana")
    entries = [e for e in h.service.ledger.entries() if e.entry.outcome == "passkey_enrolled"]
    assert [e.entry.approver for e in entries] == ["dana"] and entries[0].entry.type == "admin"


def test_a_code_works_once_and_a_wrong_one_not_at_all(h: Harness) -> None:
    code = h.as_approver("dana", "POST", "/v1/approvers/dana/enrol").json()["code"]
    assert post(h, "/ui/enrol/options", {"person": "dana", "code": "wrong"}).status_code == 401
    assert post(h, "/ui/enrol/options", {"person": "hugo", "code": code}).status_code == 401
    start = post(h, "/ui/enrol/options", {"person": "dana", "code": code})
    key = Authenticator("dana")
    sent = {
        "person": "dana",
        "code": code,
        "challenge_id": start.json()["challenge_id"],
        "credential": key.create(start.json()["options"]),
    }
    assert post(h, "/ui/enrol/verify", sent).status_code == 200
    assert post(h, "/ui/enrol/options", {"person": "dana", "code": code}).status_code == 401


def test_a_code_expires_and_a_new_one_voids_the_old(h: Harness) -> None:
    first = h.as_approver("dana", "POST", "/v1/approvers/dana/enrol").json()["code"]
    second = h.as_approver("dana", "POST", "/v1/approvers/dana/enrol").json()["code"]
    assert post(h, "/ui/enrol/options", {"person": "dana", "code": first}).status_code == 401
    h.advance(601)
    assert post(h, "/ui/enrol/options", {"person": "dana", "code": second}).status_code == 401


def test_only_the_person_can_ask_for_their_code(h: Harness) -> None:
    response = h.as_approver("dana", "POST", "/v1/approvers/hugo/enrol")
    assert response.status_code == 403 and response.json() == {"error": "not_you"}
    assert h.http.post("/v1/approvers/hugo/enrol").status_code == 401


def test_an_assertion_from_the_wrong_origin_does_not_enrol(h: Harness) -> None:
    code = h.as_approver("dana", "POST", "/v1/approvers/dana/enrol").json()["code"]
    start = post(h, "/ui/enrol/options", {"person": "dana", "code": code})
    key = Authenticator("dana")
    sent = {
        "person": "dana",
        "code": code,
        "challenge_id": start.json()["challenge_id"],
        "credential": key.create(start.json()["options"], origin="https://evil.example"),
    }
    assert post(h, "/ui/enrol/verify", sent).json() == {"error": "passkey_refused"}


# Login and session


def test_login_opens_a_read_only_session(h: Harness) -> None:
    key = enrol(h, "dana")
    assert h.http.get("/ui/asks").status_code == 401
    login(h, key)
    assert h.http.get("/ui/asks").status_code == 200
    assert "Signed in as" in h.http.get("/approvals").text
    cookie = h.http.cookies.jar
    assert [c for c in cookie if c.name == "ritvo_session"]
    assert any(e.entry.outcome == "passkey_login" for e in h.service.ledger.entries())


def test_the_session_cookie_is_http_only_and_strict(h: Harness) -> None:
    key = enrol(h, "dana")
    start = post(h, "/ui/login/options", {})
    done = post(
        h,
        "/ui/login/verify",
        {
            "challenge_id": start.json()["challenge_id"],
            "credential": key.get(start.json()["options"]),
        },
    )
    header = done.headers["set-cookie"].lower()
    assert "httponly" in header and "samesite=strict" in header


def test_a_session_ends_after_ten_minutes_and_at_logout(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    h.advance(601)
    assert h.http.get("/ui/asks").status_code == 401
    login(h, key)
    assert post(h, "/ui/logout", {}).status_code == 200
    assert h.http.get("/ui/asks").status_code == 401


def test_login_with_an_unknown_passkey_is_refused(h: Harness) -> None:
    stranger = Authenticator("dana")
    start = post(h, "/ui/login/options", {})
    done = post(
        h,
        "/ui/login/verify",
        {
            "challenge_id": start.json()["challenge_id"],
            "credential": stranger.get(start.json()["options"]),
        },
    )
    assert done.status_code == 401 and done.json() == {"error": "passkey_refused"}


def test_a_post_from_another_origin_is_refused(h: Harness) -> None:
    for origin in ("https://evil.example", None):
        response = post(h, "/ui/login/options", {}, origin=origin)
        assert response.status_code == 403 and response.json() == {"error": "forbidden_origin"}


# Deciding


def test_a_passkey_decision_approves_and_the_grant_releases_the_retry(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    token = h.token()
    result = h.call(token, "broker.order", ORDER)
    eid = str(body(result)["escalation_id"])
    h.wait_for_ask(eid)
    listing = h.http.get("/ui/asks")
    assert eid in listing.text
    assert eid in h.http.get(f"/ui/asks/{eid}").text
    done = decide(h, key, eid)
    assert done.status_code == 200 and done.json()["state"] == "approved"
    assert done.json()["approver"] == "dana" and "grant" not in done.text.replace("grant_id", "")
    released = h.call(token, "broker.order", ORDER)
    assert released["isError"] is False and h.ran == [("broker.order", ORDER)]


def test_a_rejection_by_passkey_is_recorded(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    eid = ask(h)
    done = decide(h, key, eid, "reject", None)
    assert done.status_code == 200 and done.json()["state"] == "rejected"


def test_a_session_alone_cannot_decide(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    eid = ask(h)
    bare = post(h, f"/ui/asks/{eid}/decide", {"outcome": "approve", "rationale": "x"})
    assert bare.status_code == 400
    assert h.service.asks.get(eid, h.clock[0])["state"] == "pending"  # type: ignore[index]
    assert h.as_approver("dana", "GET", f"/v1/asks/{eid}").json()["state"] == "pending"


def test_a_challenge_is_spent_by_its_first_use(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    eid = ask(h)
    start = challenge(h, eid, "approve", "within the band")
    sent = {
        "outcome": "approve",
        "rationale": "within the band",
        "challenge_id": start.json()["challenge_id"],
        "credential": key.get(start.json()["options"]),
    }
    assert post(h, f"/ui/asks/{eid}/decide", sent).status_code == 200
    again = post(h, f"/ui/asks/{eid}/decide", sent)
    assert again.status_code == 401 and again.json() == {"error": "passkey_refused"}


@pytest.mark.parametrize(
    ("outcome", "rationale"), [("reject", "within the band"), ("approve", "another reason")]
)
def test_the_passkey_signs_the_outcome_and_the_rationale(
    h: Harness, outcome: str, rationale: str
) -> None:
    key = enrol(h, "dana")
    login(h, key)
    eid = ask(h)
    start = challenge(h, eid, "approve", "within the band")
    done = post(
        h,
        f"/ui/asks/{eid}/decide",
        {
            "outcome": outcome,
            "rationale": rationale,
            "challenge_id": start.json()["challenge_id"],
            "credential": key.get(start.json()["options"]),
        },
    )
    assert done.status_code == 401
    assert h.service.asks.get(eid, h.clock[0])["state"] == "pending"  # type: ignore[index]


def test_a_challenge_for_one_ask_does_not_decide_another(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    first = ask(h)
    other = h.call(h.token(sub="u-2"), "broker.order", ORDER)
    second = str(body(other)["escalation_id"])
    h.wait_for_ask(second)
    start = challenge(h, first, "approve", "within the band")
    done = post(
        h,
        f"/ui/asks/{second}/decide",
        {
            "outcome": "approve",
            "rationale": "within the band",
            "challenge_id": start.json()["challenge_id"],
            "credential": key.get(start.json()["options"]),
        },
    )
    assert done.status_code == 401


def test_a_wrong_origin_or_a_weak_assertion_is_refused(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    eid = ask(h)
    assert decide(h, key, eid, origin="https://evil.example").status_code == 401
    assert decide(h, key, eid, flags=UP).status_code == 401  # no user verification
    assert h.service.asks.get(eid, h.clock[0])["state"] == "pending"  # type: ignore[index]


def test_a_signature_counter_that_goes_back_is_refused(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)  # the counter is now 1
    eid = ask(h)
    assert decide(h, key, eid, "reject", None, count=5).status_code == 200
    second = h.call(h.token(sub="u-2"), "broker.order", ORDER)
    other = str(body(second)["escalation_id"])
    h.wait_for_ask(other)
    assert decide(h, key, other, count=3).status_code == 401


def test_the_challenge_expires_after_two_minutes(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    eid = ask(h)
    start = challenge(h, eid, "approve", "within the band")
    credential = key.get(start.json()["options"])
    h.advance(121)
    done = post(
        h,
        f"/ui/asks/{eid}/decide",
        {
            "outcome": "approve",
            "rationale": "within the band",
            "challenge_id": start.json()["challenge_id"],
            "credential": credential,
        },
    )
    assert done.status_code in (401,)


def test_the_page_keeps_the_governed_checks(h: Harness) -> None:
    key = enrol(h, "olga")  # ops lead: not on the ladder for a high ask
    login(h, key)
    eid = ask(h)
    refused = decide(h, key, eid)
    assert refused.status_code == 409 and refused.json() == {"error": "not_eligible"}
    assert any(e.entry.outcome == "refused:not_eligible" for e in h.service.ledger.entries())
    key2 = enrol(h, "dana")
    login(h, key2)
    missing = decide(h, key2, eid, "approve", None)
    assert missing.status_code == 409 and missing.json() == {"error": "rationale_required"}


def test_a_passkey_of_one_person_cannot_decide_in_another_session(h: Harness) -> None:
    cat, dana = enrol(h, "dana"), enrol(h, "hugo")
    login(h, cat)
    eid = ask(h)
    start = challenge(h, eid, "approve", "within the band")
    done = post(
        h,
        f"/ui/asks/{eid}/decide",
        {
            "outcome": "approve",
            "rationale": "within the band",
            "challenge_id": start.json()["challenge_id"],
            "credential": dana.get(start.json()["options"]),
        },
    )
    assert done.status_code == 401


def test_a_late_decision_is_refused_as_on_the_cli(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    eid = ask(h)
    h.advance(60)
    h.service.asks.sweep(h.clock[0])
    h.advance(16 * 60)
    h.service.asks.sweep(h.clock[0])
    login(h, key)
    fresh = decide(h, key, eid)
    assert fresh.status_code == 409 and fresh.json() == {"error": "expired"}


# Safety of the page


def test_pages_carry_the_security_headers(h: Harness) -> None:
    response = h.http.get("/approvals")
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_static_files_are_served_and_nothing_else(h: Harness) -> None:
    assert h.http.get("/ui/static/passkey.js").status_code == 200
    assert h.http.get("/ui/static/htmx.min.js").status_code == 200
    assert h.http.get("/ui/static/..%2Fapp.py").status_code == 404
    assert h.http.get("/ui/static/app.py").status_code == 404


def test_the_page_loads_nothing_from_another_host(h: Harness) -> None:
    text = h.http.get("/approvals").text + h.http.get("/enrol").text
    assert "//" not in text.replace("http://localhost", "")


def test_parameters_are_shown_as_escaped_text() -> None:
    ask = {
        "escalation_id": "esc-1",
        "attempt": 1,
        "state": "pending",
        "tool": "t",
        "tier": "high",
        "action": "a",
        "step": 1,
        "ladder": ["r"],
        "step_expires_at": "x",
        "expires_at": "y",
        "linked_to": None,
        "warnings": [],
        "parameter_hash": "sha256:00",
    }
    html = _env.get_template("ask.html").render(
        ask=ask, who="<b>x</b>", role="r", parameters='{"memo": "<script>alert(1)</script>"}'
    )
    assert "<script>" not in html and "&lt;script&gt;" in html and "&lt;b&gt;" in html


def test_a_decision_needs_a_known_ask(h: Harness) -> None:
    key = enrol(h, "dana")
    login(h, key)
    assert challenge(h, "esc-nothere", "approve", "x").status_code == 404
