"""The shape of ritvo.yaml (docs/SPEC.md section 4.1). Whole-file rules are in load."""

import ipaddress
import re
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

ID_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"

Id = Annotated[StrictStr, Field(pattern=ID_PATTERN)]
Minutes = Annotated[StrictInt, Field(ge=1)]
Number = StrictInt | StrictFloat
Tier = Literal["low", "medium", "high"]
DottedPath = Annotated[StrictStr, Field(pattern=r"^[^.\s]+(\.[^.\s]+)*$")]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Enforcement(_Model):
    id: Id
    type: Annotated[
        StrictStr, Field(pattern=r"^(mcp_middleware|mock|adapter:[a-z0-9][a-z0-9._-]*)$")
    ]
    boundary: Literal["edge", "mcp", "data"]


class ClaimsMap(_Model):
    subject: DottedPath
    actor: DottedPath
    scopes: DottedPath
    actor_platform: DottedPath | None = None
    chain: DottedPath | None = None


class Issuer(_Model):
    name: Id
    # The `iss` claim of its tokens; the name if not given.
    issuer: StrictStr | None = None
    jwks_url: Annotated[StrictStr, Field(pattern=r"^(secret://\S+|https://\S+|file://\S+)$")]
    audience: StrictStr
    claims_map: ClaimsMap | None = None


class Identity(_Model):
    issuers: list[Issuer]
    claims_map: ClaimsMap | None = None
    unattended: Literal["require_owner", "allow"] = "require_owner"
    jwks_leeway_seconds: Annotated[StrictInt, Field(ge=0)] = 60


class Secrets(_Model):
    backend: Literal["keyring", "env_file", "memory"]


class Agent(_Model):
    id: Id
    owner: Id | None = None
    owner_team: Id | None = None
    mode: Literal["attended", "unattended", "both"] | None = None


class Match(_Model):
    method: StrictStr
    path: StrictStr


class Band(_Model):
    up_to: Number | None = None
    ladder: list[Id]


class Approvals(_Model):
    parameter: StrictStr
    currency: StrictStr | None = None
    bands: Annotated[list[Band], Field(min_length=1)]

    @field_validator("bands")
    @classmethod
    def _ascending(cls, bands: list[Band]) -> list[Band]:
        bounds = [band.up_to for band in bands]
        if None in bounds[:-1]:
            raise ValueError("only the last band has no up_to")
        known = [bound for bound in bounds if bound is not None]
        if known != sorted(known) or len(set(known)) != len(known):
            raise ValueError("up_to must rise from one band to the next")
        return bands


class Tool(_Model):
    id: Id
    match: Match | None = None
    tier: Tier | None = None
    approval_ttl_minutes: Minutes | None = None
    approvals: Approvals | None = None


class Binding(_Model):
    agent: Id
    tool: Id
    decision: Literal["allow", "ask", "deny"]
    limits: dict[StrictStr, Number] = Field(default_factory=dict)
    owner_team: Id | None = None


class PolicySection(_Model):
    id: Id
    signoff: list[Id]


class Roles(_Model):
    """Role names map to person IDs; `cool_off_minutes` sits in the same map."""

    model_config = ConfigDict(extra="allow", strict=True, frozen=True)

    cool_off_minutes: Minutes | None = None


class Ladders(_Model):
    low: list[Id] | None = None
    medium: list[Id] | None = None
    high: list[Id] | None = None
    timeout_minutes: Minutes | None = None


class LedgerConfig(_Model):
    path: StrictStr = "ritvo-ledger.db"


class BundleConfig(_Model):
    path: StrictStr = "ritvo-bundle.json"
    keys: StrictStr = "ritvo-keys.json"


class DecisionService(_Model):
    url: Annotated[
        StrictStr, Field(pattern=r"^(https://\S+|http://(localhost|127\.0\.0\.1)(:\d+)?(/\S*)?)$")
    ]
    key_id: Id
    key: Annotated[StrictStr, Field(pattern=r"^secret://\S+$")]


class PersonSubject(_Model):
    issuer: Id
    id: StrictStr


class Person(_Model):
    """A person and the token subjects that are them (docs/SPEC.md section 5.4)."""

    id: Id
    subjects: list[PersonSubject] = Field(default_factory=list)


class GrantsConfig(_Model):
    path: StrictStr = "ritvo-grants.db"
    keys: StrictStr = "ritvo-grant-keys.json"


_PRIVATE = [
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
]


def is_local_or_private(host: str) -> bool:
    """A loopback or private (RFC 1918 or RFC 4193) address, or `localhost`."""
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or any(address in net for net in _PRIVATE)


class Notify(_Model):
    url: Annotated[StrictStr, Field(pattern=r"^secret://\S+$")]
    key: Annotated[StrictStr, Field(pattern=r"^secret://\S+$")]


class ServiceConfig(_Model):
    host: StrictStr = "127.0.0.1"
    port: Annotated[StrictInt, Field(ge=1, le=65535)] = 8740
    asks: StrictStr = "ritvo-asks.db"
    ledger: StrictStr = "ritvo-service-ledger.db"
    approver_keys: StrictStr = "ritvo-approver-keys.json"
    passkeys: StrictStr = "ritvo-passkeys.db"
    inventories: StrictStr = "ritvo-inventories"
    rp_id: StrictStr = "localhost"
    origin: StrictStr | None = None
    notify: Notify | None = None

    @property
    def page_origin(self) -> str:
        """Where the approvals page is reached: `origin`, or localhost at the port."""
        return self.origin or f"http://localhost:{self.port}"

    @model_validator(mode="after")
    def _origin(self) -> "ServiceConfig":
        match = re.fullmatch(r"(https?)://([A-Za-z0-9.-]+)(?::[0-9]{1,5})?", self.page_origin)
        if match is None:
            raise ValueError("origin must be https://<host>[:<port>] or http://localhost[:<port>]")
        scheme, host = match.groups()
        if scheme == "http" and host != "localhost":
            raise ValueError("an http origin must be localhost; use https")
        if self.rp_id != host and not host.endswith("." + self.rp_id):
            raise ValueError("rp_id must be the host of origin or a parent domain of it")
        return self

    @field_validator("host")
    @classmethod
    def _local(cls, host: str) -> str:
        if not is_local_or_private(host):
            raise ValueError("must be a loopback or private address")
        return host


class Config(_Model):
    mode: Literal["observe", "enforce"] | None = None
    profile: Literal["local", "cloud"] | None = None
    enforcement: list[Enforcement] = Field(default_factory=list)
    identity: Identity | None = None
    secrets: Secrets | None = None
    agents: list[Agent] = Field(default_factory=list)
    tools: list[Tool] = Field(default_factory=list)
    bindings: list[Binding] = Field(default_factory=list)
    policy_sections: list[PolicySection] = Field(default_factory=list)
    roles: Roles | None = None
    ladders: Ladders | None = None
    ledger: LedgerConfig = Field(default_factory=LedgerConfig)
    bundle: BundleConfig = Field(default_factory=BundleConfig)
    decision_service: DecisionService | None = None
    fail_open_low: bool = False
    people: list[Person] = Field(default_factory=list)
    grants: GrantsConfig = Field(default_factory=GrantsConfig)
    service: ServiceConfig = Field(default_factory=ServiceConfig)

    def role_holders(self) -> dict[str, list[str]]:
        """Role name to person IDs. A single ID is a list of one."""
        if self.roles is None:
            return {}
        extra = self.roles.model_extra or {}
        return {
            name: [value] if isinstance(value, str) else list(value)
            for name, value in extra.items()
        }
