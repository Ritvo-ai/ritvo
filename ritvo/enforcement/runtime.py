"""Build an enforcement point from ritvo.yaml (docs/SPEC.md sections 5.12 and 6.5)."""

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ritvo.adapter_contract.bundle import trusted_keys
from ritvo.adapter_contract.grant import seconds_of
from ritvo.adapter_contract.messages import DecisionResolved, Message, decode, encode
from ritvo.adapter_contract.signing import sign
from ritvo.config.load import load_config
from ritvo.config.schema import ClaimsMap, Config
from ritvo.enforcement.bundles.fetch import fetch_latest
from ritvo.enforcement.bundles.store import BundleStore
from ritvo.enforcement.evaluate import Evaluator
from ritvo.enforcement.grants import GrantStore, GrantStoreError
from ritvo.enforcement.identity.jwks import JwksSource
from ritvo.enforcement.identity.tokens import Issuer, TokenValidator
from ritvo.enforcement.refusal import DEFAULT_TTL_MINUTES
from ritvo.ledger.redact import REDACTOR, RedactingFilter
from ritvo.ledger.store import Ledger
from ritvo.secrets.access import Secrets
from ritvo.secrets.base import SecretError
from ritvo.secrets.providers import from_backend

log = logging.getLogger("ritvo.enforcement")
REFRESH_INTERVAL_SECONDS = 30
POLL_INTERVAL_SECONDS = 10
FETCH_ON_ASK_SECONDS = 2
ENV_FILE_VARIABLE = "RITVO_ENV_FILE"


class RuntimeBuildError(Exception):
    """An enforcement point cannot be built from its config."""


def open_secrets(config: Config) -> Secrets:
    assert config.secrets is not None  # noqa: S101 - a complete config has one
    env_file = os.environ.get(ENV_FILE_VARIABLE)
    provider = from_backend(config.secrets.backend, Path(env_file) if env_file else None)
    return Secrets(provider)


def read_keys(path: Path) -> dict[str, Ed25519PublicKey]:
    """The trusted bundle-signing keys. A missing or unreadable file trusts nothing."""
    try:
        return dict(trusted_keys(json.loads(path.read_text(encoding="utf-8"))))
    except (OSError, ValueError):
        return {}


