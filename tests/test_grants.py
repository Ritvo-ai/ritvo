"""Grants: minting, the checks of section 4.5 in order, and the grant store."""

from pathlib import Path
from typing import Any

import pytest

from ritvo.adapter_contract.bundle import (
    b64url,
    jwks_of,
    new_seed,
    private_key,
    trusted_keys,
    unb64url,
)
from ritvo.adapter_contract.grant import (
    GrantError,
    grant_key_id,
    peek,
    seconds_of,
    sign_grant,
    verify_grant,
)
from ritvo.enforcement.grants import GrantStore, Request, check, only_digest_differs
from ritvo.governance_os.grants.mint import mint

NOW = 1_800_000_000.0
FP = "sha256:" + "a" * 64
DIGEST = "sha256:" + "b" * 64
PHASH = "sha256:" + "c" * 64
REQUEST = Request(FP, DIGEST, "broker.order", PHASH)


def _mint(seed: str, **changes: object) -> str:
    fields: dict[str, object] = {
        "fingerprint": FP,
        "digest": DIGEST,
        "tool": "broker.order",
        "parameter_hash": PHASH,
        "approver": "carla",
        "ladder_step": 2,
        "audience": "demo-mcp",
        "ttl_minutes": 15,
        "now": NOW,
        "seed": seed,
    }
    fields.update(changes)
    _, token = mint(**fields)  # type: ignore[arg-type]
    return token


@pytest.fixture
def seed() -> str:
    return new_seed()


@pytest.fixture
def keys(seed: str) -> dict[str, object]:
    public = private_key(seed).public_key()
    return {grant_key_id(public): public}


@pytest.fixture
def store(tmp_path: Path) -> GrantStore:
    return GrantStore(tmp_path / "grants.db")


def test_a_minted_grant_has_the_payload_of_section_4_5(seed: str, keys: dict[str, Any]) -> None:
    grant = verify_grant(_mint(seed), keys)
    assert grant.grant_id.startswith("g-") and len(grant.grant_id) == 18
    assert (grant.approver, grant.ladder_step, grant.audience) == ("carla", 2, "demo-mcp")
    assert seconds_of(grant.expires_at) - seconds_of(grant.issued_at) == 15 * 60
    assert grant.single_use is True


def test_the_header_names_the_grant_key(seed: str) -> None:
    import base64
    import json

    header = _mint(seed).split(".")[0]
    data = json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)))
    assert data == {
        "alg": "EdDSA",
        "kid": grant_key_id(private_key(seed).public_key()),
        "typ": "ritvo-grant",
    }
    assert data["kid"].startswith("grt-")


def test_a_valid_grant_passes(seed: str, keys: dict[str, Any], store: GrantStore) -> None:
    grant = check(_mint(seed), REQUEST, "demo-mcp", keys, NOW + 60, store)
    assert grant.request_fingerprint == FP


@pytest.mark.parametrize("token", ["", "a.b", "not-a-jws", "a.b.c"])
def test_a_malformed_grant_is_refused(token: str, keys: dict[str, Any], store: GrantStore) -> None:
    with pytest.raises(GrantError) as caught:
        check(token, REQUEST, "demo-mcp", keys, NOW, store)
    assert caught.value.code == "grant_malformed"


def test_a_tampered_signature_is_refused(
    seed: str, keys: dict[str, Any], store: GrantStore
) -> None:
    head, body, signature = _mint(seed).split(".")
    flipped = b64url(bytes(b ^ 1 for b in unb64url(signature)))
    with pytest.raises(GrantError) as caught:
        check(f"{head}.{body}.{flipped}", REQUEST, "demo-mcp", keys, NOW, store)
    assert caught.value.code == "grant_bad_signature"


def test_a_grant_signed_by_an_untrusted_key_is_refused(
    keys: dict[str, Any], store: GrantStore
) -> None:
    with pytest.raises(GrantError) as caught:
        check(_mint(new_seed()), REQUEST, "demo-mcp", keys, NOW, store)
    assert caught.value.code == "grant_bad_signature"


def test_a_bundle_key_never_verifies_a_grant(seed: str, store: GrantStore) -> None:
    bundle_keys = trusted_keys(jwks_of(private_key(seed).public_key()))  # gos- key IDs
    with pytest.raises(GrantError) as caught:
        check(_mint(seed), REQUEST, "demo-mcp", bundle_keys, NOW, store)
    assert caught.value.code == "grant_bad_signature"


