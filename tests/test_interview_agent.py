import asyncio
import importlib.util
import inspect
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import ISS, Stack, make_stack, write_enforcement_files
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from pydantic import AnyHttpUrl
from starlette.testclient import TestClient

from ritvo.config.load import load_config
from ritvo.demo.runner import run_demo
from ritvo.diagnostic.review.interview import Proposals
from ritvo.diagnostic.review.scoring import ReviewError, load_answers
from ritvo.enforcement.mcp_middleware import protect, token_verifier

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "interview-agent"
DRAFT = (
    "review_version: 1\ndraft: true\norganisation: Example Logistics Ltd\n"
    "answers:\n  record.decisions: partly\nbasis:\n  record.decisions:\n"
    "    source: observed\n    evidence: ledger.db sha256:abc question sha256:def\n"
)


def _proposals(tmp_path: Path, text: str = DRAFT) -> tuple[Proposals, Path, Path]:
    answers = tmp_path / "answers.yaml"
    answers.write_text(text, encoding="utf-8")
    folder = tmp_path / "proposals"
    return Proposals(answers, folder), answers, folder / "answers.interview.yaml"


def test_the_example_config_loads_and_registers_two_tools_and_no_approval_tool() -> None:
    config = load_config(EXAMPLE / "ritvo.yaml")
    assert config.mode == "observe"
    assert [tool.id for tool in config.tools] == [
        "interview.open_questions",
        "interview.record_answer",
    ]
    assert [agent.owner for agent in config.agents] == ["alice"]


def test_a_governed_call_records_the_answer_and_the_ledger_holds_the_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = (EXAMPLE / "answers.yaml").read_text(encoding="utf-8")
    monkeypatch.setenv("RITVO_INTERVIEW_ANSWERS", str(EXAMPLE / "answers.yaml"))
    monkeypatch.setenv("RITVO_INTERVIEW_PROPOSALS", str(tmp_path / "proposals"))
    result = run_demo(EXAMPLE)
    assert [(o.tool, o.passed, o.would_decide) for o in result.outcomes] == [
        ("interview.open_questions", True, "allow"),
        ("interview.record_answer", True, "allow"),
    ]
    assert result.verified and result.decisions == 2
    written = load_answers(tmp_path / "proposals" / "answers.interview.yaml")
    assert written.answers["agents.owner"] == "some"
    assert written.basis["agents.owner"].source == "asserted"
    assert written.basis["agents.owner"].evidence is None
    assert written.answers["agents.inventory"] == "partial"
    assert (EXAMPLE / "answers.yaml").read_text(encoding="utf-8") == before


def _load_example(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paths: bool = True) -> Any:
    """The example server on copies, so the ledger it opens is not written into the source tree."""
    for name in ("server.py", "ritvo.yaml"):
        shutil.copy(EXAMPLE / name, tmp_path / name)
    if paths:
        monkeypatch.setenv("RITVO_INTERVIEW_ANSWERS", str(EXAMPLE / "answers.yaml"))
        monkeypatch.setenv("RITVO_INTERVIEW_PROPOSALS", str(tmp_path / "proposals"))
    monkeypatch.setenv("RITVO_CONFIG", str(tmp_path / "ritvo.yaml"))
    spec = importlib.util.spec_from_file_location("interview_example", tmp_path / "server.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_server_offers_two_tools_that_take_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load_example(tmp_path, monkeypatch)
    try:
        tools = {tool.name: tool for tool in asyncio.run(module.server.list_tools())}
    finally:
        module.protection.remove()
    assert set(tools) == {"interview.open_questions", "interview.record_answer"}
    assert set(tools["interview.open_questions"].input_schema["properties"]) == set()
    assert set(tools["interview.record_answer"].input_schema["properties"]) == {
        "question_id",
        "reply",
    }


def test_the_server_names_both_variables_when_they_are_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RITVO_INTERVIEW_ANSWERS", raising=False)
    monkeypatch.delenv("RITVO_INTERVIEW_PROPOSALS", raising=False)
    with pytest.raises(SystemExit, match=r"RITVO_INTERVIEW_ANSWERS.*RITVO_INTERVIEW_PROPOSALS"):
        _load_example(tmp_path, monkeypatch, paths=False)


# Enforced: the registered agent can use the tools, another agent cannot


HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2026-07-28",
    "Mcp-Method": "tools/call",
}
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def _enforced(tmp_path: Path) -> tuple[Stack, Proposals, Any, MCPServer]:
    def edit(data: dict[str, Any]) -> None:
        data["mode"] = "enforce"
        for agent in data["agents"]:
            agent["owner"] = agent["owner"] or "dan"
        data["agents"].append(
            {"id": "acme.interviewer", "owner": "dan", "owner_team": "governance"}
        )
        data["tools"] += [
            {"id": "interview.open_questions", "tier": "low"},
            {"id": "interview.record_answer", "tier": "low"},
        ]
        data["bindings"] += [
            {"agent": "acme.interviewer", "tool": "interview.open_questions", "decision": "allow"},
            {"agent": "acme.interviewer", "tool": "interview.record_answer", "decision": "allow"},
        ]

    stack = make_stack(tmp_path, edit=edit)
    config_path = write_enforcement_files(stack, tmp_path)
    interview, _, _ = _proposals(tmp_path)
    server = MCPServer(
        "interview",
        token_verifier=token_verifier(config_path, stack.secrets),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(ISS),
            resource_server_url=AnyHttpUrl("http://localhost:8000/mcp"),
            validate_token_resource=False,
        ),
    )
    server.tool(name="interview.open_questions")(interview.open_questions)
    server.tool(name="interview.record_answer")(interview.record_answer)
    protection = protect(server, config_path, secrets=stack.secrets)
    return stack, interview, protection, server


