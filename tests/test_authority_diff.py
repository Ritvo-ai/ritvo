"""The authority diff (docs/SPEC.md section 5.5)."""

from typing import Any

import pytest

from ritvo.config.schema import Config
from ritvo.governance_os.authority_diff.diff import authority_diff


def config(tiers: dict[str, str], *bindings: dict[str, Any]) -> Config:
    return Config.model_validate(
        {
            "tools": [{"id": tool, "tier": tier} for tool, tier in tiers.items()],
            "bindings": list(bindings),
        }
    )


def bind(decision: str, tool: str = "pay", agent: str = "acme.a", **more: Any) -> dict[str, Any]:
    return {"agent": agent, "tool": tool, "decision": decision, **more}


def flags(old: Config, new: Config) -> list[str]:
    return [item.flag for item in authority_diff(old, new).widenings]


MEDIUM = {"pay": "medium"}


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ([], [bind("allow")], ["new_reach"]),
        ([bind("deny")], [bind("ask")], ["new_reach"]),
        ([bind("ask")], [bind("allow")], ["removed_ask"]),
        (
            [bind("allow", limits={"max_v": 5})],
            [bind("allow", limits={"max_v": 6})],
            ["raised_limit"],
        ),
        ([bind("allow", limits={"max_v": 5})], [bind("allow")], ["raised_limit"]),
        ([bind("allow", limits={"max_v": 5})], [bind("allow", limits={"max_v": 4})], []),
        ([bind("allow")], [bind("ask")], []),
        ([bind("allow")], [bind("allow"), bind("deny")], []),
        ([bind("ask")], [], []),
    ],
)
def test_each_change_is_flagged_only_when_it_widens(
    before: list[dict[str, Any]], after: list[dict[str, Any]], expected: list[str]
) -> None:
    assert flags(config(MEDIUM, *before), config(MEDIUM, *after)) == expected


def test_a_tier_downgrade_removes_the_ask_and_keeps_the_higher_sign_off_tier() -> None:
    old = config({"pay": "high"}, bind("allow", owner_team="risk"))
    new = config({"pay": "low"}, bind("allow", owner_team="risk"))
    found = authority_diff(old, new)
    assert [item.flag for item in found.widenings] == ["tier_downgrade", "removed_ask"]
    assert (found.tier, found.owner_teams, found.unowned) == ("high", ["risk"], [])


def test_the_sign_off_tier_is_that_of_the_most_sensitive_tool_touched() -> None:
    tools = {"read": "low", "pay": "high", "other": "high"}
    new = config(
        tools, bind("allow", "read", owner_team="ops"), bind("ask", "pay"), bind("ask", "other")
    )
    found = authority_diff(config(tools, bind("ask", "other")), new)
    assert (found.tier, found.owner_teams, found.unowned) == ("high", ["ops"], ["pay"])


def test_no_change_has_no_tier() -> None:
    same = config(MEDIUM, bind("ask"))
    assert authority_diff(same, same).tier is None
