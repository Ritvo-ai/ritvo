import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import Stack
from typer.testing import CliRunner

from ritvo.cli.main import app
from ritvo.diagnostic.review.draft import ledger_answers
from ritvo.diagnostic.review.scoring import ReviewError, load_answers
from ritvo.enforcement.evaluate import ledger_event
from ritvo.ledger.store import Ledger

runner = CliRunner()


def _inventory(tmp_path: Path) -> Path:
    from test_review_draft import _data, _inventory_file

    return _inventory_file(tmp_path, _data([], []))


def _ledger(stack: Stack, tmp_path: Path, mode: str = "observe", calls: int = 3) -> Path:
    path = tmp_path / "observed.db"
    ledger = Ledger(path)
    evaluator = stack.evaluator(mode)
    for n in range(calls):
        attended = n % 2 == 0
        claims: dict[str, Any] = {} if attended else {"sub": "acme.research", "act": None}
        result = evaluator.evaluate(
            stack.idp.mint(**claims), "broker.order", "tools/call", {"order_value": n}
        )
        ledger.append(
            ledger_event(
                result, "broker.order", "tools/call", "mcp", f"evt-{n}", "2026-11-23T10:00:00Z"
            )
        )
    ledger.close()
    return path


def test_the_ledger_gives_the_questions_it_can(stack: Stack, tmp_path: Path) -> None:
    answers = {a.question: a for a in ledger_answers([_ledger(stack, tmp_path)])}
    assert set(answers) == {
        "record.decisions",
        "record.identity",
        "agents.new_tools",
        "approval.self",
        "escalation.waiting",
    }
    assert answers["record.identity"].answer == "both"
    assert answers["record.decisions"].answer == "partly"  # never yes
    assert "3 observed decisions: 2 attended, 1 unattended" in answers["record.identity"].note
    assert (
        "3 decisions recorded, 3 that enforce mode would not have allowed"
        in answers["record.decisions"].note
    )
    assert all(a.source == "observed" for a in answers.values())
    assert answers["record.identity"].evidence.startswith("observed.db sha256:")


