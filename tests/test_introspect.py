import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl
from typer.testing import CliRunner

from ritvo.cli.main import app
from ritvo.inspector.config import ConnectInfo
from ritvo.inspector.introspect import (
    IntrospectError,
    ServerResult,
    apply_results,
    probe_http,
    propose_tier,
    run_introspection,
)
from ritvo.inspector.inventory import Annotations, Auth, McpServer, load_inventory

runner = CliRunner()

STDIO_SERVER = '''
import json, os, sys
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

with open(sys.argv[1], "w", encoding="utf-8") as handle:
    json.dump(sorted(os.environ), handle)
server = MCPServer("fixture")

@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def read_thing(name: str) -> str:
    """A read. This description must never be kept."""
    return name

@server.tool(annotations=ToolAnnotations(destructive_hint=True))
def delete_thing(name: str) -> str:
    """A delete."""
    return name

@server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False))
def change_thing(name: str) -> str:
    """A change."""
    return name

@server.tool()
def mystery(name: str) -> str:
    """No hints at all."""
    return name

server.run("stdio")
'''


def _server(*, auth: bool) -> MCPServer:
    kwargs: dict[str, Any] = {}
    if auth:

        class Refuse(TokenVerifier):
            async def verify_token(self, token: str) -> None:
                return None

        kwargs = {
            "token_verifier": Refuse(),
            "auth": AuthSettings(
                issuer_url=AnyHttpUrl("https://idp.example.com"),
                resource_server_url=AnyHttpUrl("http://localhost:8000/mcp"),
                validate_token_resource=False,
                required_scopes=["orders:read"],
            ),
        }
    server = MCPServer("fixture", **kwargs)

    @server.tool(annotations=ToolAnnotations(destructive_hint=True))
    def wire(amount: int) -> int:
        """Moves money."""
        return amount

    return server


def _probe(server: MCPServer) -> ServerResult:
    async def go(url: str) -> ServerResult:
        app_ = server.streamable_http_app()

        def factory(note: Any) -> Any:
            return httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app_),
                base_url="http://localhost:8000",
                event_hooks={"response": [note]},
            )

        async with app_.router.lifespan_context(app_):
            return await probe_http(url, factory)

    return asyncio.run(go("http://localhost:8000/mcp"))


# Tier proposals


@pytest.mark.parametrize(
    ("read_only", "destructive", "tier"),
    [
        (None, True, "high"),
        (True, True, "high"),
        (True, None, "low"),
        (True, False, "low"),
        (False, False, "medium"),
        (False, None, "medium"),
        (None, False, "medium"),
        (None, None, None),
    ],
)
def test_the_tier_is_proposed_from_the_annotations(
    read_only: bool | None, destructive: bool | None, tier: str | None
) -> None:
    annotations = Annotations(
        readOnly=read_only, destructive=destructive, idempotent=None, openWorld=None
    )
    assert propose_tier(annotations) == tier


# HTTP


def test_an_open_server_answers_with_no_credential() -> None:
    result = _probe(_server(auth=False))
    assert result.status == "introspected" and result.auth is not None
    assert result.auth.anonymous is True
    assert [t.name for t in result.tools] == ["wire"]  # type: ignore[attr-defined]


def test_a_server_that_wants_a_credential_is_not_anonymous() -> None:
    result = _probe(_server(auth=True))
    assert result.status == "introspected" and result.tools == []
    assert result.auth is not None and result.auth.anonymous is False
    assert result.auth.protected_resource_metadata is True
    assert result.auth.authorization_servers == ["https://idp.example.com/"]
    assert result.auth.scopes_supported == ["orders:read"]


def test_a_server_that_does_not_answer_is_not_a_pass() -> None:
    async def go() -> ServerResult:
        def factory(note: Any) -> Any:
            def refuse(request: httpx2.Request) -> httpx2.Response:
                raise httpx2.ConnectError("refused")

            return httpx2.AsyncClient(transport=httpx2.MockTransport(refuse))

        return await probe_http("http://localhost:9/mcp", factory)

    result = asyncio.run(go())
    assert (result.status, result.reason, result.auth) == ("failed", "refused", None)


# The inventory


def _http_server() -> McpServer:
    return McpServer(
        id="demo",
        source="config",
        transport="http",
        url="https://mcp.example.com",
        command=None,
        auth=None,
    )


def _inventory(tmp_path: Path, servers: list[McpServer]) -> Any:
    from ritvo.inspector.config import ConfigRun, add_servers

    run = ConfigRun(servers=servers)
    return add_servers(None, run)


