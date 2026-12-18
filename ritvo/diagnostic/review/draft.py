"""Draft an answers file from an inventory (docs/SPEC.md section 8.3)."""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ritvo.diagnostic.review.answers_file import render_answers
from ritvo.diagnostic.review.scoring import (
    OLD_REVIEW_VERSION,
    Answers,
    Basis,
    ReviewError,
    load_answers,
)
from ritvo.inspector.inventory import Inventory, load_inventory
from ritvo.ledger.store import Entry, Ledger

UNKNOWN = "unknown"
NO_ASKS = "No asks in the ledgers given; add the decision service's ledger with a second --ledger."
_DIGEST = re.compile(r"question sha256:([0-9a-f]{64})$")


@dataclass(frozen=True)
class DraftedAnswer:
    question: str
    answer: str
    note: str
    digest: str
    source: str = "derived"
    evidence: str = ""


@dataclass(frozen=True)
class DraftLine:
    """One of the three questions as it is in the draft file."""

    question: str
    answer: str
    status: str  # new, carried or changed
    previous: str | None


@dataclass(frozen=True)
class Draft:
    text: str
    lines: tuple[DraftLine, ...]
    other_carried: int


def _digest(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def draft_answers(inventory: Inventory) -> tuple[DraftedAnswer, ...]:
    """The three questions an inventory can answer. Every other question is left to a person."""
    agents = inventory.agents
    total = len(agents)

    inventory_answer = UNKNOWN if total == 0 else "partial"
    inventory_note = (
        "No agents found; this does not show there are none."
        if total == 0
        else f"{total} agents found; whether any were missed is not known."
    )

    owned = sum(1 for agent in agents if agent.owner is not None)
    owner_answer = "all" if total and owned == total else UNKNOWN
    owner_note = (
        "No agents found." if total == 0 else f"{owned} of {total} agents have an owner recorded."
    )

    reached = {agent_id for tool in inventory.tools for agent_id in tool.reached_by}
    with_reach = sum(1 for agent in agents if agent.id in reached)
    if total and with_reach == total:
        reach_answer = "all"
    elif with_reach:
        reach_answer = "some"
    else:
        reach_answer = UNKNOWN
    high = sum(1 for tool in inventory.tools if tool.proposed_tier == "high")
    reach_note = (
        "No agents found."
        if total == 0
        else f"{with_reach} of {total} agents reach a tool found by the scan; "
        f"{high} tools have a proposed high tier."
    )

    agent_ids = sorted(agent.id for agent in agents)
    return (
        DraftedAnswer("agents.inventory", inventory_answer, inventory_note, _digest(agent_ids)),
        DraftedAnswer(
            "agents.owner",
            owner_answer,
            owner_note,
            _digest(sorted([agent.id, agent.owner] for agent in agents)),
        ),
        DraftedAnswer(
            "agents.reach",
            reach_answer,
            reach_note,
            _digest(
                {
                    "agents": agent_ids,
                    "tools": sorted(
                        [tool.id, tool.proposed_tier, sorted(tool.reached_by)]
                        for tool in inventory.tools
                    ),
                }
            ),
        ),
    )


def _read_ledger(ledger_path: Path) -> tuple[list[Entry], str]:
    """The entries of a ledger that verifies, and the hash of its last entry. It is only read."""
    if not ledger_path.is_file():
        raise ReviewError(f"{ledger_path.name} does not exist")
    ledger = Ledger(ledger_path)
    try:
        verified = ledger.verify()
        if not verified.ok:
            raise ReviewError(
                f"{ledger_path.name} does not verify (entry {verified.seq}: {verified.problem}); "
                "nothing was written"
            )
        entries = ledger.entries()
    finally:
        ledger.close()
    return entries, entries[-1].entry.hash if entries else "0" * 64


def _ask_path(entries: list[Entry]) -> dict[str, int]:
    """Counts from one ledger of what happened to asks (docs/SPEC.md section 8.3).

    Only a ledger that records asks gives any: the decision service's. Another ledger may hold
    an approval or a run for the same request, and counting it too would count it twice.
    """
    asked = {
        e.entry.parameter_fingerprint
        for e in entries
        if e.entry.type == "escalation" and e.entry.decision == "ask" and e.entry.outcome is None
    }
    if not asked:
        return {"asked": 0, "approvals": 0, "ran_first": 0, "refused_self": 0, "by_owner": 0}
    approved: dict[str | None, int] = {}
    for e in entries:
        if e.entry.type == "resolution" and e.entry.decision == "approved":
            fingerprint = e.entry.parameter_fingerprint
            approved[fingerprint] = min(e.seq, approved.get(fingerprint, e.seq))
    ran: dict[str | None, int] = {}
    for e in entries:
        used = (e.entry.type == "resolution" and e.entry.outcome in ("success", "error")) or (
            e.entry.type == "grant" and e.entry.outcome == "accepted"
        )
        if used and e.entry.parameter_fingerprint in asked:
            fingerprint = e.entry.parameter_fingerprint
            ran[fingerprint] = min(e.seq, ran.get(fingerprint, e.seq))
    by_owner = 0
    for e in entries:
        principal = e.entry.principal
        if e.entry.type == "resolution" and e.entry.decision == "approved" and principal:
            person = e.entry.approver
            if person is not None and (
                person == principal.owner or (principal.subject and person == principal.subject.id)
            ):
                by_owner += 1
    return {
        "asked": len(asked),
        "approvals": sum(
            1 for e in entries if e.entry.type == "resolution" and e.entry.decision == "approved"
        ),
        "ran_first": sum(1 for fp, seq in ran.items() if seq < approved.get(fp, seq + 1)),
        "refused_self": sum(
            1
            for e in entries
            if e.entry.type == "resolution"
            and e.entry.outcome in ("refused:owner_of_agent", "refused:requester")
        ),
        "by_owner": by_owner,
    }


def ledger_answers(ledger_paths: Sequence[Path]) -> tuple[DraftedAnswer, ...]:
    """The Observe questions the ledgers can answer (docs/SPEC.md section 8.3). They are only read.

    A middleware ledger holds the decisions; the decision service's ledger holds the asks.
    """
    if len({path.resolve() for path in ledger_paths}) != len(ledger_paths):
        raise ReviewError("the same ledger was given twice")
    read = [_read_ledger(path) for path in ledger_paths]
    entries = [e for found, _ in read for e in found]
    prefix = "; ".join(
        f"{path.name} sha256:{found[1]}" for path, found in zip(ledger_paths, read, strict=True)
    )
    observed = [
        e.entry
        for e in entries
        if e.entry.type == "decision" and e.entry.principal and e.entry.mode
    ]
    attended = sum(1 for e in observed if e.principal and e.principal.mode == "attended")
    unattended = len(observed) - attended
    asking = sum(1 for e in observed if e.would_decide in ("ask", "deny"))
    facts = {
        "n": len(observed),
        "attended": attended,
        "unattended": unattended,
        "ask_or_deny": asking,
    }
    digest = _digest(facts)
    if not observed:
        identity, decisions = UNKNOWN, UNKNOWN
        identity_note = decisions_note = "No decisions were observed."
    else:
        whole = all(
            e.principal
            and e.principal.actor.id
            and (e.principal.mode == "unattended" or e.principal.subject)
            for e in observed
        )
        identity = "both" if whole else "no"
        identity_note = (
            f"{len(observed)} observed decisions: {attended} attended, {unattended} unattended."
        )
        decisions = "partly"
        decisions_note = (
            f"{len(observed)} decisions recorded, {asking} that enforce mode would not have "
            "allowed; refused tokens and approvals are not in this record yet."
        )

    unknown_calls = [e for e in observed if "unknown_tool" in e.flags]
    ran = sum(1 for e in unknown_calls if e.decision == "allow")
    refused = len(unknown_calls) - ran
    new_facts = {"ran": ran, "refused": refused}
    if not unknown_calls:
        new_tools = UNKNOWN
        new_tools_note = "No call to a tool the bundle does not know was observed."
    else:
        new_tools = "automatic" if ran else "needs_decision"
        new_tools_note = (
            f"{len(unknown_calls)} calls to a tool the bundle does not know: {ran} ran, "
            f"{refused} were refused. A refusal shows the tool could not be used, not that a "
            "named role decides."
        )

    ask_path = {
        "asked": 0,
        "approvals": 0,
        "ran_first": 0,
        "refused_self": 0,
        "by_owner": 0,
    }
    for found, _ in read:
        for key, count in _ask_path(found).items():
            ask_path[key] += count
    self_answer = "prevented" if ask_path["refused_self"] else UNKNOWN
    self_note = (
        f"{ask_path['refused_self']} approvals were refused because the approver owned the agent "
        f"or made the request; {ask_path['approvals']} approvals were recorded, "
        f"{ask_path['by_owner']} of them by the agent's owner or by an approver whose ID is the "
        "requester's. The ledger holds no risk tier, so those may be low tier, which is allowed."
        if ask_path["asked"] or ask_path["approvals"] or ask_path["refused_self"]
        else NO_ASKS
    )
    if ask_path["ran_first"]:
        waiting = "proceeds"
    elif ask_path["asked"]:
        waiting = "held_no_rule"
    else:
        waiting = UNKNOWN
    waiting_note = (
        f"{ask_path['asked']} asks were recorded; {ask_path['ran_first']} ran before a decision. "
        "The ledger does not show whether a rule by risk tier was set."
        if ask_path["asked"]
        else NO_ASKS
    )
    return (
        DraftedAnswer("record.decisions", decisions, decisions_note, digest, "observed", prefix),
        DraftedAnswer("record.identity", identity, identity_note, digest, "observed", prefix),
        DraftedAnswer(
            "agents.new_tools", new_tools, new_tools_note, _digest(new_facts), "observed", prefix
        ),
        DraftedAnswer(
            "approval.self", self_answer, self_note, _digest(ask_path), "observed", prefix
        ),
        DraftedAnswer(
            "escalation.waiting", waiting, waiting_note, _digest(ask_path), "observed", prefix
        ),
    )


def _previous_digest(basis: Basis) -> str | None:
    match = _DIGEST.search(basis.evidence or "")
    return match.group(1) if match else None


def draft_from_file(
    inventory_path: Path, previous_path: Path | None = None, ledger_paths: Sequence[Path] = ()
) -> Draft:
    """Read an inventory, and a previous answers file if given, and draft the answers file."""
    drafted = draft_answers(load_inventory(inventory_path))
    if ledger_paths:
        drafted = (*drafted, *ledger_answers(ledger_paths))
    previous: Answers | None = None
    if previous_path is not None:
        previous = load_answers(previous_path, allow_draft=True)
        if previous.version == OLD_REVIEW_VERSION:
            raise ReviewError(
                f"{previous_path.name} is review_version {OLD_REVIEW_VERSION}; "
                "run ritvo review on it and write review_version 1 first"
            )
    file_digest = hashlib.sha256(inventory_path.read_bytes()).hexdigest()

    answers: dict[str, str] = dict(previous.answers) if previous else {}
    basis: dict[str, Basis] = dict(previous.basis) if previous else {}
    notes: dict[str, str] = dict(previous.notes) if previous else {}
    lines = []
    for item in drafted:
        before = answers.get(item.question)
        before_basis = basis.get(item.question)
        if before is not None:
            settled = (
                before_basis is None
                or before_basis.source not in ("derived", "observed")
                or _previous_digest(before_basis) == item.digest
            )
            if settled:
                lines.append(DraftLine(item.question, before, "carried", None))
                continue
        prefix = item.evidence or f"{inventory_path.name} sha256:{file_digest}"
        evidence = f"{prefix} question sha256:{item.digest}"
        answers[item.question] = item.answer
        basis[item.question] = Basis(source=item.source, evidence=evidence)  # type: ignore[arg-type]
        notes[item.question] = item.note
        lines.append(
            DraftLine(item.question, item.answer, "new" if before is None else "changed", before)
        )
    asked = {item.question for item in drafted}
    other = sum(1 for qid in (previous.answers if previous else {}) if qid not in asked)
    text = render_answers(
        previous.organisation if previous else None, answers, basis, notes, draft=True
    )
    return Draft(text=text, lines=tuple(lines), other_carried=other)
