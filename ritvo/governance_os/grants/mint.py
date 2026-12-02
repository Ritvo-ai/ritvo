"""Mint a grant for an approved ask (docs/SPEC.md section 4.5)."""

import secrets as random

from ritvo.adapter_contract.grant import Grant, sign_grant, stamp


def mint(
    *,
    fingerprint: str,
    digest: str,
    tool: str,
    parameter_hash: str,
    approver: str,
    ladder_step: int,
    audience: str,
    ttl_minutes: int,
    now: float,
    seed: str,
) -> tuple[Grant, str]:
    """The grant and its compact JWS. It expires `ttl_minutes` after approval."""
    issued = int(now)
    grant = Grant(
        grant_id="g-" + random.token_hex(8),
        request_fingerprint=fingerprint,
        principal_digest=digest,
        tool=tool,
        parameter_hash=parameter_hash,
        approver=approver,
        ladder_step=ladder_step,
        issued_at=stamp(issued),
        expires_at=stamp(issued + ttl_minutes * 60),
        audience=audience,
        single_use=True,
    )
    return grant, sign_grant(grant, seed)
