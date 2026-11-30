import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from ritvo.cli.main import app
from ritvo.cli.pdf import PdfError, find_browser, render_pdf
from ritvo.inspector.change_request import ImportError_, build, write
from ritvo.inspector.diff import counts, diff_inventories, total
from ritvo.inspector.inventory import Inventory, load_inventory
from ritvo.inspector.redact import Names, redact_diff, redact_inventory, secretish, short

runner = CliRunner()
HASH = "sha256:" + "c0" * 32
SECRET_NAMES = [
    "acme.research",
    "acme.pricing",
    "alice-the-owner",
    "research-team",
    "ACME_BROKER_API_KEY",
    "ACME_SHARED_KEY",
    "prod-orders",
    "place_order",
    "https://idp.acme.example",
    "/srv/agents/acme/secret-folder",
]


def _agent(agent_id: str, owner: str | None, credential: str | None = None) -> dict[str, Any]:
    return {
        "id": agent_id,
        "source": "code",
        "name": f"{agent_id} display",
        "platform": "agentcore",
        "platform_ref": f"/srv/agents/acme/secret-folder/{agent_id}.py",
        "framework": "langgraph",
        "owner": owner,
        "owner_team": "research-team" if owner else None,
        "credential": credential,
    }


def _tool(server: str, name: str, tier: str | None, reached_by: list[str]) -> dict[str, Any]:
    return {
        "id": f"{server}/{name}",
        "source": "mcp",
        "server": server,
        "sdk": None,
        "platform_ref": None,
        "calls": [],
        "description_hash": HASH,
        "input_schema_hash": HASH,
        "annotations": {
            "readOnly": None,
            "destructive": tier == "high",
            "idempotent": None,
            "openWorld": None,
        },
        "proposed_tier": tier,
        "reached_by": reached_by,
    }


def _data(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": 3,
        "generated_at": "2026-11-25T09:00:00Z",
        "tool": "ritvo-inspect 0.1.0",
        "manifest": {
            "paths": ["/srv/agents/acme/secret-folder"],
            "files_read": 3,
            "unreadable": ["/srv/agents/acme/secret-folder/broken.json"],
            "servers_contacted": ["prod-orders"],
            "env_names_seen": ["ACME_BROKER_API_KEY", "PLAIN_NAME"],
            "registry_exports": [],
            "owner_overlays": [],
        },
        "agents": [
            _agent("acme.research", "alice-the-owner", "ACME_SHARED_KEY"),
            _agent("acme.pricing", None, "ACME_SHARED_KEY"),
        ],
        "mcp_servers": [
            {
                "id": "prod-orders",
                "source": "config",
                "transport": "http",
                "url": "https://idp.acme.example",
                "command": None,
                "auth": {
                    "protected_resource_metadata": True,
                    "authorization_servers": ["https://idp.acme.example"],
                    "scopes_supported": ["orders:read"],
                    "anonymous": False,
                },
            },
            {
                "id": "local-files",
                "source": "config",
                "transport": "stdio",
                "url": None,
                "command": "acme-files-server",
                "auth": None,
            },
        ],
        "tools": [
            _tool("prod-orders", "place_order", "high", ["acme.research"]),
            _tool("prod-orders", "list_orders", "low", []),
        ],
        "identity": {"issuers": ["https://idp.acme.example"]},
        "findings": [
            {"rule": "agent.no_owner", "subject": "acme.pricing", "agents": ["acme.pricing"]},
            {
                "rule": "identity.shared_key_name",
                "subject": "ACME_SHARED_KEY",
                "agents": ["acme.pricing", "acme.research"],
            },
        ],
    }
    data.update(changes)
    return data


def _write(tmp_path: Path, name: str, data: dict[str, Any]) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _inventory(data: dict[str, Any] | None = None) -> Inventory:
    return Inventory.model_validate(data or _data())


# Import