def test_a_grant_for_another_enforcement_point_is_refused(
    seed: str, keys: dict[str, Any], store: GrantStore
) -> None:
    with pytest.raises(GrantError) as caught:
        check(_mint(seed, audience="other-ep"), REQUEST, "demo-mcp", keys, NOW, store)
    assert caught.value.code == "grant_wrong_audience"


@pytest.mark.parametrize(
    "request_",
    [
        Request("sha256:" + "d" * 64, DIGEST, "broker.order", PHASH),
        Request(FP, "sha256:" + "d" * 64, "broker.order", PHASH),
        Request(FP, DIGEST, "broker.cancel", PHASH),
        Request(FP, DIGEST, "broker.order", "sha256:" + "d" * 64),
    ],
)
def test_a_grant_for_another_request_is_refused(
    seed: str, keys: dict[str, Any], store: GrantStore, request_: Request
) -> None:
    with pytest.raises(GrantError) as caught:
        check(_mint(seed), request_, "demo-mcp", keys, NOW, store)
    assert caught.value.code == "grant_mismatch"


def test_only_a_changed_token_is_told_apart(seed: str) -> None:
    grant = peek(_mint(seed))
    assert only_digest_differs(grant, Request(FP, "sha256:" + "d" * 64, "broker.order", PHASH))
    assert not only_digest_differs(grant, Request(FP, DIGEST, "broker.cancel", PHASH))


def test_an_expired_grant_is_refused_with_no_leeway(
    seed: str, keys: dict[str, Any], store: GrantStore
) -> None:
    token = _mint(seed)
    check(token, REQUEST, "demo-mcp", keys, NOW + 15 * 60 - 1, store)
    with pytest.raises(GrantError) as caught:
        check(token, REQUEST, "demo-mcp", keys, NOW + 15 * 60, store)
    assert caught.value.code == "grant_expired"


def test_a_grant_is_used_once(seed: str, keys: dict[str, Any], store: GrantStore) -> None:
    token = _mint(seed)
    grant = check(token, REQUEST, "demo-mcp", keys, NOW, store)
    store.mark_used(grant.grant_id, NOW)
    with pytest.raises(GrantError) as caught:
        check(token, REQUEST, "demo-mcp", keys, NOW, store)
    assert caught.value.code == "grant_used"
    with pytest.raises(GrantError):
        store.mark_used(grant.grant_id, NOW)


def test_the_used_record_survives_a_restart(
    seed: str, keys: dict[str, Any], tmp_path: Path
) -> None:
    token = _mint(seed)
    first = GrantStore(tmp_path / "g.db")
    first.mark_used(peek(token).grant_id, NOW)
    first.close()
    with pytest.raises(GrantError) as caught:
        check(token, REQUEST, "demo-mcp", keys, NOW, GrantStore(tmp_path / "g.db"))
    assert caught.value.code == "grant_used"


def test_the_checks_run_in_the_order_of_section_4_5(
    seed: str, keys: dict[str, Any], store: GrantStore
) -> None:
    token = _mint(seed, audience="other-ep")
    late = NOW + 3600
    with pytest.raises(GrantError) as caught:
        check(token, Request(FP, DIGEST, "x", PHASH), "demo-mcp", keys, late, store)
    assert caught.value.code == "grant_wrong_audience"


def test_held_grants_waiting_asks_and_the_cursor(seed: str, store: GrantStore) -> None:
    token = _mint(seed)
    store.hold(token)
    store.hold(token)
    store.hold("not-a-grant")
    assert store.held_for(FP) == [token]
    store.mark_used(peek(token).grant_id, NOW)
    assert store.held_for(FP) == []
    store.wait_on("esc-1", FP, NOW + 60, 60)
    assert store.waiting(NOW) and store.waiting(NOW, FP)
    assert not store.waiting(NOW + 61) and not store.waiting(NOW, "sha256:" + "0" * 64)
    assert store.ttl_of("esc-1") == 60 and store.ttl_of("esc-2") is None
    store.close_wait("esc-1")
    assert not store.waiting(NOW)
    assert store.cursor() == 0
    store.set_cursor(7)
    assert store.cursor() == 7


def test_a_rejected_escalation_id_is_refused_until_its_time(store: GrantStore) -> None:
    assert not store.rejected("esc-1", NOW)
    store.reject("esc-1", NOW + 60)
    assert store.rejected("esc-1", NOW) and store.rejected("esc-1", NOW + 59)
    assert not store.rejected("esc-1", NOW + 60) and not store.rejected("esc-1", NOW)


def test_sign_grant_round_trips(seed: str, keys: dict[str, Any]) -> None:
    token = _mint(seed)
    assert sign_grant(peek(token), seed) == token
