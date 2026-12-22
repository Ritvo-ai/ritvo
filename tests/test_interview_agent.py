import asyncio
import importlib.util
import inspect
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ritvo.config.load import load_config
from ritvo.demo.runner import run_demo
from ritvo.diagnostic.review.interview import Proposals
from ritvo.diagnostic.review.scoring import ReviewError, load_answers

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


def test_the_server_offers_two_tools_that_take_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RITVO_INTERVIEW_ANSWERS", str(EXAMPLE / "answers.yaml"))
    monkeypatch.setenv("RITVO_INTERVIEW_PROPOSALS", str(tmp_path / "proposals"))
    monkeypatch.setenv("RITVO_CONFIG", str(EXAMPLE / "ritvo.yaml"))
    spec = importlib.util.spec_from_file_location("interview_example", EXAMPLE / "server.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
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