def test_results_are_merged_and_findings_worked_out(tmp_path: Path) -> None:
    inventory = _inventory(tmp_path, [_http_server()])
    result = _probe(_server(auth=False))
    result.server_id = "demo"
    from ritvo.inspector.introspect import tool_from

    result.tools = [tool_from("demo", raw) for raw in result.tools]
    merged = apply_results(inventory, [result])
    assert merged.manifest.servers_contacted == ["demo"]
    assert merged.mcp_servers[0].auth is not None and merged.mcp_servers[0].auth.anonymous is True
    tool = merged.tools[0]
    assert (tool.id, tool.source, tool.server, tool.proposed_tier) == (
        "demo/wire",
        "mcp",
        "demo",
        "high",
    )
    assert tool.annotations.destructive is True and tool.annotations.readOnly is None
    assert tool.description_hash is not None and tool.description_hash.startswith("sha256:")
    assert tool.input_schema_hash is not None and tool.input_schema_hash.startswith("sha256:")
    rules = sorted((f.rule, f.subject) for f in merged.findings)
    assert ("mcp.no_auth", "demo") in rules and ("tool.destructive_unowned", "demo/wire") in rules


def test_a_server_that_asked_for_a_credential_is_not_a_finding(tmp_path: Path) -> None:
    inventory = _inventory(tmp_path, [_http_server()])
    result = ServerResult(
        "demo",
        "introspected",
        None,
        Auth(
            protected_resource_metadata=True,
            authorization_servers=[],
            scopes_supported=[],
            anonymous=False,
        ),
        [],
    )
    merged = apply_results(inventory, [result])
    assert [f.rule for f in merged.findings] == []
    assert merged.manifest.servers_contacted == ["demo"]


def test_a_failed_or_declined_server_leaves_the_inventory_alone(tmp_path: Path) -> None:
    inventory = _inventory(tmp_path, [_http_server()])
    merged = apply_results(
        inventory, [ServerResult("demo", "failed", "timeout"), ServerResult("x", "declined")]
    )
    assert merged == inventory


# Consent and the commands


def _config(tmp_path: Path, broken: bool = False) -> tuple[Path, Path]:
    script = tmp_path / "server.py"
    script.write_text(STDIO_SERVER, encoding="utf-8")
    env_out = tmp_path / "env.json"
    config = tmp_path / "mcp.json"
    servers: dict[str, Any] = {
        "fixture": {
            "command": sys.executable,
            "args": [str(script), str(env_out), "--token=SUPERSECRETARG"],
            "env": {"SECRET_FROM_CONFIG": "value-from-the-config"},
        },
        "remote": {"url": "https://mcp.example.com/private/path?key=SECRETQUERY"},
    }
    if broken:
        servers["broken"] = {"command": "definitely-not-a-real-command-xyz"}
    config.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return config, env_out


def _id(config: Path, name: str) -> str:
    """The ID the inspector gives a server of a --config file."""
    from ritvo.inspector.config import config_location, read_configs

    run = read_configs([config_location("claude-code", str(config))])
    return next(server.id for server in run.servers if server.id.endswith("." + name))


def _inspect(tmp_path: Path, config: Path, *extra: str, input_: str | None = None) -> Any:
    return runner.invoke(
        app,
        [
            "inspect",
            "--config",
            f"claude-code:{config}",
            "--out",
            str(tmp_path / "inventory.json"),
            *extra,
        ],
        input=input_,
    )


def _consent(tmp_path: Path, *ids: str) -> Path:
    path = tmp_path / "consent.yaml"
    path.write_text(yaml.safe_dump({"consent_version": 1, "servers": list(ids)}), encoding="utf-8")
    return path


def test_a_prompt_agrees_to_one_server_and_a_stdio_server_is_introspected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_OWN_SECRET", "abc123-in-the-inspectors-environment")
    config, env_out = _config(tmp_path)
    fixture = _id(config, "fixture")
    result = _inspect(tmp_path, config, "--connect", fixture, input_="y\n")
    assert result.exit_code == 0, result.output
    assert f"{fixture}: run " in result.output and "Go ahead?" in result.output
    assert f"connect {fixture}: introspected, 4 tools" in result.output
    for secret in ("SUPERSECRETARG", "SECRETQUERY", "value-from-the-config", "/private/path"):
        assert secret not in result.output
    inventory = load_inventory(tmp_path / "inventory.json")
    assert inventory.manifest.servers_contacted == [fixture]
    tools = {t.id: t for t in inventory.tools}
    assert tools[f"{fixture}/read_thing"].proposed_tier == "low"
    assert tools[f"{fixture}/delete_thing"].proposed_tier == "high"
    assert tools[f"{fixture}/change_thing"].proposed_tier == "medium"
    assert tools[f"{fixture}/mystery"].proposed_tier is None
    text = (tmp_path / "inventory.json").read_text(encoding="utf-8")
    assert "must never be kept" not in text and "A delete" not in text
    seen = json.loads(env_out.read_text(encoding="utf-8"))
    assert "MY_OWN_SECRET" not in seen and "SECRET_FROM_CONFIG" not in seen


