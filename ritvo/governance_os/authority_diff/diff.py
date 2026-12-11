"""The authority diff, worked out from the structure of the policy (docs/SPEC.md section 5.5).

`old` is the applied bundle or an earlier config; `new` is a config. Both have `tools` and
`bindings` with the same fields.
"""

from dataclasses import dataclass
from typing import Any

_RANK = {"low": 0, "medium": 1, "high": 2}

# Flags of section 5.5 that ritvo.yaml holds nothing to work out from.
NOT_CHECKED = ("new_upstream", "widened_scopes")


@dataclass(frozen=True)
class Widening:
    flag: str  # new_reach, raised_limit, tier_downgrade or removed_ask
    agent: str | None
    tool: str
    detail: str


@dataclass(frozen=True)
class AuthorityDiff:
    widenings: list[Widening]
    tier: str | None  # the sign-off tier: that of the most sensitive tool touched
    owner_teams: list[str]
    unowned: list[str]  # tools touched by a binding with no owner_team


def _tiers(policy: Any) -> dict[str, str]:
    return {tool.id: tool.tier or "high" for tool in policy.tools}


def _reach(policy: Any, tiers: dict[str, str]) -> dict[tuple[str, str], tuple[str, dict[str, Any]]]:
    """For each agent and tool that can act: `allow` or `ask`, and the tightest limits."""
    found: dict[tuple[str, str], list[Any]] = {}
    for binding in policy.bindings:
        found.setdefault((binding.agent, binding.tool), []).append(binding)
    reach = {}
    for pair, bindings in found.items():
        decisions = {binding.decision for binding in bindings}
        if "deny" in decisions:
            continue
        asks = "ask" in decisions or tiers.get(pair[1], "high") == "high"
        limits: dict[str, Any] = {}
        for binding in bindings:
            for name, value in binding.limits.items():
                limits[name] = min(value, limits.get(name, value))
        reach[pair] = ("ask" if asks else "allow", limits)
    return reach


def authority_diff(old: Any, new: Any) -> AuthorityDiff:
    old_tiers, new_tiers = _tiers(old), _tiers(new)
    before, after = _reach(old, old_tiers), _reach(new, new_tiers)
    found: list[Widening] = []
    for tool, tier in new_tiers.items():
        was = old_tiers.get(tool)
        if was is not None and _RANK[tier] < _RANK[was]:
            found.append(Widening("tier_downgrade", None, tool, f"{was} to {tier}"))
    for (agent, tool), (decision, limits) in after.items():
        if (agent, tool) not in before:
            found.append(Widening("new_reach", agent, tool, decision))
            continue
        old_decision, old_limits = before[(agent, tool)]
        if old_decision == "ask" and decision == "allow":
            found.append(Widening("removed_ask", agent, tool, "ask to allow"))
        for name, value in old_limits.items():
            now = limits.get(name)
            if now is None or now > value:
                to = "no limit" if now is None else str(now)
                found.append(Widening("raised_limit", agent, tool, f"{name} {value} to {to}"))
    tiers = [
        tier
        for item in found
        for tier in (old_tiers.get(item.tool), new_tiers.get(item.tool))
        if tier is not None
    ]
    teams: set[str] = set()
    unowned: set[str] = set()
    for item in found:
        for binding in new.bindings:
            if binding.tool != item.tool or item.agent not in (None, binding.agent):
                continue
            team = getattr(binding, "owner_team", None)
            if team is None:
                unowned.add(item.tool)
            else:
                teams.add(team)
    return AuthorityDiff(
        found,
        max(tiers, key=_RANK.__getitem__) if tiers else None,
        sorted(teams),
        sorted(unowned),
    )