def test_no_observed_decisions_is_unknown(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    Ledger(path).close()
    assert {a.answer for a in ledger_answers([path])} == {"unknown"}


def test_a_policy_change_alone_is_not_a_decision(stack: Stack, tmp_path: Path) -> None:
    from ritvo.ledger.event import LedgerEvent

    path = tmp_path / "l.db"
    ledger = Ledger(path)
    ledger.append(
        LedgerEvent(
            event_id="a-1", timestamp="2026-11-23T10:00:00Z", type="policy_change", policy_version=1
        )
    )
    ledger.close()
    assert {a.answer for a in ledger_answers([path])} == {"unknown"}


def test_a_ledger_that_does_not_verify_stops_the_draft(stack: Stack, tmp_path: Path) -> None:
    path = _ledger(stack, tmp_path)
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("DROP TRIGGER ledger_no_update")
    db.execute(
        "UPDATE ledger SET entry = replace(entry, 'broker.order', 'broker.quote') WHERE seq = 2"
    )
    db.close()
    with pytest.raises(ReviewError, match="does not verify"):
        ledger_answers([path])
    result = runner.invoke(
        app, ["review", "--draft", str(_inventory(tmp_path)), "--ledger", str(path)]
    )
    assert result.exit_code == 1 and not (tmp_path / "answers.draft.yaml").exists()


def test_the_command_drafts_them_as_observed(stack: Stack, tmp_path: Path) -> None:
    ledger = _ledger(stack, tmp_path)
    inventory = _inventory(tmp_path)
    result = runner.invoke(app, ["review", "--draft", str(inventory), "--ledger", str(ledger)])
    assert result.exit_code == 0, result.output
    assert "record.identity" in result.output and "record.decisions" in result.output
    parsed = yaml.safe_load((tmp_path / "answers.draft.yaml").read_text(encoding="utf-8"))
    assert parsed["answers"]["record.identity"] == "both"
    basis = parsed["basis"]["record.identity"]
    assert (
        basis["source"] == "observed"
        and "observed.db sha256:" in basis["evidence"]
        and "question sha256:" in basis["evidence"]
    )
    assert str(tmp_path) not in basis["evidence"]
    assert "agents.inventory" in parsed["answers"]
    # the draft is a proposal: a person removes the draft line before it is scored
    confirmed = tmp_path / "answers.yaml"
    confirmed.write_text(
        (tmp_path / "answers.draft.yaml").read_text().replace("draft: true\n", ""), encoding="utf-8"
    )
    assert load_answers(confirmed).basis["record.identity"].source == "observed"


def test_the_ledger_is_only_read(stack: Stack, tmp_path: Path) -> None:
    ledger = _ledger(stack, tmp_path)
    before = ledger.read_bytes()
    runner.invoke(app, ["review", "--draft", str(_inventory(tmp_path)), "--ledger", str(ledger)])
    assert ledger.read_bytes() == before


def test_a_ledger_answer_is_carried_only_if_unchanged(stack: Stack, tmp_path: Path) -> None:
    first = tmp_path / "one"
    first.mkdir()
    ledger = _ledger(stack, first)
    inventory = _inventory(first)
    assert (
        runner.invoke(app, ["review", "--draft", str(inventory), "--ledger", str(ledger)]).exit_code
        == 0
    )
    previous = first / "answers.draft.yaml"
    again = runner.invoke(
        app,
        [
            "review",
            "--draft",
            str(inventory),
            "--ledger",
            str(ledger),
            "--previous",
            str(previous),
            "--out",
            str(first / "again.yaml"),
        ],
    )
    assert again.exit_code == 0, again.output
    assert ["record.identity", "both", "carried"] in [
        line.split() for line in again.output.splitlines()
    ]
    more = Ledger(ledger)
    more_stack_result = stack.evaluator("observe").evaluate(
        stack.idp.mint(), "broker.order", "tools/call", {}
    )
    more.append(
        ledger_event(
            more_stack_result,
            "broker.order",
            "tools/call",
            "mcp",
            "evt-new",
            "2026-11-23T11:00:00Z",
        )
    )
    more.close()
    changed = runner.invoke(
        app,
        [
            "review",
            "--draft",
            str(inventory),
            "--ledger",
            str(ledger),
            "--previous",
            str(previous),
            "--out",
            str(first / "changed.yaml"),
        ],
    )
    assert ["record.decisions", "partly", "changed"] in [
        line.split()[:3] for line in changed.output.splitlines()
    ]


def test_ledger_needs_draft(tmp_path: Path) -> None:
    path = tmp_path / "l.db"
    Ledger(path).close()
    assert runner.invoke(app, ["review", str(path), "--ledger", str(path)]).exit_code == 1


# The ask path and new tools (docs/SPEC.md section 8.3)

FP = "sha256:" + "a" * 64
LATER = "sha256:" + "b" * 64


def _ask_ledger(stack: Stack, tmp_path: Path, steps: list[dict[str, Any]]) -> Path:
    """A decision service's ledger written by hand: each step is the fields of one entry."""
    from ritvo.ledger.event import LedgerEvent

    principal = (
        stack.evaluator("enforce")
        .evaluate(stack.idp.mint(), "broker.order", "tools/call", {"order_value": 1})
        .principal
    )
    path = tmp_path / "service.db"
    ledger = Ledger(path)
    for n, step in enumerate(steps):
        fields = {"timestamp": "2026-12-17T10:00:00Z", "principal": principal, **step}
        ledger.append(LedgerEvent(event_id=f"evt-{n}", **fields))
    ledger.close()
    return path


def _answers(*paths: Path) -> dict[str, Any]:
    return {a.question: a for a in ledger_answers(list(paths))}


ASK = {"type": "escalation", "decision": "ask", "parameter_fingerprint": FP}
APPROVED = {"type": "resolution", "decision": "approved", "parameter_fingerprint": FP}
RAN = {"type": "resolution", "outcome": "success", "parameter_fingerprint": FP}


def test_no_asks_is_unknown_for_the_ask_path_questions(stack: Stack, tmp_path: Path) -> None:
    answers = _answers(_ledger(stack, tmp_path))
    assert answers["approval.self"].answer == answers["escalation.waiting"].answer == "unknown"
    assert "No asks in the ledgers given" in answers["approval.self"].note


@pytest.mark.parametrize("code", ["owner_of_agent", "requester"])
def test_a_refusal_for_the_owner_or_the_requester_is_prevented(
    stack: Stack, tmp_path: Path, code: str
) -> None:
    refusal = {"type": "resolution", "approver": "dan", "outcome": f"refused:{code}"}
    path = _ask_ledger(stack, tmp_path, [ASK, refusal])
    assert _answers(path)["approval.self"].answer == "prevented"


def test_approvals_alone_never_show_prevention_and_the_note_counts_owner_approvals(
    stack: Stack, tmp_path: Path
) -> None:
    principal = (
        stack.evaluator("enforce")
        .evaluate(stack.idp.mint(), "broker.order", "tools/call", {})
        .principal
    )
    assert principal is not None
    owner = principal.owner
    path = _ask_ledger(stack, tmp_path, [ASK, {**APPROVED, "approver": owner}])
    answer = _answers(path)["approval.self"]
    assert answer.answer == "unknown"  # not_prevented and yes are never drafted
    assert (
        "1 of them by the agent's owner or by an approver whose ID is the requester's"
        in answer.note
    )
    assert "holds no risk tier" in answer.note


def test_a_held_ask_is_held_no_rule_and_never_a_rule_by_risk(stack: Stack, tmp_path: Path) -> None:
    path = _ask_ledger(stack, tmp_path, [ASK, {**APPROVED, "approver": "dana"}, RAN])
    waiting = _answers(path)["escalation.waiting"]
    assert waiting.answer == "held_no_rule"
    assert "1 asks were recorded; 0 ran before a decision" in waiting.note


def test_an_ask_that_ran_before_it_was_decided_proceeds(stack: Stack, tmp_path: Path) -> None:
    path = _ask_ledger(stack, tmp_path, [ASK, RAN, {**APPROVED, "approver": "dana"}])
    assert _answers(path)["escalation.waiting"].answer == "proceeds"
    other = tmp_path / "never"
    other.mkdir()
    ran_unapproved = _ask_ledger(stack, other, [ASK, RAN])
    assert _answers(ran_unapproved)["escalation.waiting"].answer == "proceeds"


def test_a_run_for_another_request_does_not_count(stack: Stack, tmp_path: Path) -> None:
    path = _ask_ledger(stack, tmp_path, [ASK, {**RAN, "parameter_fingerprint": LATER}])
    assert _answers(path)["escalation.waiting"].answer == "held_no_rule"


def test_unknown_tools_are_automatic_if_one_ran_and_needs_decision_if_all_were_refused(
    stack: Stack, tmp_path: Path
) -> None:
    ran = tmp_path / "observe"
    ran.mkdir()
    observed = _answers(_unknown_tool_ledger(stack, ran, "observe"))["agents.new_tools"]
    assert observed.answer == "automatic" and "1 ran, 0 were refused" in observed.note
    refused = tmp_path / "enforce"
    refused.mkdir()
    enforced = _answers(_unknown_tool_ledger(stack, refused, "enforce"))["agents.new_tools"]
    assert enforced.answer == "needs_decision" and "0 ran, 1 were refused" in enforced.note
    assert "not that a named role decides" in enforced.note
    assert _answers(_ledger(stack, tmp_path))["agents.new_tools"].answer == "unknown"


def _unknown_tool_ledger(stack: Stack, tmp_path: Path, mode: str) -> Path:
    path = tmp_path / "observed.db"
    ledger = Ledger(path)
    result = stack.evaluator(mode).evaluate(stack.idp.mint(), "not.a.tool", "tools/call", {})
    ledger.append(
        ledger_event(result, "not.a.tool", "tools/call", "mcp", "evt-1", "2026-12-17T10:00:00Z")
    )
    ledger.close()
    return path


def test_two_ledgers_are_read_together_and_both_are_named_in_the_evidence(
    stack: Stack, tmp_path: Path
) -> None:
    middleware = _ledger(stack, tmp_path)
    other = tmp_path / "svc"
    other.mkdir()
    service = _ask_ledger(stack, other, [ASK])
    answers = _answers(middleware, service)
    assert answers["record.identity"].answer == "both"
    assert answers["escalation.waiting"].answer == "held_no_rule"
    evidence = answers["escalation.waiting"].evidence
    assert "observed.db sha256:" in evidence and "; service.db sha256:" in evidence


def test_the_same_ledger_twice_is_refused_and_each_ledger_must_verify(
    stack: Stack, tmp_path: Path
) -> None:
    path = _ledger(stack, tmp_path)
    with pytest.raises(ReviewError, match="twice"):
        ledger_answers([path, path])
    result = runner.invoke(
        app,
        [
            "review",
            "--draft",
            str(_inventory(tmp_path)),
            "--ledger",
            str(path),
            "--ledger",
            str(path),
        ],
    )
    assert result.exit_code == 1 and "twice" in result.output
    assert not (tmp_path / "answers.draft.yaml").exists()


def test_the_command_takes_both_ledgers(stack: Stack, tmp_path: Path) -> None:
    middleware = _ledger(stack, tmp_path)
    other = tmp_path / "svc"
    other.mkdir()
    service = _ask_ledger(stack, other, [ASK])
    result = runner.invoke(
        app,
        [
            "review",
            "--draft",
            str(_inventory(tmp_path)),
            "--ledger",
            str(middleware),
            "--ledger",
            str(service),
        ],
    )
    assert result.exit_code == 0, result.output
    parsed = yaml.safe_load((tmp_path / "answers.draft.yaml").read_text(encoding="utf-8"))
    assert parsed["answers"]["escalation.waiting"] == "held_no_rule"
    assert parsed["basis"]["escalation.waiting"]["source"] == "observed"
    assert "questions are left to a person" in result.output