def _build(config: Any = None) -> dict[str, Any]:
    return build(
        _inventory(),
        "inventory.json",
        "ab" * 32,
        config,
        "ritvo.yaml" if config else None,
        "cd" * 32 if config else None,
    )


def test_import_proposes_what_is_new_and_never_a_binding(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "import",
            str(_write(tmp_path, "inventory.json", _data())),
            "--out",
            str(tmp_path / "cr.yaml"),
        ],
    )
    assert result.exit_code == 0, result.output
    data = yaml.safe_load((tmp_path / "cr.yaml").read_text(encoding="utf-8"))
    assert data["change_request_version"] == 1 and data["status"] == "draft"
    assert data["inventory"]["name"] == "inventory.json" and data["base"] is None
    assert [a["id"] for a in data["proposed"]["agents"]] == ["acme.research", "acme.pricing"]
    assert [t["id"] for t in data["proposed"]["tools"]] == [
        "prod-orders/place_order",
        "prod-orders/list_orders",
    ]
    assert "bindings" not in data and "bindings" not in data["proposed"]
    assert data["blocked_by"] == [{"rule": "agent.owner_missing", "subject": "acme.pricing"}]
    assert "1 block approval" in result.output and "proposed: 2 agents, 2 tools" in result.output


def test_a_tool_with_no_tier_blocks_approval() -> None:
    data = _data()
    data["tools"][1]["proposed_tier"] = None
    built = build(_inventory(data), "i.json", "ab" * 32)
    assert built["blocked_by"][-1] == {
        "rule": "tool.tier_unknown",
        "subject": "prod-orders/list_orders",
    }


def test_what_is_already_in_ritvo_yaml_is_unchanged(tmp_path: Path) -> None:
    config = tmp_path / "ritvo.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "agents": [{"id": "acme.research", "owner": "alice"}],
                "tools": [{"id": "place_order", "tier": "high"}],
            }
        ),
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        [
            "import",
            str(_write(tmp_path, "inventory.json", _data())),
            "--config",
            str(config),
            "--out",
            str(tmp_path / "cr.yaml"),
        ],
    )
    assert result.exit_code == 0, result.output
    data = yaml.safe_load((tmp_path / "cr.yaml").read_text(encoding="utf-8"))
    assert [a["id"] for a in data["proposed"]["agents"]] == ["acme.pricing"]
    assert [t["id"] for t in data["proposed"]["tools"]] == ["prod-orders/list_orders"]
    assert data["unchanged"] == {"agents": 1, "tools": 1}
    assert data["base"]["name"] == "ritvo.yaml" and len(data["base"]["sha256"]) == 64
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["agents"] == [
        {"id": "acme.research", "owner": "alice"}
    ]


def test_the_change_request_holds_no_credential_url_command_or_path(tmp_path: Path) -> None:
    runner.invoke(
        app,
        [
            "import",
            str(_write(tmp_path, "inventory.json", _data())),
            "--out",
            str(tmp_path / "cr.yaml"),
        ],
    )
    text = (tmp_path / "cr.yaml").read_text(encoding="utf-8")
    for leaked in (
        "ACME_SHARED_KEY",
        "idp.acme.example",
        "acme-files-server",
        "secret-folder",
        "ACME_BROKER",
    ):
        assert leaked not in text


def test_import_never_writes_over_a_file_or_reads_a_bad_inventory(tmp_path: Path) -> None:
    inventory = _write(tmp_path, "inventory.json", _data())
    out = tmp_path / "cr.yaml"
    out.write_text("mine\n", encoding="utf-8")
    assert runner.invoke(app, ["import", str(inventory), "--out", str(out)]).exit_code == 1
    assert out.read_text(encoding="utf-8") == "mine\n"
    bad = _write(tmp_path, "bad.json", {"schema_version": 2})
    result = runner.invoke(app, ["import", str(bad), "--out", str(tmp_path / "new.yaml")])
    assert result.exit_code == 1 and not (tmp_path / "new.yaml").exists()
    with pytest.raises(ImportError_):
        write({"a": 1}, out)
    assert build is not None