def test_a_declined_server_is_left_alone_and_not_contacted(tmp_path: Path) -> None:
    config, env_out = _config(tmp_path)
    fixture = _id(config, "fixture")
    result = _inspect(tmp_path, config, "--connect", fixture, input_="n\n")
    assert result.exit_code == 0 and f"connect {fixture}: declined" in result.output
    assert not env_out.exists()
    inventory = load_inventory(tmp_path / "inventory.json")
    assert inventory.manifest.servers_contacted == [] and inventory.tools == []


def test_the_default_answer_is_no(tmp_path: Path) -> None:
    config, env_out = _config(tmp_path)
    _inspect(tmp_path, config, "--connect", _id(config, "fixture"), input_="\n")
    assert not env_out.exists()


def test_a_consent_file_replaces_the_prompts(tmp_path: Path) -> None:
    config, _ = _config(tmp_path)
    fixture, remote = _id(config, "fixture"), _id(config, "remote")
    result = _inspect(
        tmp_path,
        config,
        "--connect",
        fixture,
        "--connect",
        remote,
        "--consent",
        str(_consent(tmp_path, fixture)),
    )
    assert result.exit_code == 0, result.output
    assert f"{fixture}: introspected" in result.output and f"{remote}: skipped" in result.output
    assert "Go ahead?" not in result.output


@pytest.mark.parametrize(
    "content",
    ["not: yaml: [", "consent_version: 2\nservers: []\n", "consent_version: 1\nservers: x\n", "[]"],
)
def test_a_bad_consent_file_is_refused(tmp_path: Path, content: str) -> None:
    config, _ = _config(tmp_path)
    consent = tmp_path / "bad-consent.yaml"
    consent.write_text(content, encoding="utf-8")
    result = _inspect(
        tmp_path, config, "--connect", _id(config, "fixture"), "--consent", str(consent)
    )
    assert result.exit_code == 1 and not (tmp_path / "inventory.json").exists()


def test_a_server_that_cannot_start_is_a_failure_not_a_pass(tmp_path: Path) -> None:
    config, _ = _config(tmp_path, broken=True)
    broken = _id(config, "broken")
    result = _inspect(
        tmp_path, config, "--connect", broken, "--consent", str(_consent(tmp_path, broken))
    )
    assert result.exit_code == 0 and "failed (start_failed)" in result.output
    assert load_inventory(tmp_path / "inventory.json").manifest.servers_contacted == []


def test_an_unknown_server_id_lists_the_valid_ones(tmp_path: Path) -> None:
    config, _ = _config(tmp_path)
    result = _inspect(tmp_path, config, "--connect", "nope")
    assert result.exit_code == 1 and _id(config, "fixture") in result.output
    assert not (tmp_path / "inventory.json").exists()


def test_the_option_rules(tmp_path: Path) -> None:
    config, _ = _config(tmp_path)
    assert _inspect(tmp_path, config, "--consent", str(config)).exit_code == 1
    assert (
        runner.invoke(app, ["inspect", "--registry", "vertex:x", "--connect", "a"]).exit_code == 1
    )
    refused = runner.invoke(
        app, ["inspect", "--inventory", str(tmp_path / "i.json"), "--connect", "a"]
    )
    assert refused.exit_code == 1


def test_connect_needs_the_server_to_be_named_in_this_run() -> None:
    with pytest.raises(IntrospectError, match="not a server read in this run"):
        run_introspection([], {}, ["x"], lambda server: "yes")


def test_connect_info_is_never_in_the_inventory(tmp_path: Path) -> None:
    from ritvo.inspector.config import config_location, read_configs

    config, _ = _config(tmp_path)
    run = read_configs([config_location("claude-code", str(config))])
    remote = run.connect[_id(config, "remote")]
    assert isinstance(remote, ConnectInfo)
    assert remote.url == "https://mcp.example.com/private/path?key=SECRETQUERY"
    dumped = json.dumps([s.model_dump() for s in run.servers])
    assert "SECRETQUERY" not in dumped and "SUPERSECRETARG" not in dumped
