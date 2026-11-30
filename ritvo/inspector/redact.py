"""Redact an inventory for a report that leaves the team (docs/SPEC.md section 7.9)."""

import hashlib
import re
from typing import Any

from ritvo.inspector.inventory import Inventory

_CREDENTIAL_ENDING = re.compile(r"(_API_KEY|_KEY|_TOKEN|_SECRET|_PASSWORD|_CREDENTIALS)$")


def short(name: str) -> str:
    """`h-` and the first 8 hex characters of the SHA-256 of the name."""
    return "h-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]


def secretish(name: str) -> str:
    """A credential or environment name, hashed, keeping an ending that says what it is."""
    match = _CREDENTIAL_ENDING.search(name)
    return short(name) + (match.group(0) if match else "")


class Names:
    """The same name always gets the same hash, in a report and in a diff."""

    def __init__(self, *inventories: Inventory) -> None:
        self.map: dict[str, str] = {}
        for inventory in inventories:
            for agent in inventory.agents:
                self.map[agent.id] = short(agent.id)
            for server in inventory.mcp_servers:
                self.map[server.id] = short(server.id)
            for tool in inventory.tools:
                self.map[tool.id] = self._tool(tool.id, tool.source, tool.server, tool.sdk)
            for agent in inventory.agents:
                for value in (agent.owner, agent.owner_team):
                    if value:
                        self.map[value] = short(value)
                if agent.credential:
                    self.map[agent.credential] = secretish(agent.credential)
            for name in inventory.manifest.env_names_seen:
                self.map[name] = secretish(name)
            for issuer in inventory.identity.issuers:
                self.map[issuer] = short(issuer)

    @staticmethod
    def _tool(tool_id: str, source: str, server: str | None, sdk: str | None) -> str:
        head, _, tail = tool_id.partition("/")
        if source == "mcp":
            return f"{short(head)}/{short(tail)}"
        return f"{short(head)}/{tail if sdk and tail == sdk else short(tail)}"

    def __call__(self, value: str | None) -> str | None:
        if value is None:
            return None
        return self.map.get(value) or short(value)


def redact_inventory(inventory: Inventory, names: Names | None = None) -> Inventory:
    n = names or Names(inventory)
    data = inventory.model_dump()
    for agent in data["agents"]:
        agent["id"] = n(agent["id"])
        agent["name"] = n(agent["name"])
        agent["owner"] = n(agent["owner"])
        agent["owner_team"] = n(agent["owner_team"])
        agent["credential"] = n(agent["credential"])
        agent["platform_ref"] = None
    for server in data["mcp_servers"]:
        server["id"] = n(server["id"])
        server["url"] = None
        server["command"] = None
        if server["auth"] is not None:
            server["auth"]["authorization_servers"] = [
                short(url) for url in server["auth"]["authorization_servers"]
            ]
    for tool in data["tools"]:
        tool["id"] = n(tool["id"])
        tool["server"] = n(tool["server"])
        tool["platform_ref"] = None
        tool["reached_by"] = [n(agent) for agent in tool["reached_by"]]
    for finding in data["findings"]:
        finding["subject"] = n(finding["subject"])
        finding["agents"] = [n(agent) for agent in finding["agents"]]
    manifest = data["manifest"]
    manifest["paths"] = []
    manifest["unreadable"] = []
    manifest["servers_contacted"] = [n(server) for server in manifest["servers_contacted"]]
    manifest["env_names_seen"] = sorted(str(n(name)) for name in manifest["env_names_seen"])
    for overlay in manifest["owner_overlays"]:
        overlay["agent"] = n(overlay["agent"])
        overlay["previous"] = n(overlay["previous"])
    data["identity"]["issuers"] = [n(issuer) for issuer in data["identity"]["issuers"]]
    return Inventory.model_validate(data)


def redact_diff(diff: dict[str, Any], names: Names) -> dict[str, Any]:
    """The same hashed names in a diff. Values of owner and credential fields are hashed too."""
    hidden_fields = {"owner", "owner_team", "credential"}
    drop_fields = {"url"}

    def value(field: str, item: Any) -> Any:
        if field in drop_fields:
            return None
        if field in hidden_fields and isinstance(item, str):
            return names(item)
        if field == "reached_by" and isinstance(item, list):
            return [names(agent) for agent in item]
        if field == "auth" and isinstance(item, dict):
            return {
                **item,
                "authorization_servers": [short(url) for url in item["authorization_servers"]],
            }
        return item

    result: dict[str, Any] = {key: diff[key] for key in ("diff_version", "previous", "current")}
    for section in ("agents", "servers", "tools"):
        result[section] = {
            "added": [names(item) for item in diff[section]["added"]],
            "removed": [names(item) for item in diff[section]["removed"]],
            "changed": [
                {
                    "id": names(change["id"]),
                    "fields": [
                        {
                            "field": f["field"],
                            "old": value(f["field"], f["old"]),
                            "new": value(f["field"], f["new"]),
                        }
                        for f in change["fields"]
                    ],
                }
                for change in diff[section]["changed"]
            ],
        }
    result["findings"] = {
        key: [{"rule": f["rule"], "subject": names(f["subject"])} for f in diff["findings"][key]]
        for key in ("new", "resolved")
    }
    return result