# Comparison


def _changed() -> dict[str, Any]:
    data = _data()
    data["agents"][1]["owner"] = "dana"
    data["agents"][1]["owner_team"] = "ops"
    data["agents"].append(_agent("acme.new", "erin", None))
    data["tools"][0]["proposed_tier"] = "medium"
    data["tools"][0]["annotations"]["destructive"] = False
    data["tools"].pop(1)
    data["mcp_servers"].pop(1)
    data["mcp_servers"][0]["auth"]["scopes_supported"] = ["orders:read", "orders:write"]
    data["findings"] = [
        {
            "rule": "identity.shared_key_name",
            "subject": "ACME_SHARED_KEY",
            "agents": ["acme.pricing", "acme.research"],
        },
        {"rule": "mcp.no_auth", "subject": "prod-orders", "agents": []},
    ]
    return data


def _diff() -> dict[str, Any]:
    return diff_inventories(
        _inventory(),
        _inventory(_changed()),
        {"name": "old.json", "sha256": "a" * 64},
        {"name": "new.json", "sha256": "b" * 64},
    )


def test_things_are_matched_by_id() -> None:
    diff = _diff()
    assert diff["agents"]["added"] == ["acme.new"] and diff["agents"]["removed"] == []
    assert diff["agents"]["changed"] == [
        {
            "id": "acme.pricing",
            "fields": [
                {"field": "owner", "old": None, "new": "dana"},
                {"field": "owner_team", "old": None, "new": "ops"},
            ],
        }
    ]
    assert diff["servers"]["removed"] == ["local-files"]
    assert [c["fields"][0]["field"] for c in diff["servers"]["changed"]] == ["auth"]
    assert diff["tools"]["removed"] == ["prod-orders/list_orders"]
    assert [f["field"] for f in diff["tools"]["changed"][0]["fields"]] == [
        "proposed_tier",
        "annotations",
    ]
    assert diff["findings"]["new"] == [{"rule": "mcp.no_auth", "subject": "prod-orders"}]
    assert diff["findings"]["resolved"] == [{"rule": "agent.no_owner", "subject": "acme.pricing"}]
    assert counts(diff) == {"agents": (1, 0, 1), "servers": (0, 1, 1), "tools": (0, 1, 1)}
    assert total(diff) == 8


def test_the_same_inventory_has_no_changes() -> None:
    same = diff_inventories(
        _inventory(), _inventory(), {"name": "a", "sha256": "0"}, {"name": "b", "sha256": "0"}
    )
    assert total(same) == 0


def _inspect(tmp_path: Path, old: Path, *extra: str) -> Any:
    inventory = _write(tmp_path, "inventory.json", _changed())
    return runner.invoke(
        app, ["inspect", "--inventory", str(inventory), "--compare", str(old), *extra]
    )


def test_compare_writes_the_diff_and_the_report_shows_it(tmp_path: Path) -> None:
    old = _write(tmp_path, "old.json", _data())
    result = _inspect(tmp_path, old, "--report")
    assert result.exit_code == 0, result.output
    assert (
        "agents: 1 added, 0 removed, 1 changed" in result.output
        and "findings: 1 new, 1 resolved" in result.output
    )
    diff = json.loads((tmp_path / "inventory.diff.json").read_text(encoding="utf-8"))
    assert diff["diff_version"] == 1 and diff["previous"]["name"] == "old.json"
    html = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert "Compared with the scan of sha256" in html and "acme.new" in html
    assert "Not compared" not in html and "8 since the previous scan" in html


def test_without_compare_the_report_says_not_compared(tmp_path: Path) -> None:
    inventory = _write(tmp_path, "inventory.json", _changed())
    runner.invoke(app, ["inspect", "--inventory", str(inventory), "--report"])
    assert "Not compared. No previous inventory was given." in (tmp_path / "report.html").read_text(
        encoding="utf-8"
    )
    assert not (tmp_path / "inventory.diff.json").exists()