@dataclass
class Runtime:
    config: Config
    secrets: Secrets
    validator: TokenValidator
    store: BundleStore
    evaluator: Evaluator
    ledger: Ledger
    service: httpx.Client | None
    service_key_id: str | None
    service_key: bytes | None
    grant_keys: dict[str, Ed25519PublicKey]
    grants: GrantStore
    clock: Callable[[], float] = time.time
    _last_refresh: float = 0.0
    _etag: str | None = None
    _last_fetch: float = -1e9
    _poller: threading.Thread | None = None
    _stop: threading.Event | None = None

    @property
    def audience(self) -> str:
        """This enforcement point's ID, the audience of the grants it accepts."""
        return self.config.enforcement[0].id

    def fetch_decisions(self) -> int:
        """Fetch resolved decisions for the asks this point raised. Returns how many were read."""
        if self.service is None or self.service_key is None or self.service_key_id is None:
            return 0
        self._last_fetch = time.monotonic()
        after = self.grants.cursor()
        path = f"/v1/decisions?after={after}"
        headers = sign("GET", path, b"", self.service_key_id, self.service_key, self.clock())
        try:
            response = self.service.get(path, headers=headers)
            response.raise_for_status()
            data = response.json()
            items = data["decisions"]
            next_after = int(data["next"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            log.warning("decisions could not be fetched from the decision service")
            return 0
        count = 0
        for item in items:
            try:
                message = decode(json.dumps(item["message"]).encode("utf-8"))
            except Exception:
                log.warning("a decision could not be read")
                continue
            if not isinstance(message, DecisionResolved):
                continue
            if message.outcome == "approve" and message.grant is not None:
                self.grants.hold(message.grant)
            if message.outcome == "reject":
                ttl = self.grants.ttl_of(message.escalation_id) or DEFAULT_TTL_MINUTES * 60
                self.grants.reject(message.escalation_id, seconds_of(message.timestamp) + ttl)
            self.grants.close_wait(message.escalation_id)
            count += 1
        self.grants.set_cursor(next_after)
        return count

    def fetch_for(self, fingerprint: str) -> None:
        """Fetch once before answering an ask this point waits on, at most every 2 seconds."""
        if time.monotonic() - self._last_fetch < FETCH_ON_ASK_SECONDS:
            return
        try:
            if self.grants.waiting(self.clock(), fingerprint):
                self.fetch_decisions()
        except GrantStoreError:
            log.warning("the grant store cannot be read")

    def start_polling(self) -> None:
        """Fetch decisions every 10 seconds while an ask is open, until close()."""
        if self.service is None or self._poller is not None:
            return
        stop = threading.Event()

        def run() -> None:
            while not stop.wait(POLL_INTERVAL_SECONDS):
                try:
                    if self.grants.waiting(self.clock()):
                        self.fetch_decisions()
                except Exception:
                    log.warning("fetching decisions failed")

        self._stop = stop
        self._poller = threading.Thread(target=run, name="ritvo-decisions", daemon=True)
        self._poller.start()

    def send(self, message: Message) -> None:
        """Send an event to the decision service. A failure is logged and never raised."""
        if self.service is None or self.service_key is None or self.service_key_id is None:
            return
        body = encode(message)
        headers = sign(
            "POST", "/v1/events", body, self.service_key_id, self.service_key, self.clock()
        )
        try:
            self.service.post("/v1/events", content=body, headers=headers).raise_for_status()
        except httpx.HTTPError:
            log.warning("the decision service did not take %s", message.type)

    def refresh(self, force: bool = False) -> bool:
        """Fetch the bundle if stale or missing, at most every 30 seconds. True if replaced."""
        if self.service is None or self.service_key is None or self.service_key_id is None:
            return False
        now = time.monotonic()
        if not force and (
            not self.store.is_stale() or now - self._last_refresh < REFRESH_INTERVAL_SECONDS
        ):
            return False
        self._last_refresh = now
        try:
            asked_at = int(self.clock())
            answer = fetch_latest(
                self.service, self.service_key_id, self.service_key, asked_at, self._etag
            )
            replaced = answer.bundle is not None
            if answer.bundle is not None:
                self.store.install(answer.bundle)
                self._etag = answer.etag
            if answer.confirmed:
                self.store.confirm(asked_at)
            return replaced
        except Exception as exc:
            log.warning("the bundle was not refreshed: %s", type(exc).__name__)
            return False

    def close(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._poller is not None:
            self._poller.join(timeout=5)
        self.ledger.close()
        self.grants.close()
        if self.service is not None:
            self.service.close()


def build_runtime(
    config_path: Path,
    secrets: Secrets | None = None,
    clock: Callable[[], float] = time.time,
) -> Runtime:
    """Everything an enforcement point needs, from a complete ritvo.yaml."""
    config = load_config(config_path)
    assert config.identity is not None and config.mode is not None  # noqa: S101
    secrets = secrets or open_secrets(config)
    base = config_path.parent
    issuers = []
    try:
        for issuer in config.identity.issuers:
            url = (
                secrets.resolve(issuer.jwks_url)
                if issuer.jwks_url.startswith("secret://")
                else issuer.jwks_url
            )
            cmap = issuer.claims_map or config.identity.claims_map
            assert isinstance(cmap, ClaimsMap)  # noqa: S101 - the loader checked it
            issuers.append(
                Issuer(
                    issuer.name,
                    issuer.issuer or issuer.name,
                    issuer.audience,
                    cmap,
                    JwksSource(url),
                )
            )
    except SecretError as exc:
        raise RuntimeBuildError(
            f"a key set address could not be read from the secrets store: {type(exc).__name__}"
        ) from None
    validator = TokenValidator(issuers, config.identity.jwks_leeway_seconds, clock)
    store = BundleStore(read_keys(base / config.bundle.keys), base / config.bundle.path, clock)
    ledger = Ledger(base / config.ledger.path)
    grants = GrantStore(base / config.grants.path)
    owners = {agent.id: agent.owner for agent in config.agents}
    boundary = config.enforcement[0].boundary
    evaluator = Evaluator(
        mode=config.mode,
        boundary=boundary,
        validator=validator,
        store=store,
        owner_of=lambda agent: owners.get(agent),
        require_owner=config.identity.unattended == "require_owner",
        clock=clock,
    )
    service = key_id = key = None
    if config.decision_service is not None:
        try:
            key = secrets.resolve(config.decision_service.key).encode("utf-8")
        except SecretError as exc:
            raise RuntimeBuildError(
                f"the decision service key could not be read: {type(exc).__name__}"
            ) from None
        key_id = config.decision_service.key_id
        service = httpx.Client(base_url=config.decision_service.url, timeout=5)
    logging.getLogger("ritvo").addFilter(RedactingFilter(REDACTOR))
    return Runtime(
        config,
        secrets,
        validator,
        store,
        evaluator,
        ledger,
        service,
        key_id,
        key,
        read_keys(base / config.grants.keys),
        grants,
        clock,
    )
