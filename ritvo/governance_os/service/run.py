"""Build and run the decision service from ritvo.yaml (docs/SPEC.md section 6.2)."""

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from ritvo.adapter_contract.bundle import BundleError, jwks_of, private_key, trusted_keys
from ritvo.adapter_contract.grant import GRANT_KEY_PATH, grant_public_jwk
from ritvo.config.load import load_config
from ritvo.config.schema import Config
from ritvo.governance_os.escalation.asks import Asks
from ritvo.governance_os.service.app import create_app
from ritvo.governance_os.service.approver_auth import read_approver_keys
from ritvo.governance_os.service.notify import Notifier
from ritvo.governance_os.service.passkeys import Passkeys
from ritvo.ledger.redact import REDACTOR, RedactingFilter
from ritvo.ledger.store import Ledger
from ritvo.secrets.access import Secrets
from ritvo.secrets.base import SecretError

log = logging.getLogger("ritvo.service")
SWEEP_SECONDS = 15


class ServiceBuildError(Exception):
    """The service cannot be built from its config. Nothing is started."""


@dataclass
class Service:
    config: Config
    app: FastAPI
    asks: Asks
    ledger: Ledger
    passkeys: Passkeys
    notifier: Notifier | None = None
    _stop: threading.Event | None = None
    _sweeper: threading.Thread | None = None

    def start_sweeping(self, clock: Callable[[], float] = time.time) -> None:
        """Apply timeouts and expiries every 15 seconds until close()."""
        stop = threading.Event()

        def run() -> None:
            while not stop.wait(SWEEP_SECONDS):
                try:
                    self.asks.sweep(clock())
                    if self.notifier is not None:
                        self.notifier.deliver()
                except Exception:
                    log.warning("the sweep of asks failed")

        self._stop = stop
        self._sweeper = threading.Thread(target=run, name="ritvo-sweep", daemon=True)
        self._sweeper.start()

    def close(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._sweeper is not None:
            self._sweeper.join(timeout=5)
        if self.notifier is not None:
            self.notifier.close()
        self.passkeys.close()
        self.asks.close()
        self.ledger.close()


def _jwks(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"keys": []}
    return data if isinstance(data, dict) and isinstance(data.get("keys"), list) else {"keys": []}


def _notify_settings(config: Config, secrets: Secrets) -> tuple[str | None, str | None]:
    """The webhook URL and key, or none when `service.notify` is not set or does not resolve."""
    notify = config.service.notify
    if notify is None:
        return None, None
    try:
        return secrets.resolve(notify.url), secrets.resolve(notify.key)
    except SecretError:
        log.warning("notifications are off: a reference in service.notify does not resolve")
        return None, None


def build_service(
    config_path: Path, secrets: Secrets, clock: Callable[[], float] = time.time
) -> Service:
    """Everything the service needs, from a complete ritvo.yaml and the secrets store."""
    config = load_config(config_path)
    base = config_path.parent
    try:
        grant_seed = secrets.get(GRANT_KEY_PATH)
        grant_public = private_key(grant_seed).public_key()
    except (SecretError, BundleError):
        raise ServiceBuildError(
            "there is no grant signing key in the secrets store; run ritvo apply"
        ) from None
    keys: dict[str, bytes] = {}
    for entry in config.enforcement:
        try:
            keys[entry.id] = secrets.get(f"ritvo/ep-keys/{entry.id}").encode("utf-8")
        except SecretError:
            log.warning("no key for enforcement point %s; it cannot reach the service", entry.id)
    bundle_keys = trusted_keys(_jwks(base / config.bundle.keys))
    jwks = jwks_of(*bundle_keys.values())
    jwks["keys"].append(grant_public_jwk(grant_public))
    ledger = Ledger(base / config.service.ledger)
    notifier_url, notifier_key = _notify_settings(config, secrets)
    asks = Asks(
        base / config.service.asks,
        config,
        ledger,
        lambda: secrets.get(GRANT_KEY_PATH),
        notify=notifier_url is not None,
    )
    asks.rules_since(clock())
    origin = config.service.page_origin
    passkeys = Passkeys(base / config.service.passkeys, config.service.rp_id, origin)
    app = create_app(
        ledger,
        keys,
        base / config.bundle.path,
        jwks,
        clock,
        asks=asks,
        approver_keys=read_approver_keys(base / config.service.approver_keys),
        passkeys=passkeys,
        origin=origin,
        inventories={
            entry.id: base / config.service.inventories / f"{entry.id}.json"
            for entry in config.enforcement
        },
    )
    logging.getLogger("ritvo").addFilter(RedactingFilter(REDACTOR))
    notifier = (
        Notifier(asks, notifier_url, notifier_key, clock)
        if notifier_url is not None and notifier_key is not None
        else None
    )
    return Service(config, app, asks, ledger, passkeys, notifier)


def serve(config_path: Path, secrets: Secrets) -> None:
    """Run the service on `service.host` and `service.port` until stopped."""
    import uvicorn

    service = build_service(config_path, secrets)
    service.start_sweeping()
    try:
        uvicorn.run(
            service.app,
            host=service.config.service.host,
            port=service.config.service.port,
            log_level="warning",
        )
    finally:
        service.close()
