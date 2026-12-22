"""Ask the questions an answers file leaves open (docs/SPEC.md sections 8.6 and 8.6.1)."""

import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from ritvo.diagnostic.review.answers_file import render_answers
from ritvo.diagnostic.review.questions import QUESTIONS, UNKNOWN, Question
from ritvo.diagnostic.review.scoring import (
    OLD_REVIEW_VERSION,
    Answers,
    Basis,
    ReviewError,
    load_answers,
)


def _load(path: Path) -> Answers:
    current = load_answers(path, allow_draft=True)
    if current.version == OLD_REVIEW_VERSION:
        raise ReviewError(
            f"{path.name} is review_version {OLD_REVIEW_VERSION}; "
            "run ritvo review on it and write review_version 1 first"
        )
    return current


def _open_questions(current: Answers) -> list[Question]:
    return [question for question in QUESTIONS if question.id not in current.answers]


def _record(current: Answers, question: Question, reply: str) -> Answers:
    """Record one reply as asserted with no evidence: a person said so."""
    return replace(
        current,
        answers={**current.answers, question.id: reply},
        basis={**current.basis, question.id: Basis(source="asserted", evidence=None)},
    )


def _text(current: Answers) -> str:
    return render_answers(
        current.organisation,
        dict(current.answers),
        dict(current.basis),
        dict(current.notes),
        current.draft,
    )


def interview(path: Path, ask: Callable[[Question], str]) -> tuple[str, int] | None:
    """Return the new file's text and how many answers were recorded, or None if nothing is open.

    `ask` returns an option ID, `unknown`, or an empty string to leave the question open. Every
    answer is recorded as asserted with no evidence: a person said so.
    """
    start = _load(path)
    open_questions = _open_questions(start)
    if not open_questions:
        return None
    current = start
    for question in open_questions:
        reply = ask(question)
        if reply:
            current = _record(current, question, reply)
    return _text(current), len(current.answers) - len(start.answers)


def valid_reply(question: Question, reply: str) -> str | None:
    """None when the reply is acceptable, otherwise the problem."""
    if reply == "" or reply == UNKNOWN or reply in question.options:
        return None
    choices = ", ".join([*question.options, UNKNOWN])
    return f"answer with one of: {choices}, or press enter to leave it open"


class Proposals:
    """The interview as an assistant drives it, one answer at a time (docs/SPEC.md section 8.6.1).

    The operator fixes the answers file and the proposals folder when this is made. What an
    assistant can pass is a question ID and a reply, never a path, so the only file written is
    `<name>.interview.yaml` inside the proposals folder. The input is never written.
    """

    def __init__(self, answers: Path, proposals: Path) -> None:
        self._input = answers
        self._target = proposals / f"{answers.stem}.interview.yaml"
        self._lock = threading.Lock()
        self._current()  # an unreadable input stops the server at start-up

    def _current(self) -> Answers:
        source = self._target if self._target.exists() else self._input
        try:
            return _load(source)
        except OSError:
            raise ReviewError(f"cannot read {source.name}") from None

    def open_questions(self) -> list[dict[str, object]]:
        with self._lock:
            return [
                {
                    "id": question.id,
                    "question": question.text,
                    "options": list(question.options),
                }
                for question in _open_questions(self._current())
            ]

    def record_answer(self, question_id: str, reply: str) -> dict[str, object]:
        """Record one answer as asserted. Refuses a question that is unknown or already answered."""
        with self._lock:
            current = self._current()
            question = next((q for q in QUESTIONS if q.id == question_id), None)
            if question is None:
                raise ReviewError(f"{question_id} is not a question of the gap review")
            if question_id in current.answers:
                raise ReviewError(f"{question_id} already has an answer; it is not changed")
            if reply not in question.options:
                raise ReviewError(f"answer with one of: {', '.join(question.options)}")
            current = _record(current, question, reply)
            self._target.parent.mkdir(parents=True, exist_ok=True)
            self._target.write_text(_text(current), encoding="utf-8", newline="\n")
            return {
                "recorded": question_id,
                "basis": "asserted",
                "still_open": len(_open_questions(current)),
            }
