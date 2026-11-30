"""MCP introspection: ask named servers what they offer (docs/SPEC.md section 7.6).

It connects only to servers the operator named with --connect and a person agreed to. It needs the
`mcp` extra. Nothing it reads is kept beyond the inventory fields of section 4.8.
"""

import asyncio
import contextlib
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import anyio

from ritvo.adapter_contract.canonical import sha256_ref
from ritvo.inspector.config import ConnectInfo
from ritvo.inspector.inventory import Annotations, Auth, Inventory, McpServer, Tool
from ritvo.inspector.registry import unowned_tool_findings

TIMEOUT_SECONDS = 10
WELL_KNOWN = "/.well-known/oauth-protected-resource"
Status = Literal["introspected", "declined", "skipped", "failed"]
# The SDK's own default safe set. The config's env values and the rest of ours are not passed.
Consent = Literal["yes", "declined", "skipped"]


class IntrospectError(Exception):
    """The request cannot be carried out. Nothing is written."""


@dataclass
class ServerResult:
    server_id: str
    status: Status
    reason: str | None = None
    auth: Auth | None = None
    tools: list[Tool] = field(default_factory=list)


def propose_tier(annotations: Annotations) -> Literal["low", "medium", "high"] | None:
    """high when destructive, else low when read-only, else medium if one is known false."""
    if annotations.destructive is True:
        return "high"
    if annotations.readOnly is True:
        return "low"
    if annotations.destructive is False or annotations.readOnly is False:
        return "medium"
    return None


def tool_from(server_id: str, tool: Any) -> Tool:
    hints = tool.annotations
    annotations = Annotations(
        readOnly=getattr(hints, "read_only_hint", None),
        destructive=getattr(hints, "destructive_hint", None),
        idempotent=getattr(hints, "idempotent_hint", None),
        openWorld=getattr(hints, "open_world_hint", None),
    )
    return Tool(
        id=f"{server_id}/{tool.name}",
        source="mcp",
        server=server_id,
        sdk=None,
        platform_ref=None,
        calls=[],
        description_hash=sha256_ref(tool.description or ""),
        input_schema_hash=sha256_ref(tool.input_schema or {}),
        annotations=annotations,
        proposed_tier=propose_tier(annotations),
        reached_by=[],
    )


