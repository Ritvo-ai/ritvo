"""The middleware reports what its server offers (docs/SPEC.md sections 5.12 and 6.2)."""

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from harness import EP, HEADERS, META, Harness
from starlette.testclient import TestClient

from ritvo.enforcement.mcp_middleware import protect
from ritvo.enforcement.runtime import Runtime
from ritvo.inspector.change_request import build
from ritvo.inspector.inventory import Inventory, load_inventory


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    harness = Harness(tmp_path)
    yield harness
    harness.close()


def list_tools(h: Harness) -> list[str]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": META}}
    headers = {**HEADERS, "Mcp-Method": "tools/list", "Authorization": f"Bearer {h.token()}"}
    with TestClient(h.server.streamable_http_app(), base_url="http://localhost:8000") as client:
        response = client.post("/mcp", json=body, headers=headers)
    return [tool["name"] for tool in response.json()["result"]["tools"]]


def reported(h: Harness, count: int) -> Inventory:
    path = h.dir / "ritvo-inventories" / f"{EP}.json"
    for _ in range(1000):
        if path.is_file():
            inventory = load_inventory(path)
            if len(inventory.tools) == count:
                return inventory
        time.sleep(0.01)
    raise AssertionError("the inventory never reached the service")


def sent(h: Harness) -> list[Any]:
    entries = [e.entry for e in h.service.ledger.entries()]
    return [e for e in entries if e.outcome == "inventory.reported"]


def test_the_tools_listed_are_kept_as_an_inventory_import_can_read(h: Harness) -> None:
    assert len(list_tools(h)) == 3
    inventory = reported(h, 3)
    assert [t.id for t in inventory.tools] == [
        f"{EP}/broker.quote",
        f"{EP}/broker.order",
        f"{EP}/ledger.adjust",
    ]
    proposed = build(inventory, "i.json", "0" * 64, h.stack.config, "ritvo.yaml", "0" * 64)
    assert proposed["proposed"]["tools"] == []


def test_a_listing_that_has_not_changed_is_not_sent_again(h: Harness) -> None:
    list_tools(h)
    reported(h, 3)
    list_tools(h)

    @h.server.tool(name="reports.send", description="Send a private-description report.")
    def send() -> str:
        return "sent"

    list_tools(h)
    reported(h, 4)
    assert len(sent(h)) == 2
    text = (h.dir / "ritvo-inventories" / f"{EP}.json").read_text(encoding="utf-8")
    assert "private-description" not in text


def test_the_tools_are_reported_at_start_up(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[Any] = []
    monkeypatch.setattr(Runtime, "send", lambda self, message: messages.append(message))
    second = protect(h.server, h.dir / "ritvo.yaml", secrets=h.stack.secrets)
    second.remove()
    assert [m.type for m in messages] == ["inventory.reported"]
    assert len(Inventory.model_validate(messages[0].inventory).tools) == 3