def test_compare_alone_writes_the_diff_and_no_report(tmp_path: Path) -> None:
    old = _write(tmp_path, "old.json", _data())
    assert _inspect(tmp_path, old).exit_code == 0
    assert (tmp_path / "inventory.diff.json").is_file() and not (tmp_path / "report.html").exists()


def test_a_previous_inventory_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    old = _write(tmp_path, "old.json", {"schema_version": 2})
    result = _inspect(tmp_path, old, "--report")
    assert result.exit_code == 1 and not (tmp_path / "inventory.diff.json").exists()


def test_the_inventory_and_the_previous_one_are_never_changed(tmp_path: Path) -> None:
    old = _write(tmp_path, "old.json", _data())
    before_old = old.read_bytes()
    _inspect(tmp_path, old, "--report")
    assert old.read_bytes() == before_old
    assert (
        load_inventory(tmp_path / "inventory.json").model_dump()
        == _inventory(_changed()).model_dump()
    )


# Redaction


def test_hashes_are_short_and_stable() -> None:
    assert short("alice") == short("alice") != short("alicf")
    assert short("alice").startswith("h-") and len(short("alice")) == 10
    assert secretish("ACME_API_KEY") == short("ACME_API_KEY") + "_API_KEY"
    assert secretish("PLAIN") == short("PLAIN")


def test_a_redacted_inventory_holds_no_name_path_or_command() -> None:
    redacted = redact_inventory(_inventory())
    text = json.dumps(redacted.model_dump())
    for name in [
        *SECRET_NAMES,
        "acme-files-server",
        "local-files",
        "list_orders",
        "PLAIN_NAME",
        "broken.json",
    ]:
        assert name not in text, name
    assert redacted.manifest.paths == [] and redacted.manifest.unreadable == []
    assert redacted.manifest.files_read == 3
    assert all(a.platform_ref is None for a in redacted.agents)
    assert all(s.url is None and s.command is None for s in redacted.mcp_servers)
    assert [a.platform for a in redacted.agents] == ["agentcore", "agentcore"]


def test_redaction_is_consistent_so_the_report_still_reads() -> None:
    redacted = redact_inventory(_inventory())
    agent_ids = {a.id for a in redacted.agents}
    assert {f.subject for f in redacted.findings if f.rule == "agent.no_owner"} <= agent_ids
    assert redacted.tools[0].reached_by == [redacted.agents[0].id]
    server = redacted.tools[0].server
    assert server == redacted.mcp_servers[0].id
    assert server is not None and redacted.tools[0].id.startswith(server + "/")
    shared = next(f for f in redacted.findings if f.rule == "identity.shared_key_name")
    assert shared.subject == redacted.agents[0].credential and shared.subject.endswith("_KEY")
    assert any(n.endswith("_API_KEY") for n in redacted.manifest.env_names_seen)


def test_a_redacted_report_and_diff_hold_no_name(tmp_path: Path) -> None:
    old = _write(tmp_path, "old.json", _data())
    result = _inspect(tmp_path, old, "--report", "--redact")
    assert result.exit_code == 0, result.output
    html = (tmp_path / "report.html").read_text(encoding="utf-8")
    diff = (tmp_path / "inventory.diff.json").read_text(encoding="utf-8")
    for name in [*SECRET_NAMES, "acme-files-server", "dana", "erin", "list_orders", "acme.new"]:
        assert name not in html, name
        assert name not in diff, name
    assert "Redacted" in html and "not anonymisation" in html and "h-" in html
    assert "sha256 " + load_hash(tmp_path / "inventory.json") in html