def _flat(error: BaseException) -> list[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        return [leaf for part in error.exceptions for leaf in _flat(part)]
    return [error]


def _reason(error: BaseException) -> str:
    leaves = _flat(error)
    names = " ".join(type(leaf).__name__ for leaf in leaves)
    if any(isinstance(leaf, TimeoutError) for leaf in leaves) or "Timeout" in names:
        return "timeout"
    if any(isinstance(leaf, FileNotFoundError | PermissionError) for leaf in leaves):
        return "start_failed"
    if "Connect" in names or isinstance(error, OSError):
        return "refused"
    return "protocol"


def _default_client(note: Any) -> Any:
    import httpx2

    return httpx2.AsyncClient(
        timeout=TIMEOUT_SECONDS, follow_redirects=False, event_hooks={"response": [note]}
    )


async def _list_tools(read: Any, write: Any) -> list[Any]:
    from mcp import ClientSession

    async with ClientSession(read, write) as session:
        await session.initialize()
        return list((await session.list_tools()).tools)


async def _metadata(http: Any, url: str) -> tuple[bool | None, list[str], list[str]]:
    """RFC 9728 metadata, read with no credential: for the resource's own path, then the root."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}"
    path = parts.path.rstrip("/")
    addresses = [origin + WELL_KNOWN + path] if path else []
    addresses.append(origin + WELL_KNOWN)
    verdict: bool | None = False
    for address in addresses:
        try:
            response = await http.get(address)
        except Exception:
            verdict = None
            continue
        if response.status_code == 404:
            continue
        if response.status_code != 200:
            verdict = None
            continue
        try:
            data = response.json()
        except ValueError:
            verdict = None
            continue
        if not isinstance(data, dict):
            verdict = None
            continue

        def strings(key: str, data: dict[str, Any] = data) -> list[str]:
            value = data.get(key)
            return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []

        return True, strings("authorization_servers"), strings("scopes_supported")
    return verdict, [], []


async def probe_http(url: str, client_factory: Callable[[Any], Any] | None = None) -> ServerResult:
    """Ask an http server for its tools with no credential. `client_factory` is for tests."""
    from mcp.client.streamable_http import streamable_http_client

    statuses: list[int] = []

    async def note(response: Any) -> None:
        statuses.append(response.status_code)

    client = (client_factory or _default_client)(note)
    result = ServerResult("", "failed")
    try:
        found, authorization, scopes = await _metadata(client, url)
        try:
            with anyio.fail_after(TIMEOUT_SECONDS):
                async with streamable_http_client(url, http_client=client) as streams:
                    tools = await _list_tools(streams[0], streams[1])
            anonymous: bool | None = True
            result = ServerResult("", "introspected", None, None, tools)
        except BaseException as error:
            if isinstance(error, KeyboardInterrupt | SystemExit):
                raise
            if any(code in (401, 403) for code in statuses):
                anonymous = False
                result = ServerResult("", "introspected", None, None, [])
            else:
                return ServerResult("", "failed", _reason(error))
        result.auth = Auth(
            protected_resource_metadata=bool(found),
            authorization_servers=authorization,
            scopes_supported=scopes,
            anonymous=anonymous,
        )
        return result
    finally:
        with contextlib.suppress(Exception):
            await client.aclose()


async def probe_stdio(argv: tuple[str, ...]) -> ServerResult:
    """Start a server with its config's command and arguments and ask it for its tools."""
    from mcp import StdioServerParameters
    from mcp.client.stdio import stdio_client

    parameters = StdioServerParameters(command=argv[0], args=list(argv[1:]), env={})
    try:
        with anyio.fail_after(TIMEOUT_SECONDS):
            with Path(os.devnull).open("w", encoding="utf-8") as quiet:
                async with stdio_client(parameters, errlog=quiet) as streams:
                    tools = await _list_tools(streams[0], streams[1])
    except BaseException as error:
        if isinstance(error, KeyboardInterrupt | SystemExit):
            raise
        return ServerResult("", "failed", _reason(error))
    return ServerResult("", "introspected", None, None, list(tools))


def run_introspection(
    servers: list[McpServer],
    infos: dict[str, ConnectInfo],
    named: list[str],
    consent: Callable[[McpServer], Consent],
    probe_http_fn: Callable[[str], Any] = probe_http,
) -> list[ServerResult]:
    """Introspect each named server that a person agreed to, in the order named."""
    by_id = {server.id: server for server in servers}
    unknown = [name for name in named if name not in by_id or name not in infos]
    if unknown:
        valid = ", ".join(sorted(by_id)) or "none: read servers with --defaults or --config"
        raise IntrospectError(
            f"--connect names {unknown[0]!r}, which is not a server read in this run; "
            f"valid IDs: {valid}"
        )
    results: list[ServerResult] = []
    for name in named:
        server, info = by_id[name], infos[name]
        agreed = consent(server)
        if agreed != "yes":
            results.append(ServerResult(name, agreed))
            continue
        if server.transport == "http" and info.url:
            probe = asyncio.run(probe_http_fn(info.url))
        elif server.transport == "stdio" and info.argv:
            probe = asyncio.run(probe_stdio(info.argv))
        else:
            results.append(ServerResult(name, "failed", "no_address"))
            continue
        probe.server_id = name
        probe.tools = [
            tool_from(name, raw) if not isinstance(raw, Tool) else raw for raw in probe.tools
        ]
        results.append(probe)
    return results


def apply_results(inventory: Inventory, results: list[ServerResult]) -> Inventory:
    """Add what introspection read, and work the findings out again."""
    done = [r for r in results if r.status == "introspected"]
    if not done:
        return inventory
    by_id = {r.server_id: r for r in done}
    servers = [
        server.model_copy(update={"auth": by_id[server.id].auth})
        if server.id in by_id and server.transport == "http"
        else server
        for server in inventory.mcp_servers
    ]
    replaced = {r.server_id for r in done}
    tools = [t for t in inventory.tools if not (t.source == "mcp" and t.server in replaced)]
    for result in done:
        tools += result.tools
    contacted = [*inventory.manifest.servers_contacted]
    contacted += [r.server_id for r in done if r.server_id not in contacted]
    anonymous = [
        s.id
        for s in servers
        if s.transport == "http" and s.auth is not None and s.auth.anonymous is True
    ]
    kept = [
        f for f in inventory.findings if f.rule not in ("mcp.no_auth", "tool.destructive_unowned")
    ]
    findings = [
        *kept,
        *unowned_tool_findings(tools, list(inventory.agents)),
        *(_no_auth(server_id) for server_id in anonymous),
    ]
    data = inventory.model_dump()
    data.update(
        mcp_servers=[s.model_dump() for s in servers],
        tools=[t.model_dump() for t in tools],
        findings=[f.model_dump() for f in findings],
        manifest={**inventory.manifest.model_dump(), "servers_contacted": contacted},
    )
    return Inventory.model_validate(data)


def _no_auth(server_id: str) -> Any:
    from ritvo.inspector.inventory import Finding

    return Finding(rule="mcp.no_auth", subject=server_id, agents=[])
