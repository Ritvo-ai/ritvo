"""Fetch the latest bundle from the decision service (docs/SPEC.md section 6.2)."""

import hashlib
from typing import NamedTuple

import httpx

from ritvo.adapter_contract.bundle import BundleError, SignedBundle, read_signed_bundle
from ritvo.adapter_contract.signing import response_is_signed, sign

BUNDLE_PATH = "/v1/bundles/latest"


class ServiceUnreachable(Exception):
    """The decision service did not answer."""


class Answer(NamedTuple):
    """What the service said. `bundle` is None when the one held is current (304). `confirmed` is
    true only when the answer carries the service's signature over this request."""

    bundle: SignedBundle | None
    etag: str
    confirmed: bool


def fetch_latest(
    client: httpx.Client, key_id: str, key: bytes, now: float, etag: str | None = None
) -> Answer:
    """Ask for the latest bundle. `now` is whole Unix seconds, as for any signed request."""
    headers = sign("GET", BUNDLE_PATH, b"", key_id, key, now)
    if etag is not None:
        headers["If-None-Match"] = etag
    try:
        response = client.get(BUNDLE_PATH, headers=headers)
    except httpx.HTTPError:
        raise ServiceUnreachable("the decision service did not answer") from None
    if response.status_code not in (200, 304):
        raise BundleError(f"the decision service answered {response.status_code}")
    if response.status_code == 304:
        answered = response.headers.get("etag", "")
        signed = response_is_signed(headers, 304, answered, response.headers, key)
        return Answer(None, answered, signed and answered == etag)
    # The ETag of a 200 is worked out from the body, never read from the header, so a signed
    # answer cannot be given another bundle's body.
    answered = '"' + hashlib.sha256(response.content).hexdigest() + '"'
    confirmed = response_is_signed(headers, 200, answered, response.headers, key)
    return Answer(read_signed_bundle(response.content), answered, confirmed)
