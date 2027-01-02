"""Run a demo folder: the observe pass, then any ask to resolve (docs/SPEC.md section 6.6).

Everything here is throwaway: the identity provider's key, the signing key and the tokens are made
for one run in a temporary folder and nothing in it is a credential.
"""

import logging
import os
import shutil
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml
from starlette.testclient import TestClient

from ritvo.cli.onboarding import apply_config
from ritvo.config.load import load_config
from ritvo.demo.common import DemoError as DemoError
from ritvo.demo.common import call_tool, load_server, make_workspace, token_for
from ritvo.demo.resolve import Resolve, ResolveResult, read_resolve, run_resolve
from ritvo.diagnostic.review.draft import ledger_answers
from ritvo.enforcement.runtime import ENV_FILE_VARIABLE


@dataclass(frozen=True)
class CallOutcome:
    agent: str
    user: str | None
    tool: str
    passed: bool | None  # None when the SDK refused the token before the middleware saw it
    would_decide: str | None
    reason: str | None


@dataclass(frozen=True)
class DemoResult:
    outcomes: list[CallOutcome]
    entries: int
    decisions: int
    verified: bool
    answers: list[tuple[str, str, str]]
    workspace: Path | None
    resolved: ResolveResult | None = None


def _read_calls(folder: Path) -> tuple[list[dict[str, Any]], Resolve | None]:
    try:
        data = yaml.safe_load((folder / "calls.yaml").read_text(encoding="utf-8"))
        calls = data["calls"]
        if not isinstance(calls, list) or not all(isinstance(call, dict) for call in calls):
            raise TypeError
        section = data.get("resolve")
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        raise DemoError("calls.yaml must hold a list called calls") from None
    return calls, None if section is None else read_resolve(section)


def run_demo(folder: Path, keep: bool = False) -> DemoResult:
    for noisy in ("mcp", "httpx", "httpx2", "starlette", "uvicorn"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root = logging.getLogger()
    root.handlers = [h for h in root.handlers if h.level >= logging.WARNING]
    for name in ("server.py", "ritvo.yaml", "calls.yaml"):
        if not (folder / name).is_file():
            raise DemoError(f"{folder} has no {name}")
    calls, resolve = _read_calls(folder)
    workspace = Path(tempfile.mkdtemp(prefix="ritvo-demo-"))
    previous_env = os.environ.get(ENV_FILE_VARIABLE)
    try:
        result = _run(folder, workspace, calls, keep)
        if resolve is None:
            return result
        second = Path(tempfile.mkdtemp(prefix="ritvo-demo-ask-"))
        try:
            return replace(result, resolved=run_resolve(folder, second, resolve))
        finally:
            if not keep:
                shutil.rmtree(second, ignore_errors=True)
    finally:
        if previous_env is None:
            os.environ.pop(ENV_FILE_VARIABLE, None)
        else:
            os.environ[ENV_FILE_VARIABLE] = previous_env
        if not keep:
            shutil.rmtree(workspace, ignore_errors=True)


def _run(folder: Path, workspace: Path, calls: list[dict[str, Any]], keep: bool) -> DemoResult:
    config_path, key = make_workspace(folder, workspace)
    config = load_config(config_path)
    if config.secrets is None or config.secrets.backend != "env_file":
        raise DemoError("the demo's ritvo.yaml must use secrets.backend env_file")
    if config.mode != "observe":
        raise DemoError("the demo runs in observe mode")
    apply_config(config_path)

    issuer = config.identity.issuers[0]  # type: ignore[union-attr]
    server, protection = load_server(config_path)

    outcomes: list[CallOutcome] = []
    before = 0
    with TestClient(server.streamable_http_app(), base_url="http://localhost:8000") as client:
        for number, call in enumerate(calls, start=1):
            agent, user = str(call["agent"]), call.get("user")
            response = call_tool(client, token_for(issuer, key, call), call, number)
            entries = protection.runtime.ledger.entries()
            fresh = entries[before:]
            before = len(entries)
            if response.status_code != 200 or not fresh:
                outcomes.append(
                    CallOutcome(
                        agent, user, call["tool"], None, None, f"http {response.status_code}"
                    )
                )
                continue
            entry = fresh[-1].entry
            outcomes.append(
                CallOutcome(
                    agent,
                    user,
                    call["tool"],
                    entry.decision == "allow",
                    entry.would_decide,
                    entry.outcome,
                )
            )
    ledger = protection.runtime.ledger
    result = ledger.verify()
    decisions = sum(1 for item in ledger.entries() if item.entry.type == "decision")
    protection.remove()
    answers = [  # an answer the ledger cannot give yet is not shown
        (a.question, a.answer, a.note)
        for a in ledger_answers([workspace / config.ledger.path])
        if a.answer != "unknown"
    ]
    return DemoResult(
        outcomes, result.entries, decisions, result.ok, answers, workspace if keep else None
    )
