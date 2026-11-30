"""The draft change request that `ritvo import` writes (docs/SPEC.md section 7.7)."""

from pathlib import Path
from typing import Any

import yaml

from ritvo.config.schema import Config
from ritvo.inspector.inventory import Inventory

CHANGE_REQUEST_VERSION = 1
DEFAULT_NAME = "change-request.draft.yaml"


class ImportError_(Exception):
    """The change request cannot be written. Nothing is written."""


def build(
    inventory: Inventory,
    inventory_name: str,
    inventory_sha256: str,
    config: Config | None = None,
    config_name: str | None = None,
    config_sha256: str | None = None,
) -> dict[str, Any]:
    """What to add to ritvo.yaml: new agents and tools only, and never a binding."""
    known_agents = {agent.id for agent in config.agents} if config else set()
    known_tools = {tool.id for tool in config.tools} if config else set()
    agents = [a for a in inventory.agents if a.id not in known_agents]

    def known(tool_id: str, source: str) -> bool:
        """A config tool ID has no `/`: an MCP tool is also known by its name after `<server>/`."""
        return tool_id in known_tools or (
            source == "mcp" and tool_id.partition("/")[2] in known_tools
        )

    tools = [t for t in inventory.tools if not known(t.id, t.source)]
    blocked: list[dict[str, str]] = [
        {"rule": "agent.owner_missing", "subject": agent.id}
        for agent in agents
        if agent.owner is None
    ]
    blocked += [
        {"rule": "tool.tier_unknown", "subject": tool.id}
        for tool in tools
        if tool.proposed_tier is None
    ]
    return {
        "change_request_version": CHANGE_REQUEST_VERSION,
        "status": "draft",
        "inventory": {"name": inventory_name, "sha256": inventory_sha256},
        "base": ({"name": config_name, "sha256": config_sha256} if config is not None else None),
        "proposed": {
            "agents": [
                {
                    "id": agent.id,
                    "platform": agent.platform,
                    "owner": agent.owner,
                    "owner_team": agent.owner_team,
                    "source": agent.source,
                }
                for agent in agents
            ],
            "tools": [
                {
                    "id": tool.id,
                    "server": tool.server,
                    "proposed_tier": tool.proposed_tier,
                    "source": tool.source,
                }
                for tool in tools
            ],
        },
        "unchanged": {
            "agents": len(inventory.agents) - len(agents),
            "tools": len(inventory.tools) - len(tools),
        },
        "blocked_by": blocked,
    }


def write(data: dict[str, Any], out: Path) -> None:
    """Write the file, never over one that exists."""
    try:
        with out.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    except FileExistsError:
        raise ImportError_(f"{out} already exists") from None
