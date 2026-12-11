"""What an MCP server offers, as the inventory it reports (docs/SPEC.md section 5.12).

Built as plain data: the enforcement side shares only the contract with the Governance OS, which
checks the report against the inspector's schema. Descriptions are hashed, never sent.
"""

from typing import Any

from mcp.types import ListToolsResult

from ritvo import __version__
from ritvo.adapter_contract.canonical import sha256_ref

SCHEMA_VERSION = 3


def _tier(destructive: bool | None, read_only: bool | None) -> str | None:
    if destructive is True:
        return "high"
    if read_only is True:
        return "low"
    if destructive is False or read_only is False:
        return "medium"
    return None


def _tool(source: str, tool: Any) -> dict[str, Any]:
    hints = tool.annotations
    annotations = {
        "readOnly": getattr(hints, "read_only_hint", None),
        "destructive": getattr(hints, "destructive_hint", None),
        "idempotent": getattr(hints, "idempotent_hint", None),
        "openWorld": getattr(hints, "open_world_hint", None),
    }
    return {
        "id": f"{source}/{tool.name}",
        "source": "mcp",
        "server": source,
        "sdk": None,
        "platform_ref": None,
        "calls": [],
        "description_hash": sha256_ref(tool.description or ""),
        "input_schema_hash": sha256_ref(tool.input_schema or {}),
        "annotations": annotations,
        "proposed_tier": _tier(annotations["destructive"], annotations["readOnly"]),
        "reached_by": [],
    }


class SelfReport:
    """Collects the tools seen in `tools/list` answers, over every page."""

    def __init__(self, source: str) -> None:
        self._source = source
        self._tools: dict[str, dict[str, Any]] = {}

    def seen(self, answer: Any, timestamp: str) -> dict[str, Any] | None:
        """The inventory to report when this answer adds or changes a tool, otherwise None."""
        if isinstance(answer, dict):
            answer = ListToolsResult.model_validate(answer)
        changed = False
        for raw in answer.tools:
            tool = _tool(self._source, raw)
            if self._tools.get(raw.name) != tool:
                self._tools[raw.name] = tool
                changed = True
        if not changed:
            return None
        return {
            "schema_version": SCHEMA_VERSION,
            "generated_at": timestamp,
            "tool": f"ritvo-inspect {__version__}",
            "manifest": {
                "paths": [],
                "files_read": 0,
                "unreadable": [],
                "servers_contacted": [],
                "env_names_seen": [],
                "registry_exports": [],
                "owner_overlays": [],
            },
            "agents": [],
            "mcp_servers": [],
            "tools": list(self._tools.values()),
            "identity": {"issuers": []},
            "findings": [],
        }