def load_hash(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_redacted_diff_uses_the_same_hashes_as_the_report() -> None:
    old, new = _inventory(), _inventory(_changed())
    names = Names(old, new)
    diff = redact_diff(_diff(), names)
    assert diff["agents"]["added"] == [short("acme.new")]
    assert diff["tools"]["removed"] == [f"{short('prod-orders')}/{short('list_orders')}"]
    assert diff["agents"]["changed"][0]["fields"][0]["new"] == short("dana")
    assert redact_inventory(new, names).agents[-1].id == short("acme.new")


def test_the_original_inventory_is_not_changed_by_redacting(tmp_path: Path) -> None:
    inventory = _write(tmp_path, "inventory.json", _data())
    before = inventory.read_bytes()
    runner.invoke(app, ["inspect", "--inventory", str(inventory), "--report", "--redact"])
    assert inventory.read_bytes() == before


def test_redact_needs_a_report_or_a_comparison(tmp_path: Path) -> None:
    inventory = _write(tmp_path, "inventory.json", _data())
    result = runner.invoke(app, ["inspect", "--inventory", str(inventory), "--redact"])
    assert result.exit_code == 1


# PDF


class _Done:
    returncode = 0


def _fake_browser(monkeypatch: pytest.MonkeyPatch, write: bool = True) -> list[list[str]]:
    seen: list[list[str]] = []

    def run(command: list[str], **kwargs: Any) -> _Done:
        seen.append(command)
        target = next(a for a in command if a.startswith("--print-to-pdf=")).split("=", 1)[1]
        if write:
            Path(target).write_bytes(b"%PDF-1.4 fake")
        return _Done()

    monkeypatch.setattr(subprocess, "run", run)
    return seen


def test_no_browser_means_no_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import ritvo.cli.pdf as pdf

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(pdf, "PLACES", ())
    assert find_browser() is None
    with pytest.raises(PdfError, match="no Chromium"):
        render_pdf(tmp_path / "report.html", tmp_path / "report.pdf")


def test_the_browser_is_run_without_a_shell_on_the_local_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _fake_browser(monkeypatch)
    html = tmp_path / "report.html"
    html.write_text("<html></html>", encoding="utf-8")
    out = tmp_path / "report.pdf"
    out.write_bytes(b"old")
    render_pdf(html, out, browser="/fake/chrome")
    command = seen[0]
    assert (
        command[0] == "/fake/chrome"
        and "--headless" in command
        and "--no-pdf-header-footer" in command
    )
    assert command[-1] == html.resolve().as_uri() and "--no-sandbox" not in command
    assert any(a.startswith("--user-data-dir=") for a in command)
    assert out.read_bytes().startswith(b"%PDF")


def test_a_browser_that_writes_nothing_leaves_the_old_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_browser(monkeypatch, write=False)
    html = tmp_path / "report.html"
    html.write_text("x", encoding="utf-8")
    out = tmp_path / "report.pdf"
    out.write_bytes(b"old")
    with pytest.raises(PdfError, match="wrote no PDF"):
        render_pdf(html, out, browser="/fake/chrome")
    assert out.read_bytes() == b"old"


def test_pdf_writes_the_report_first_and_fails_cleanly_without_a_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ritvo.cli.pdf as pdf

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(pdf, "PLACES", ())
    inventory = _write(tmp_path, "inventory.json", _data())
    result = runner.invoke(app, ["inspect", "--inventory", str(inventory), "--pdf"])
    assert result.exit_code == 1 and "Print" in result.output and "report.html" in result.output
    assert (tmp_path / "report.html").is_file() and not (tmp_path / "report.pdf").exists()


def test_pdf_with_a_browser_writes_both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import ritvo.cli.pdf as pdf

    _fake_browser(monkeypatch)
    monkeypatch.setattr(pdf, "find_browser", lambda: "/fake/chrome")
    inventory = _write(tmp_path, "inventory.json", _data())
    result = runner.invoke(app, ["inspect", "--inventory", str(inventory), "--pdf"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "report.html").is_file() and (tmp_path / "report.pdf").is_file()
