"""Keep the latest inventory each enforcement point reports (docs/SPEC.md section 6.2)."""

from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ritvo.inspector.inventory import Inventory, write_inventory


class ReportError(Exception):
    """A reported inventory cannot be kept."""


def read_report(data: dict[str, Any], source: str) -> Inventory:
    """The report as an inventory. It may only describe the tools of its own sender."""
    try:
        inventory = Inventory.model_validate(data)
    except ValidationError:
        raise ReportError("the report is not a valid inventory") from None
    if inventory.agents or inventory.mcp_servers or inventory.findings:
        raise ReportError("a report holds tools only")
    if any(t.server != source or not t.id.startswith(f"{source}/") for t in inventory.tools):
        raise ReportError("a report names a tool of another server")
    return inventory


def keep_report(inventory: Inventory, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    write_inventory(inventory, temp)
    temp.replace(path)
