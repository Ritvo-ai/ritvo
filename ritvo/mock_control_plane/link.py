"""The mock's link to the decision service over HTTP (docs/SPEC.md section 6.4).

It is the only part of the mock that makes a network call. It signs as the mock's source with
the HMAC key of that source and does three things: send a message, fetch decisions, refresh the
bundle.
"""

import json
import logging
import time
from collections.abc import Callable

import httpx

from ritvo.adapter_contract.bundle import read_signed_bundle
from ritvo.adapter_contract.messages import DecisionResolved, Message, decode, encode
from ritvo.adapter_contract.signing import sign
from ritvo.enforcement.bundles.fetch import BUNDLE_PATH
from ritvo.enforcement.bundles.store import BundleStore

log = logging.getLogger("ritvo.mock")


class HttpLink:
    def __init__(
        self,
        client: httpx.Client,
        key_id: str,
        key: bytes,
        store: BundleStore,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self._key_id = key_id
        self._key = key
        self._store = store
        self._clock = clock
        self._etag: str | None = None

    def send(self, message: Message) -> bool:
        """True only when the service answers 200."""
        body = encode(message)
        headers = sign("POST", "/v1/events", body, self._key_id, self._key, self._clock())
        try:
            return self._client.post("/v1/events", content=body, headers=headers).status_code == 200
        except httpx.HTTPError:
            log.warning("the decision service did not take %s", message.type)
            return False

    def fetch(self, after: int) -> tuple[list[DecisionResolved], int] | None:
        """The decisions after `after` and the new cursor, or None when the service is down."""
        path = f"/v1/decisions?after={after}"
        headers = sign("GET", path, b"", self._key_id, self._key, self._clock())
        try:
            response = self._client.get(path, headers=headers)
            response.raise_for_status()
            data = response.json()
            items = data["decisions"]
            cursor = int(data["next"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            log.warning("decisions could not be fetched from the decision service")
            return None
        found: list[DecisionResolved] = []
        for item in items:
            try:
                message = decode(json.dumps(item["message"]).encode("utf-8"))
            except Exception:
                log.warning("a decision could not be read")
                continue
            if isinstance(message, DecisionResolved):
                found.append(message)
        return found, cursor

    def refresh_bundle(self) -> bool:
        """Install the latest bundle if it is new. True when the bundle held was replaced."""
        headers = sign("GET", BUNDLE_PATH, b"", self._key_id, self._key, self._clock())
        if self._etag is not None:
            headers["If-None-Match"] = self._etag
        try:
            response = self._client.get(BUNDLE_PATH, headers=headers)
            if response.status_code != 200:
                return False
            self._store.install(read_signed_bundle(response.content))
        except Exception as exc:
            log.warning("the bundle was not refreshed: %s", type(exc).__name__)
            return False
        self._etag = response.headers.get("etag")
        return True
