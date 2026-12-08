"""Deliver the webhook notifications of pending asks (docs/SPEC.md section 6.8)."""

import logging
import time
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx

from ritvo.adapter_contract.signing import sign
from ritvo.config.schema import is_local_or_private
from ritvo.governance_os.escalation.asks import Asks

log = logging.getLogger("ritvo.service")
KEY_ID = "governance-os"
TIMEOUT_SECONDS = 10


class Notifier:
    def __init__(
        self,
        asks: Asks,
        url: str,
        key: str,
        clock: Callable[[], float] = time.time,
        client: httpx.Client | None = None,
    ) -> None:
        self._asks = asks
        self._url = url
        self._key = key.encode("utf-8")
        self._clock = clock
        self._http = client or httpx.Client(timeout=TIMEOUT_SECONDS)

    def _allowed(self) -> bool:
        parts = urlsplit(self._url)
        if parts.scheme == "https":
            return True
        return parts.scheme == "http" and is_local_or_private(parts.hostname or "")

    def deliver(self) -> int:
        """Send what is due. Returns the number delivered. Never raises."""
        sent = 0
        now = self._clock()
        for item in self._asks.due_notifications(now):
            body = str(item["body"]).encode("utf-8")
            ok = False
            if self._allowed():
                parts = urlsplit(self._url)
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                headers = sign("POST", path, body, KEY_ID, self._key, now)
                try:
                    response = self._http.post(
                        self._url,
                        content=body,
                        headers={**headers, "Content-Type": "application/json"},
                    )
                    ok = 200 <= response.status_code < 300
                except httpx.HTTPError:
                    ok = False
            else:
                log.warning("the notification URL must be https, or http on a private address")
            self._asks.notification_result(int(item["id"]), ok, self._clock())
            sent += ok
        return sent

    def close(self) -> None:
        self._http.close()
