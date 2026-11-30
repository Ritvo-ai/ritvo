"""Compare two inventories (docs/SPEC.md section 7.8)."""

from typing import Any

from ritvo.inspector.inventory import Inventory

DIFF_VERSION = 1
_AGENT_FIELDS = ("owner", "owner_team", "platform", "framework", "credential")
_SERVER_FIELDS = ("transport", "url", "auth")
_TOOL_FIELDS = (
    "proposed_tier",
    "annotations",
    "description_hash",
    "input_schema_hash",
    "reached_by",
)


def _section(old: list[Any], new: list[Any], fields: tuple[str, ...]) -> dict[str, Any]:
    before = {item.id: item for item in old}
    after = {item.id: item for item in new}
    changed = []
    for item_id, item in after.items():
        if item_id not in before:
            continue
        differences = []
        for name in fields:
            one, two = getattr(before[item_id], name), getattr(item, name)
            one = one.model_dump() if hasattr(one, "model_dump") else one
            two = two.model_dump() if hasattr(two, "model_dump") else two
            if one != two:
                differences.append({"field": name, "old": one, "new": two})
        if differences:
            changed.append({"id": item_id, "fields": differences})
    return {
        "added": [item_id for item_id in after if item_id not in before],
        "removed": [item_id for item_id in before if item_id not in after],
        "changed": changed,
    }


def diff_inventories(
    old: Inventory, new: Inventory, old_ref: dict[str, str], new_ref: dict[str, str]
) -> dict[str, Any]:
    """`old_ref` and `new_ref` are each a name and a sha256."""
    before = {(f.rule, f.subject) for f in old.findings}
    after = {(f.rule, f.subject) for f in new.findings}
    return {
        "diff_version": DIFF_VERSION,
        "previous": old_ref,
        "current": new_ref,
        "agents": _section(list(old.agents), list(new.agents), _AGENT_FIELDS),
        "servers": _section(list(old.mcp_servers), list(new.mcp_servers), _SERVER_FIELDS),
        "tools": _section(list(old.tools), list(new.tools), _TOOL_FIELDS),
        "findings": {
            "new": [
                {"rule": f.rule, "subject": f.subject}
                for f in new.findings
                if (f.rule, f.subject) not in before
            ],
            "resolved": [
                {"rule": f.rule, "subject": f.subject}
                for f in old.findings
                if (f.rule, f.subject) not in after
            ],
        },
    }


def counts(diff: dict[str, Any]) -> dict[str, tuple[int, int, int]]:
    """Added, removed and changed for agents, servers and tools."""
    return {
        name: (len(diff[name]["added"]), len(diff[name]["removed"]), len(diff[name]["changed"]))
        for name in ("agents", "servers", "tools")
    }


def total(diff: dict[str, Any]) -> int:
    return (
        sum(sum(values) for values in counts(diff).values())
        + len(diff["findings"]["new"])
        + len(diff["findings"]["resolved"])
    )