def _call(server: MCPServer, token: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments, "_meta": META},
    }
    with TestClient(server.streamable_http_app(), base_url="http://localhost:8000") as client:
        response = client.post(
            "/mcp",
            json=body,
            headers={**HEADERS, "Mcp-Name": tool, "Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()["result"]
    return result


def test_enforced_the_registered_agent_records_and_another_agent_is_refused(
    tmp_path: Path,
) -> None:
    stack, _, protection, server = _enforced(tmp_path)
    target = tmp_path / "proposals" / "answers.interview.yaml"
    try:
        other = stack.idp.mint(act={"sub": "acme.research"})
        refused = _call(
            server,
            other,
            "interview.record_answer",
            {"question_id": "agents.owner", "reply": "some"},
        )
        assert refused["isError"] is True and not target.exists()
        mine = stack.idp.mint(act={"sub": "acme.interviewer"})
        listed = _call(server, mine, "interview.open_questions", {})
        assert listed["isError"] is False
        done = _call(
            server,
            mine,
            "interview.record_answer",
            {"question_id": "agents.owner", "reply": "some"},
        )
        assert done["isError"] is False
        assert load_answers(target, allow_draft=True).answers["agents.owner"] == "some"
        entries = [entry.entry for entry in protection.runtime.ledger.entries()]
        decisions = [(e.tool, e.decision) for e in entries if e.type == "decision"]
        assert decisions == [
            ("interview.record_answer", "deny"),
            ("interview.open_questions", "allow"),
            ("interview.record_answer", "allow"),
        ]
        assert protection.runtime.ledger.verify().ok
    finally:
        protection.remove()


def test_the_open_questions_are_those_with_no_answer(tmp_path: Path) -> None:
    interview, _, _ = _proposals(tmp_path)
    open_ids = [item["id"] for item in interview.open_questions()]
    assert "record.decisions" not in open_ids and len(open_ids) == 16
    first = interview.open_questions()[0]
    assert first["options"] == ["none", "partial", "complete", "unknown"]


def test_an_answer_is_asserted_and_the_draft_and_other_answers_are_carried(
    tmp_path: Path,
) -> None:
    interview, answers, target = _proposals(tmp_path)
    assert interview.record_answer("agents.owner", "some") == {
        "recorded": "agents.owner",
        "basis": "asserted",
        "still_open": 15,
    }
    interview.record_answer("approval.self", "unknown")
    text = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert text["draft"] is True and text["organisation"] == "Example Logistics Ltd"
    assert text["answers"]["record.decisions"] == "partly"
    assert text["basis"]["record.decisions"]["source"] == "observed"
    assert text["basis"]["agents.owner"] == {"source": "asserted"}
    assert text["answers"]["approval.self"] == "unknown"
    assert answers.read_text(encoding="utf-8") == DRAFT
    assert "agents.owner" not in [item["id"] for item in interview.open_questions()]


@pytest.mark.parametrize(
    ("question", "reply", "message"),
    [
        ("record.decisions", "yes", "already has an answer"),
        ("agents.owner", "everyone", "answer with one of"),
        ("agents.owner", "", "answer with one of"),
        ("not.a.question", "some", "is not a question"),
        ("../../ritvo.yaml", "some", "is not a question"),
    ],
)
def test_a_reply_that_is_refused_writes_nothing(
    tmp_path: Path, question: str, reply: str, message: str
) -> None:
    interview, _, target = _proposals(tmp_path)
    with pytest.raises(ReviewError, match=message):
        interview.record_answer(question, reply)
    assert not target.exists() and [p.name for p in tmp_path.rglob("*.yaml")] == ["answers.yaml"]


def test_an_observed_answer_is_never_overwritten(tmp_path: Path) -> None:
    interview, _, target = _proposals(tmp_path)
    interview.record_answer("agents.owner", "some")
    with pytest.raises(ReviewError, match="already has an answer"):
        interview.record_answer("record.decisions", "no")
    assert load_answers(target, allow_draft=True).answers["record.decisions"] == "partly"


def test_an_old_or_missing_input_stops_it_at_start(tmp_path: Path) -> None:
    old = tmp_path / "old.yaml"
    old.write_text("answers:\n  agents.owner: some\n", encoding="utf-8")
    with pytest.raises(ReviewError, match="review_version"):
        Proposals(old, tmp_path / "proposals")
    with pytest.raises(ReviewError, match=r"cannot read missing\.yaml"):
        Proposals(tmp_path / "missing.yaml", tmp_path / "proposals")


def test_the_assistant_can_pass_only_a_question_and_a_reply() -> None:
    assert list(inspect.signature(Proposals.record_answer).parameters) == [
        "self",
        "question_id",
        "reply",
    ]
    assert list(inspect.signature(Proposals.open_questions).parameters) == ["self"]


def test_the_plain_command_line_does_not_load_the_mcp_package() -> None:
    code = (
        "import sys, ritvo.cli.main, ritvo.diagnostic.review.interview; "
        "sys.exit(any(m == 'mcp' or m.startswith('mcp.') for m in sys.modules))"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603
