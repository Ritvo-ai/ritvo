import hashlib

import httpx
import pytest
from conftest import NOW, Stack

from ritvo.adapter_contract.bundle import BundleError, encode_signed_bundle
from ritvo.adapter_contract.signing import HEADER_SIGNATURE, sign_response
from ritvo.enforcement.bundles.fetch import ServiceUnreachable, fetch_latest
from ritvo.governance_os.routing.publish import publish_bundle

KEY = b"k" * 32
ETAG = '"abc"'


def _etag_of(content: bytes) -> str:
    return '"' + hashlib.sha256(content).hexdigest() + '"'


def _client(stack: Stack, status: int, key: bytes | None = KEY, etag: str = ETAG) -> httpx.Client:
    def answer(request: httpx.Request) -> httpx.Response:
        content = encode_signed_bundle(stack.signed) if status == 200 else b""
        sent = _etag_of(content) if status == 200 else etag
        headers = {"etag": sent}
        if key is not None:
            headers.update(sign_response(request.headers[HEADER_SIGNATURE], status, sent, key))
        return httpx.Response(status, content=content, headers=headers)

    return httpx.Client(transport=httpx.MockTransport(answer), base_url="http://service")


def test_a_signed_304_confirms_the_bundle_held(stack: Stack) -> None:
    answer = fetch_latest(_client(stack, 304), "ep-1", KEY, int(NOW), ETAG)
    assert answer.bundle is None and answer.confirmed


def test_a_signed_200_carries_the_bundle_and_confirms_it(stack: Stack) -> None:
    answer = fetch_latest(_client(stack, 200), "ep-1", KEY, int(NOW))
    expected = _etag_of(encode_signed_bundle(stack.signed))
    assert answer.bundle == stack.signed and answer.etag == expected and answer.confirmed


@pytest.mark.parametrize("status", [200, 304])
def test_an_answer_that_is_unsigned_or_signed_with_another_key_confirms_nothing(
    stack: Stack, status: int
) -> None:
    for key in (None, b"x" * 32):
        answer = fetch_latest(_client(stack, status, key), "ep-1", KEY, int(NOW), ETAG)
        assert not answer.confirmed


def test_an_answer_recorded_for_another_request_confirms_nothing(stack: Stack) -> None:
    recorded = sign_response("0" * 64, 304, ETAG, KEY)

    def replay(request: httpx.Request) -> httpx.Response:
        return httpx.Response(304, headers={"etag": ETAG, **recorded})

    client = httpx.Client(transport=httpx.MockTransport(replay), base_url="http://service")
    assert not fetch_latest(client, "ep-1", KEY, int(NOW), ETAG).confirmed


def test_an_unreachable_service_and_a_bad_status_raise(stack: Stack) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    gone = httpx.Client(transport=httpx.MockTransport(down), base_url="http://service")
    with pytest.raises(ServiceUnreachable):
        fetch_latest(gone, "ep-1", KEY, int(NOW))
    with pytest.raises(BundleError):
        fetch_latest(_client(stack, 404), "ep-1", KEY, int(NOW))


def test_a_signed_200_whose_body_was_swapped_for_another_bundle_confirms_nothing(
    stack: Stack,
) -> None:
    real = encode_signed_bundle(stack.signed)
    swapped = encode_signed_bundle(publish_bundle(stack.config, stack.secrets, 9))

    def answer(request: httpx.Request) -> httpx.Response:
        proof = sign_response(request.headers[HEADER_SIGNATURE], 200, _etag_of(swapped), KEY)
        return httpx.Response(200, content=real, headers={"etag": _etag_of(swapped), **proof})

    client = httpx.Client(transport=httpx.MockTransport(answer), base_url="http://service")
    assert not fetch_latest(client, "ep-1", KEY, int(NOW)).confirmed


def test_a_signed_304_for_a_bundle_other_than_the_one_asked_about_confirms_nothing(
    stack: Stack,
) -> None:
    assert not fetch_latest(_client(stack, 304), "ep-1", KEY, int(NOW), '"held"').confirmed
