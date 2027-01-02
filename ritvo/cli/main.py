"""The `ritvo` command line."""

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from ritvo import __version__
from ritvo.cli.onboarding import (
    OnboardingError,
    apply_config,
    check_config,
    init_config,
)
from ritvo.cli.pdf import PdfError, render_pdf
from ritvo.config.load import ConfigError as ConfigLoadError
from ritvo.config.load import load_config
from ritvo.config.schema import Config
from ritvo.connectors.registry.common import RegistryError
from ritvo.diagnostic.doa.draft import build_draft, draft_path, write_draft
from ritvo.diagnostic.doa.draft import read_draft as read_doa_draft
from ritvo.diagnostic.doa.mapping import (
    confirm_mapping,
    load_mapping,
    mapping_path,
    no_input,
    save_mapping,
)
from ritvo.diagnostic.doa.matrix import DoaError, column_keys
from ritvo.diagnostic.gaps.model import Input
from ritvo.diagnostic.gaps.rules import RULES, Inputs
from ritvo.diagnostic.gaps.rules import diagnose as run_diagnosis
from ritvo.diagnostic.intake.columns import AGENTS, PEOPLE, TOOLS
from ritvo.diagnostic.intake.reader import CORRECTED, Intake, IntakeError, fix_intake, load_intake
from ritvo.diagnostic.intake.templates import write_templates
from ritvo.diagnostic.questionnaire import (
    DEFAULT_COOL_OFF,
    DEFAULT_HIGH_LADDER,
    DEFAULT_TIMEOUT,
    DRAFT_FILE,
    QUESTIONNAIRE_FILE,
    TTL_BY_TIER,
    QuestionnaireError,
    draft_text,
    load_questionnaire,
    parse_questionnaire,
    questionnaire_text,
)
from ritvo.diagnostic.report.write import DIAGNOSIS_DIR, write_diagnosis
from ritvo.diagnostic.review.draft import draft_from_file
from ritvo.diagnostic.review.interview import interview as run_interview
from ritvo.diagnostic.review.interview import valid_reply
from ritvo.diagnostic.review.questions import LEVEL_LABELS, QUESTIONS, UNKNOWN, Question
from ritvo.diagnostic.review.report import write_report
from ritvo.diagnostic.review.scoring import (
    OLD_REVIEW_VERSION,
    ReviewError,
    load_answers,
    score,
)
from ritvo.inspector import change_request as change_request_module
from ritvo.inspector.code import CodeError, add_agents, is_inside, scan_code
from ritvo.inspector.config import (
    CLIENTS,
    ConfigError,
    ConfigRun,
    Location,
    add_servers,
    config_location,
    default_locations,
    parse_config,
    read_configs,
    system_name,
)
from ritvo.inspector.diff import counts as diff_counts
from ritvo.inspector.diff import diff_inventories
from ritvo.inspector.introspect import (
    Consent,
    IntrospectError,
    ServerResult,
    apply_results,
    run_introspection,
)
from ritvo.inspector.inventory import ID_PATTERN, InventoryError, load_inventory, write_inventory
from ritvo.inspector.owners import OverlayError, apply_overlay, read_overlay
from ritvo.inspector.redact import Names, redact_diff, redact_inventory
from ritvo.inspector.registry import EXPORTS, FileResult, inspect_registry, parse_source
from ritvo.inspector.report import sha256_of
from ritvo.inspector.report import write_report as write_inspect_report
from ritvo.ledger.store import DEFAULT_PATH as LEDGER_PATH
from ritvo.ledger.store import Ledger, LedgerError

app = typer.Typer(no_args_is_help=True, add_completion=False)
audit_app = typer.Typer(
    no_args_is_help=True, add_completion=False, help="Check and export the ledger."
)
app.add_typer(audit_app, name="audit")


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"ritvo {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_show_version, is_eager=True, help="Show the version and exit."
        ),
    ] = False,
) -> None:
    """Ritvo: who may approve what when an agent asks, and the evidence."""


@app.command()
def review(
    answers: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            readable=True,
            help="The answers file (YAML), or with --draft the inventory (JSON).",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            dir_okay=False,
            help="Where to write the result. Default: review.html beside the answers file, "
            "or with --draft answers.draft.yaml beside the inventory.",
        ),
    ] = None,
    draft: Annotated[
        bool,
        typer.Option(
            "--draft",
            help="Draft an answers file from an inventory. It is never scored until a person "
            "removes the draft line, and never written over a file.",
        ),
    ] = False,
    previous: Annotated[
        Path | None,
        typer.Option(
            "--previous",
            exists=True,
            dir_okay=False,
            readable=True,
            help="With --draft: carry forward the answers of this earlier file whose source "
            "has not changed.",
        ),
    ] = None,
    ledger: Annotated[
        list[Path] | None,
        typer.Option(
            "--ledger",
            exists=True,
            dir_okay=False,
            help="With --draft: also draft the Observe answers the ledger can give. Give the "
            "middleware's ledger and the decision service's ledger, each with --ledger.",
        ),
    ] = None,
    interview: Annotated[
        bool,
        typer.Option(
            "--interview",
            help="Ask the questions the answers file leaves open and record each as asserted, "
            "in a new file.",
        ),
    ] = False,
) -> None:
    """Score an authority gap review and write a one-page result. Reads files only."""
    if draft and interview:
        _fail("--draft and --interview cannot be combined")
    if previous is not None and not draft:
        _fail("--previous needs --draft")
    if ledger and not draft:
        _fail("--ledger needs --draft")
    if draft:
        _draft_answers(answers, out, previous, ledger)
        return
    if interview:
        _interview(answers, out)
        return
    try:
        result = score(load_answers(answers))
    except ReviewError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    target = out if out is not None else answers.parent / "review.html"
    write_report(result, target)
    if result.answers_version == OLD_REVIEW_VERSION:
        typer.echo(
            f"note: {answers} was read as review_version {OLD_REVIEW_VERSION}. Unknown answers "
            "no longer count as a gap, so grades may improve. The file was not changed.",
            err=True,
        )
    width = max(len(area.area.title) for area in result.areas)
    for area in result.areas:
        detail = f" ({area.answered} of {len(area.questions)} answered)" if area.incomplete else ""
        typer.echo(f"{area.area.title:<{width}}  {LEVEL_LABELS[area.level]}{detail}")
    typer.echo(f"Wrote {target}")


def _draft_answers(
    inventory: Path, out: Path | None, previous: Path | None, ledgers: list[Path] | None = None
) -> None:
    target = out if out is not None else inventory.parent / "answers.draft.yaml"
    inputs = [inventory, *(path for path in (previous, *(ledgers or [])) if path is not None)]
    if any(_same_file(target, path) for path in inputs):
        _fail(f"--out {target} is an input file; choose another path")
    if target.exists():
        _fail(f"{target} already exists")
    try:
        draft = draft_from_file(inventory, previous, ledgers or [])
    except (InventoryError, ReviewError) as exc:
        _fail(str(exc))
    target.write_text(draft.text, encoding="utf-8", newline="\n")
    width = max(len(line.question) for line in draft.lines)
    for line in draft.lines:
        was = f" (was {line.previous})" if line.previous is not None else ""
        status = f"  {line.status}{was}" if previous is not None else ""
        typer.echo(f"{line.question:<{width}}  {line.answer}{status}")
    if previous is not None:
        typer.echo(f"{draft.other_carried} other answers carried unchanged.")
    answered = len(draft.lines) + draft.other_carried
    typer.echo(f"{len(QUESTIONS) - answered} questions are left to a person.")
    typer.echo(f"Wrote {target}")
    typer.echo("Read it, change what is wrong and remove the draft line before ritvo review.")


def _interview(answers: Path, out: Path | None) -> None:
    target = out if out is not None else answers.with_name(f"{answers.stem}.interview.yaml")
    if _same_file(target, answers):
        _fail(f"--out {target} is the answers file itself; choose another path")
    if target.exists():
        _fail(f"{target} already exists")

    def ask(question: Question) -> str:
        typer.echo(f"\n{question.id}: {question.text}")
        typer.echo(f"  options: {', '.join([*question.options, UNKNOWN])}")
        return _prompt(
            "  answer (enter to leave open)", "", lambda reply: valid_reply(question, reply)
        )

    try:
        result = run_interview(answers, ask)
    except ReviewError as exc:
        _fail(str(exc))
    if result is None:
        typer.echo("Every question already has an answer. Nothing was written.")
        return
    text, recorded = result
    target.write_text(text, encoding="utf-8", newline="\n")
    typer.echo(f"\n{recorded} answers recorded as asserted.")
    typer.echo(f"Wrote {target}")


@app.command()
def init(
    questionnaire: Annotated[
        bool,
        typer.Option(
            "--questionnaire",
            help="Ask a short fixed set of questions and write a first draft ritvo.yaml.",
        ),
    ] = False,
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            help="With --questionnaire the folder to write to (default ritvo-init); "
            "otherwise the ritvo.yaml to write (default ritvo.yaml).",
        ),
    ] = None,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Ask nothing; read questionnaire.yaml in the folder."),
    ] = False,
    draft: Annotated[
        Path | None,
        typer.Option(
            "--draft", exists=True, dir_okay=False, help="A draft ritvo.yaml to complete."
        ),
    ] = None,
    issuer: Annotated[
        str | None, typer.Option("--issuer", help="The iss claim of your tokens.")
    ] = None,
    audience: Annotated[
        str | None, typer.Option("--audience", help="The audience of your server.")
    ] = None,
    jwks_url: Annotated[
        str | None,
        typer.Option("--jwks-url", help="secret://, https:// or file:// key set address."),
    ] = None,
    name: Annotated[str, typer.Option("--name", help="The issuer's name.")] = "idp",
    secrets_backend: Annotated[
        str, typer.Option("--secrets", help="keyring, env_file or memory.")
    ] = "keyring",
    enforcement_id: Annotated[str, typer.Option("--enforcement-id")] = "mcp-server",
) -> None:
    """Draft a first ritvo.yaml, or complete a draft for observe mode. Files only."""
    if draft is not None:
        if questionnaire:
            _fail("--questionnaire and --draft cannot be combined")
        if issuer is None or audience is None or jwks_url is None:
            _fail("--draft needs --issuer, --audience and --jwks-url")
        try:
            done = init_config(
                draft,
                out or Path("ritvo.yaml"),
                issuer,
                audience,
                jwks_url,
                name,
                enforcement_id,
                secrets_backend,
            )
        except OnboardingError as exc:
            _problems(tuple(exc.problems))
            typer.echo("Nothing was written.", err=True)
            raise typer.Exit(1) from None
        typer.echo(f"Wrote {done.out}")
        action = "Made" if done.key_made else "Found"
        typer.echo(f"{action} the bundle signing key, key ID {done.key_id}")
        typer.echo("Next: ritvo apply, then ritvo check")
        return
    if not questionnaire:
        _fail("use ritvo init --questionnaire, or ritvo init --draft <file> with its options")
    out = out or Path("ritvo-init")
    if out.exists() and not out.is_dir():
        _fail(f"{out} is not a folder")
    answers_file = out / QUESTIONNAIRE_FILE
    draft_file = out / DRAFT_FILE
    if draft_file.exists():
        _fail(f"{draft_file} already exists")
    if no_input:
        if not answers_file.is_file():
            _fail(f"{answers_file} does not exist; run without --no-input to answer the questions")
        try:
            answers, digest = load_questionnaire(answers_file)
            text = draft_text(answers, digest)
        except QuestionnaireError as exc:
            _fail(str(exc))
        out.mkdir(parents=True, exist_ok=True)
        draft_file.write_text(text, encoding="utf-8", newline="\n")
    else:
        if answers_file.exists():
            _fail(f"{answers_file} already exists; use --no-input to draft from it")
        data = _ask_questionnaire()
        try:
            answers = parse_questionnaire(data)
        except QuestionnaireError as exc:
            _fail(str(exc))
        saved = questionnaire_text(data)
        digest = hashlib.sha256(saved.encode("utf-8")).hexdigest()
        out.mkdir(parents=True, exist_ok=True)
        answers_file.write_text(saved, encoding="utf-8", newline="\n")
        draft_file.write_text(draft_text(answers, digest), encoding="utf-8", newline="\n")
    typer.echo(f"Read {len(answers.agents)} agents and {len(answers.tools)} tools.")
    ttls = ", ".join(f"{tier} {minutes}" for tier, minutes in TTL_BY_TIER.items())
    typer.echo(f"Defaults applied: approval expiry in minutes by tier ({ttls}); ask on every tier")
    typer.echo("except low, which acts; nothing is deny.")
    if not no_input:
        typer.echo(f"Wrote {answers_file}")
    typer.echo(f"Wrote {draft_file}")


def _ids(text: str) -> list[str]:
    return [item.strip() for item in text.split(";") if item.strip()]


def _id_problem(value: str) -> str | None:
    return None if ID_PATTERN.fullmatch(value) else "use 1 to 64 of a-z, 0-9, . _ - (no spaces)"


def _id_list_problem(value: str) -> str | None:
    for item in _ids(value):
        problem = _id_problem(item)
        if problem is not None:
            return problem
    return None


def _ask_questionnaire() -> dict[str, object]:
    """Prompt for the questionnaire of section 8.7. Prompts are interim; the file rules."""
    typer.echo("Tools first. Enter a tool ID, or press enter to finish.")
    tools: list[dict[str, object]] = []
    while True:
        tool_id = _prompt("Tool ID", "", lambda v: None if not v else _id_problem(v))
        if not tool_id:
            break
        tier = _prompt(
            "  Tier (low, medium, high)",
            "high",
            lambda v: None if v in TIERS else "low, medium or high",
        )
        team = _prompt(
            "  Owner team (enter if none)", "", lambda v: None if not v else _id_problem(v)
        )
        tools.append({"id": tool_id, "tier": tier, **({"owner_team": team} if team else {})})
    typer.echo("Agents. Enter an agent ID, or press enter to finish.")
    agents: list[dict[str, object]] = []
    while True:
        agent_id = _prompt("Agent ID", "", lambda v: None if not v else _id_problem(v))
        if not agent_id:
            break
        owner = _prompt("  Owner (a person ID)", "", lambda v: _id_problem(v) if v else "required")
        team = _prompt(
            "  Owner team (enter if none)", "", lambda v: None if not v else _id_problem(v)
        )
        mode = _prompt(
            "  Mode (attended, unattended, both)",
            "attended",
            lambda v: None if v in MODES else "attended, unattended or both",
        )
        used = _prompt("  Tools it can use, separated by ;", "", _id_list_problem)
        agents.append(
            {
                "id": agent_id,
                "owner": owner,
                **({"owner_team": team} if team else {}),
                "mode": mode,
                "tools": _ids(used),
            }
        )
    roles: dict[str, list[str]] = {}
    for role in ("policy_author", "escalation_reviewer"):
        holders = _prompt(
            f"Who is the {role}? (person IDs separated by ;)",
            "",
            lambda v: _id_list_problem(v) or (None if _ids(v) else "required"),
        )
        roles[role] = _ids(holders)
    cool_off = _prompt(
        "Cool-off minutes",
        str(DEFAULT_COOL_OFF),
        lambda v: None if v.isdigit() and int(v) >= 1 else "a whole number, at least 1",
    )
    timeout = _prompt(
        "Minutes before an unanswered ask moves up",
        str(DEFAULT_TIMEOUT),
        lambda v: None if v.isdigit() and int(v) >= 1 else "a whole number, at least 1",
    )
    ladder = _prompt(
        "High tier ladder, roles separated by ;", ";".join(DEFAULT_HIGH_LADDER), _id_list_problem
    )
    return {
        "questionnaire_version": 1,
        "agents": agents,
        "tools": tools,
        "roles": roles,
        "cool_off_minutes": int(cool_off),
        "ladder_timeout_minutes": int(timeout),
        "high_ladder": _ids(ladder),
    }


TIERS = ("low", "medium", "high")
MODES = ("attended", "unattended", "both")


def _summary(intake: Intake) -> list[str]:
    lines = []
    if intake.agents is None:
        lines.append(f"{AGENTS.name}  not given")
    else:
        no_owner = sum(1 for agent in intake.agents if agent.owner is None)
        lines.append(f"{AGENTS.name}  {len(intake.agents)} agents, {no_owner} with no owner")
    if intake.tools is None:
        lines.append(f"{TOOLS.name}  not given; tool references not checked")
    else:
        no_tier = sum(1 for tool in intake.tools if tool.tier is None)
        lines.append(f"{TOOLS.name}  {len(intake.tools)} tools, {no_tier} with no tier")
    if intake.people is None:
        lines.append(f"{PEOPLE.name}  not given; owner and deputy references not checked")
    else:
        lines.append(f"{PEOPLE.name}  {len(intake.people)} people")
    return lines


@app.command()
def diagnose(
    intake: Annotated[
        Path | None,
        typer.Argument(
            file_okay=False,
            help="A folder of intake files (agents.csv, tools.csv, people.csv) to check.",
        ),
    ] = None,
    templates: Annotated[
        Path | None,
        typer.Option(
            "--templates",
            file_okay=False,
            help="Write the blank intake templates (agents.csv, tools.csv, people.csv) here.",
        ),
    ] = None,
    fix: Annotated[
        bool,
        typer.Option(
            "--fix",
            help=f"Write a copy with the mechanical fixes applied to <folder>/{CORRECTED}/. "
            "The original files are never changed.",
        ),
    ] = False,
    doa: Annotated[
        Path | None,
        typer.Option(
            "--doa",
            metavar="<file>",
            dir_okay=False,
            help="The <name>.draft.yaml that ritvo import-doa wrote, for approval bands.",
        ),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            file_okay=False,
            help="Where to write the draft ritvo.yaml, authority matrix, gap report and "
            "diagnosis.json. Default: <folder>/diagnosis/.",
        ),
    ] = None,
) -> None:
    """Diagnose authority gaps from intake files. Reads files only."""
    if (intake is None) == (templates is None):
        _fail("give an intake folder, or --templates <dir>")
    if fix and intake is None:
        _fail("--fix needs an intake folder")
    if intake is None and (doa is not None or out is not None):
        _fail("--doa and --out need an intake folder")
    if fix and (doa is not None or out is not None):
        _fail("--fix cannot be combined with --doa or --out; it only writes a corrected copy")
    if intake is not None and out is not None and _same_file(out, intake / CORRECTED):
        _fail(f"--out cannot be {intake / CORRECTED}")
    try:
        if templates is not None:
            for path in write_templates(templates):
                typer.echo(f"Wrote {path}")
        elif intake is not None:
            _diagnose_intake(intake, fix, doa, out)
    except (IntakeError, DoaError, OSError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None


def _problems(problems: tuple[str, ...]) -> None:
    for problem in problems:
        typer.echo(f"error: {problem}", err=True)


def _diagnose_intake(intake: Path, fix: bool, doa: Path | None, out: Path | None) -> None:
    if not any((intake / file.name).is_file() for file in (AGENTS, TOOLS, PEOPLE)):
        raise IntakeError(
            f"no intake files in {intake}; write blank ones with ritvo diagnose --templates <dir>"
        )
    try:
        result = load_intake(intake)
    except IntakeError as exc:
        if fix:
            _write_corrected(intake, exc)
            return
        _problems(exc.problems)
        if exc.fixes:
            typer.echo(
                f"{exc.fixes} of {len(exc.problems)} problems have a mechanical fix; run again "
                f"with --fix to write a corrected copy to {intake / CORRECTED}",
                err=True,
            )
        typer.echo("Nothing was written.", err=True)
        raise typer.Exit(1) from None
    for line in _summary(result):
        typer.echo(line)
    if fix:
        typer.echo("Nothing to fix.")
        return
    draft = read_doa_draft(doa) if doa is not None else None
    target = out if out is not None else intake / DIAGNOSIS_DIR
    if target.exists() and not target.is_dir():
        raise IntakeError(f"{target} is not a folder; nothing was written")
    files = [
        intake / file.name for file in (AGENTS, TOOLS, PEOPLE) if (intake / file.name).is_file()
    ]
    if doa is not None:
        files.append(doa)
    inputs = Inputs(
        result,
        draft,
        tuple(Input(file=path.name, sha256=sha256_of(path)) for path in files),
    )
    diagnosis = run_diagnosis(inputs, datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    written = write_diagnosis(diagnosis, target)
    for rule in RULES:
        mine = [finding for finding in diagnosis.findings if finding.rule == rule]
        gaps = sum(1 for finding in mine if finding.level == "gap")
        typer.echo(f"{rule:<20}  {gaps} gap, {len(mine) - gaps} not known")
    for path in written:
        typer.echo(f"Wrote {path}")


def _write_corrected(intake: Path, error: IntakeError) -> None:
    corrected = fix_intake(intake)
    if corrected is None:
        _problems(error.problems)
        typer.echo("No problem has a mechanical fix. Nothing was written.", err=True)
        raise typer.Exit(1)
    for path in corrected.files:
        typer.echo(f"Wrote {path}")
    typer.echo(f"{corrected.fixes} fixes applied; the original files were not changed.")
    if corrected.remaining:
        _problems(corrected.remaining)
        typer.echo(
            f"{len(corrected.remaining)} problems remain in {corrected.directory}.", err=True
        )
        raise typer.Exit(1)
    for line in _summary(load_intake(corrected.directory)):
        typer.echo(line)


def _prompt(question: str, default: str, check: Callable[[str], str | None]) -> str:
    while True:
        answer = str(typer.prompt(question, default=default)).strip()
        problem = check(answer)
        if problem is None:
            return answer
        typer.echo(f"  {problem}", err=True)


@app.command("import-doa")
def import_doa(
    matrix: Annotated[
        Path,
        typer.Argument(
            dir_okay=False, help="The delegation-of-authority sheet, exported as CSV UTF-8."
        ),
    ],
    intake: Annotated[
        Path | None,
        typer.Option(
            "--intake",
            exists=True,
            file_okay=False,
            help="An intake folder: tools.csv to link decisions to tools, people.csv for roles.",
        ),
    ] = None,
    unattended: Annotated[
        bool,
        typer.Option("--no-input", help="Ask nothing; use the mapping file as it is."),
    ] = False,
) -> None:
    """Draft approval bands and roles from a DoA matrix. Reads files only."""
    mapping_file = mapping_path(matrix)
    draft_file = draft_path(matrix)
    try:
        tools = people = None
        if intake is not None:
            try:
                files = load_intake(intake)
            except IntakeError as exc:
                raise DoaError(f"{exc}; check it with ritvo diagnose {intake}") from None
            tools, people = files.tools, files.people
        previous = load_mapping(mapping_file)
        if unattended and previous is None:
            raise DoaError(
                f"--no-input needs {mapping_file.name}; run once without --no-input to write it"
            )
        source, mapping = confirm_mapping(
            matrix, previous, tools, no_input if unattended else _prompt
        )
        draft = build_draft(source, mapping, people)
    except DoaError as exc:
        _fail(str(exc))
    header = source.row(mapping.header_line) or ()
    used = {mapping.decision_column, *mapping.level_columns}
    used |= {column for column in (mapping.level_column, mapping.limit_column) if column}
    ignored = [key for key in column_keys(header) if key not in used]
    save_mapping(mapping, mapping_file)
    write_draft(draft, draft_file)
    if ignored:
        typer.echo(f"Ignored columns: {', '.join(ignored)}")
    for problem in draft.problems:
        typer.echo(f"problem: {problem}", err=True)
    typer.echo(
        f"{draft.decisions} decisions, {draft.roles} roles, {draft.tools} tools linked, "
        f"{len(draft.problems)} problems"
    )
    typer.echo(f"Wrote {mapping_file}")
    typer.echo(f"Wrote {draft_file}")


_NO_OWNER = "agent.no_owner"
_SHARED = "identity.shared_key_name"
_UNOWNED_TOOL = "tool.destructive_unowned"
_FINDING_TEXT = {
    _NO_OWNER: "agents that need an owner",
    _UNOWNED_TOOL: "high tier tools reached by an agent with no owner, or by no known agent",
    _SHARED: "credentials used by more than one agent",
}

_EXPORTS_HELP = "\n\n".join(
    f"{platform}: {note}.\n\n" + "\n\n".join(f"    {command}" for command in commands)
    for platform, (note, commands) in EXPORTS.items()
)


def _given(ctx: typer.Context, name: str) -> bool:
    """Whether an option was typed on the command line, not left at its default."""
    source = ctx.get_parameter_source(name)
    return source is not None and source.name == "COMMANDLINE"


def _fail(message: str) -> NoReturn:
    typer.echo(f"error: {message}", err=True)
    typer.echo("Nothing was written.", err=True)
    raise typer.Exit(1)


def _same_file(a: Path, b: Path) -> bool:
    if a.exists() and b.exists():
        return a.samefile(b)
    return a.resolve() == b.resolve()


def reads_configs_requested(defaults: bool, config: list[str] | None) -> bool:
    return defaults or bool(config)


@app.command(
    epilog=f"Export each file with the platform's own tool first:\n\n{_EXPORTS_HELP}",
)
def inspect(
    ctx: typer.Context,
    registry: Annotated[
        list[str] | None,
        typer.Option(
            "--registry",
            metavar="<platform>:<file>",
            help="A platform's agent export to read: agentcore or vertex. Repeatable.",
        ),
    ] = None,
    code: Annotated[
        list[Path] | None,
        typer.Option(
            "--code",
            metavar="<dir>",
            file_okay=False,
            help="A source folder to scan for agents and environment variable names "
            "(Python; parsed, never run). Repeatable.",
        ),
    ] = None,
    defaults: Annotated[
        bool,
        typer.Option(
            "--defaults",
            help="Read the MCP config of each client from its well-known locations (SPEC 7.1).",
        ),
    ] = False,
    config: Annotated[
        list[str] | None,
        typer.Option(
            "--config",
            metavar="<client>:<file>",
            help=f"An MCP config file to read: {', '.join(CLIENTS)}. Repeatable.",
        ),
    ] = None,
    project: Annotated[
        Path | None,
        typer.Option(
            "--project",
            exists=True,
            file_okay=False,
            help="The project folder for project config files. Default: the current folder.",
        ),
    ] = None,
    owners: Annotated[
        Path | None,
        typer.Option(
            "--owners",
            metavar="<agents.csv>",
            dir_okay=False,
            help="Set owner and owner_team from an intake agents.csv (SPEC 7.4).",
        ),
    ] = None,
    inventory: Annotated[
        Path | None,
        typer.Option(
            "--inventory",
            dir_okay=False,
            help="An existing inventory to apply --owners to. It is never changed.",
        ),
    ] = None,
    report: Annotated[
        bool,
        typer.Option(
            "--report",
            help="Also write report.html beside the inventory, built from the inventory "
            "alone (SPEC 7.2). With --inventory and no --owners, only the report is written.",
        ),
    ] = False,
    connect: Annotated[
        list[str] | None,
        typer.Option(
            "--connect",
            metavar="<server-id>",
            help="Introspect this MCP server, after you agree to it (SPEC 7.6). Repeatable. "
            "Needs --defaults or --config and the mcp extra.",
        ),
    ] = None,
    consent: Annotated[
        Path | None,
        typer.Option(
            "--consent",
            exists=True,
            dir_okay=False,
            help="A file you wrote that lists the server IDs you agree to, instead of prompts.",
        ),
    ] = None,
    compare: Annotated[
        Path | None,
        typer.Option(
            "--compare",
            exists=True,
            dir_okay=False,
            metavar="<previous.json>",
            help="Compare with an earlier inventory and write inventory.diff.json (SPEC 7.8).",
        ),
    ] = None,
    redact: Annotated[
        bool,
        typer.Option("--redact", help="Hash names and drop paths and commands (SPEC 7.9)."),
    ] = False,
    pdf: Annotated[
        bool,
        typer.Option("--pdf", help="Also write report.pdf with a headless Chromium (SPEC 7.10)."),
    ] = False,
    out: Annotated[
        Path,
        typer.Option("--out", dir_okay=False, help="Where to write the inventory."),
    ] = Path("inventory.json"),
) -> None:
    """Write inventory.json from files only. Read-only and local; never calls a platform."""
    report = report or pdf
    if connect and not reads_configs_requested(defaults, config):
        _fail("--connect needs --defaults or --config: only they read a server's full address")
    if connect and inventory is not None:
        _fail("--connect cannot be combined with --inventory")
    if consent is not None and not connect:
        _fail("--consent needs --connect")
    if redact and not (report or compare):
        _fail("--redact needs --report, --pdf or --compare")
    reads_configs = defaults or bool(config)
    if (registry or reads_configs or code) and inventory is not None:
        _fail("--inventory cannot be combined with --registry, --code, --defaults or --config")
    if inventory is not None and owners is None and not report and compare is None:
        _fail("--inventory needs --owners, --report or --compare")
    if inventory is not None and owners is None and _given(ctx, "out"):
        _fail(
            "--out cannot be used with --inventory and --report alone; "
            "the report is written beside the inventory"
        )
    if project is not None and not defaults:
        _fail("--project needs --defaults")
    if not registry and not reads_configs and not code and inventory is None:
        _fail(
            "give at least one --registry <platform>:<file>, --code <dir>, --defaults or "
            "--config <client>:<file>, or --inventory <file> with --owners <agents.csv> "
            "or --report"
        )
    if code and is_inside(out, code):
        _fail(f"--out {out} is inside a --code folder; write the inventory outside it")
    if inventory is not None and owners is not None and _same_file(inventory, out):
        _fail(f"--out {out} is the file named by --inventory; choose another path")
    try:
        overlay = read_overlay(owners) if owners is not None else None
        if overlay is not None and any(_same_file(path, out) for path in overlay.files_read):
            _fail(f"--out {out} is one of the intake files; choose another path")
        locations: list[Location] = []
        unresolved: list[str] = []
        if defaults:
            system = system_name()
            # SPEC 7.1: HOME or USERPROFILE (through pathlib) and APPDATA, and no other variable.
            appdata = os.environ.get("APPDATA") if system == "windows" else None
            locations, unresolved = default_locations(
                system,
                Path.home(),
                Path(appdata) if appdata else None,
                (project or Path.cwd()).resolve(),
            )
        named: dict[Path, str] = {}
        for value in config or []:
            client, config_file = parse_config(value)
            resolved = Path(config_file).resolve()
            if resolved in named:
                raise ConfigError(f"--config names {config_file} twice")
            named[resolved] = config_file
            locations.append(config_location(client, config_file))
        configs = read_configs(locations) if reads_configs else None
        if configs is not None and any(_same_file(Path(path), out) for path in configs.paths):
            _fail(f"--out {out} is one of the config files read; choose another path")
        files: tuple[FileResult, ...] = ()
        warnings: tuple[str, ...] = ()
        base = None
        if registry:
            run = inspect_registry([parse_source(value) for value in registry], out)
            base, files, warnings = run.inventory, run.files, run.warnings
        elif inventory is not None:
            base = load_inventory(inventory)
        if configs is not None:
            base = add_servers(base, configs)
            warnings += tuple(configs.warnings)
        scanned = scan_code(code) if code else None
        if scanned is not None:
            base = add_agents(base, scanned)
        if base is not None:
            result = base
        if connect and configs is not None:
            results = _introspect(result, configs, connect, consent)
            result = apply_results(result, results)
        if overlay is not None:
            applied = apply_overlay(result, overlay)
            result = applied.inventory
            warnings += applied.warnings
    except (
        RegistryError,
        ConfigError,
        CodeError,
        OverlayError,
        InventoryError,
        IntrospectError,
    ) as exc:
        _fail(str(exc))
    for key in unresolved:
        typer.echo(f"warning: {key}: not checked, APPDATA is not set", err=True)
    for warning in warnings:
        typer.echo(f"warning: {warning}", err=True)
    rewrites = inventory is None or owners is not None
    if rewrites:
        write_inventory(result, out)
    width = max((len(file.platform) for file in files), default=0)
    for file in files:
        typer.echo(f"{file.platform:<{width}}  {file.agents} agents  {file.path}")
    if scanned is not None:
        for root, read, found, tools in scanned.results:
            typer.echo(f"code  {read} Python files, {found} agents, {tools} tools  {root}")
    if configs is not None:
        width = max((len(location.key) for location in configs.results), default=0)
        for location in configs.results:
            detail = (
                f"{location.servers} servers" if location.status == "found" else location.status
            )
            typer.echo(f"{location.key:<{width}}  {detail}  {location.path}")
    if overlay is not None:
        typer.echo(
            f"owners: {applied.fields_set} fields set, {applied.replaced} replaced a value  "
            f"{overlay.path}"
        )
    for rule in (_NO_OWNER, _SHARED, _UNOWNED_TOOL):
        count = sum(1 for finding in result.findings if finding.rule == rule)
        typer.echo(f"{rule}: {count} ({_FINDING_TEXT[rule]})")
    if rewrites:
        typer.echo(f"Wrote {out}")
    if report or compare is not None:
        source = out if rewrites or inventory is None else inventory
        _finish(source, compare, report, redact, pdf)


LedgerOption = Annotated[
    Path,
    typer.Option("--ledger", dir_okay=False, help="The ledger file."),
]


def _open_ledger(path: Path) -> Ledger:
    if not path.is_file():
        _fail(f"{path} does not exist")
    try:
        return Ledger(path)
    except LedgerError as exc:
        _fail(str(exc))


@audit_app.command("verify")
def audit_verify(ledger: LedgerOption = LEDGER_PATH) -> None:
    """Recompute every hash and check the chain."""
    store = _open_ledger(ledger)
    result = store.verify()
    store.close()
    if not result.ok:
        typer.echo(f"FAILED at entry {result.seq}: {result.problem}", err=True)
        typer.echo(f"{result.entries} entries before it are intact.", err=True)
        raise typer.Exit(1)
    typer.echo(f"OK: {result.entries} entries")


@audit_app.command("export")
def audit_export(
    ledger: LedgerOption = LEDGER_PATH,
    out: Annotated[
        Path | None,
        typer.Option("--out", dir_okay=False, help="Write JSONL here, never over a file."),
    ] = None,
) -> None:
    """Write every entry as one line of canonical JSON."""
    if out is not None and out.exists():
        _fail(f"{out} already exists")
    store = _open_ledger(ledger)
    lines = list(store.export())
    store.close()
    text = "".join(line + "\n" for line in lines)
    if out is None:
        typer.echo(text, nl=False)
        return
    out.write_text(text, encoding="utf-8", newline="\n")
    typer.echo(f"Wrote {len(lines)} entries to {out}")


@app.command()
def apply(
    config: Annotated[
        Path, typer.Option("--config", dir_okay=False, help="The ritvo.yaml.")
    ] = Path("ritvo.yaml"),
) -> None:
    """Compile and sign a bundle and write it with the keys it needs."""
    try:
        done = apply_config(config)
    except OnboardingError as exc:
        _problems(tuple(exc.problems))
        typer.echo("Nothing was written.", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Applied policy version {done.version}, signed by {done.key_id}")
    typer.echo(f"Wrote {done.bundle_path} and {done.keys_path}")
    typer.echo("Note: there is no sign-off flow yet; this bundle was signed locally.")


approver_app = typer.Typer(no_args_is_help=True, add_completion=False, help="Manage approver keys.")
app.add_typer(approver_app, name="approver")


def _config_for(path: Path) -> Config:
    try:
        return load_config(path)
    except ConfigLoadError as exc:
        _problems(tuple(exc.problems))
        raise typer.Exit(1) from None
    except OSError:
        _fail(f"{path} cannot be read")


@app.command()
def serve(
    config: Annotated[
        Path, typer.Option("--config", dir_okay=False, help="The ritvo.yaml.")
    ] = Path("ritvo.yaml"),
) -> None:
    """Run the decision service on service.host and service.port."""
    from ritvo.enforcement.runtime import open_secrets
    from ritvo.governance_os.service.run import ServiceBuildError
    from ritvo.governance_os.service.run import serve as run_service

    loaded = _config_for(config)
    typer.echo(f"Decision service on http://{loaded.service.host}:{loaded.service.port}")
    try:
        run_service(config, open_secrets(loaded))
    except ServiceBuildError as exc:
        _fail(str(exc))


@approver_app.command("key")
def approver_key(
    person: Annotated[str, typer.Argument(help="The approver's person ID.")],
    config: Annotated[
        Path, typer.Option("--config", dir_okay=False, help="The ritvo.yaml.")
    ] = Path("ritvo.yaml"),
) -> None:
    """Make an approver's key and add its public key to service.approver_keys."""
    from ritvo.cli.approvals import ApprovalError
    from ritvo.cli.approvals import approver_key as make_key
    from ritvo.enforcement.runtime import open_secrets

    loaded = _config_for(config)
    try:
        done = make_key(loaded, config.parent, person, open_secrets(loaded))
    except ApprovalError as exc:
        _fail(str(exc))
    typer.echo(f"{'Made' if done.made else 'Found'} the key of {done.person} in the secrets store")
    typer.echo(f"Added it to {done.path}" if done.added else f"{done.path} already holds it")


@approver_app.command("enrol")
def approver_enrol(
    person: Annotated[str, typer.Argument(help="The approver's person ID.")],
    service: Annotated[
        str | None, typer.Option("--service", help="The decision service URL.")
    ] = None,
    config: Annotated[
        Path, typer.Option("--config", dir_okay=False, help="The ritvo.yaml.")
    ] = Path("ritvo.yaml"),
) -> None:
    """Get a one-time code to register a passkey on the approvals page."""
    from ritvo.cli.approvals import ApprovalError, Client, approver_of
    from ritvo.enforcement.runtime import open_secrets

    loaded = _config_for(config)
    url = service or f"http://{loaded.service.host}:{loaded.service.port}"
    try:
        _, seed = approver_of(loaded, config.parent, open_secrets(loaded), person)
        client = Client(url, person, seed)
        try:
            issued = client.enrol_code()
        finally:
            client.close()
    except ApprovalError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Code for {person}: {issued['code']}")
    typer.echo(f"Valid until {issued['expires_at']}, for one passkey.")
    typer.echo(f"Open {loaded.service.page_origin}/enrol and enter your person ID and this code.")


@app.command()
def approve(
    escalation_id: Annotated[
        str | None, typer.Argument(help="The escalation ID of the ask.", show_default=False)
    ] = None,
    list_: Annotated[
        bool, typer.Option("--list", help="List the open asks you may decide.")
    ] = False,
    reject: Annotated[bool, typer.Option("--reject", help="Reject instead of approve.")] = False,
    rationale: Annotated[
        str | None, typer.Option("--rationale", help="Why; required to approve a high ask.")
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", help="Do not ask for confirmation.")] = False,
    as_: Annotated[
        str | None, typer.Option("--as", help="The approver; default: the only key here.")
    ] = None,
    service: Annotated[
        str | None, typer.Option("--service", help="The decision service URL.")
    ] = None,
    config: Annotated[
        Path, typer.Option("--config", dir_okay=False, help="The ritvo.yaml.")
    ] = Path("ritvo.yaml"),
) -> None:
    """Show an ask and approve or reject it, signed with your approver key."""
    from ritvo.cli.approvals import ApprovalError, Client, approver_of, describe
    from ritvo.enforcement.runtime import open_secrets

    if list_ == (escalation_id is not None):
        _fail("give an escalation ID, or --list")
    loaded = _config_for(config)
    url = service or f"http://{loaded.service.host}:{loaded.service.port}"
    try:
        person, seed = approver_of(loaded, config.parent, open_secrets(loaded), as_)
        client = Client(url, person, seed)
        try:
            if list_:
                asks = client.pending()
                for ask in asks:
                    typer.echo("\n".join(describe(ask)))
                typer.echo(f"{len(asks)} open ask(s) for {person}")
                return
            assert escalation_id is not None  # noqa: S101
            typer.echo("\n".join(describe(client.ask(escalation_id))))
            verb = "Reject" if reject else "Approve"
            if not yes and not typer.confirm(f"{verb} as {person}?", default=False):
                typer.echo("Nothing was decided.")
                raise typer.Exit(1)
            done = client.resolve(escalation_id, "reject" if reject else "approve", rationale)
        finally:
            client.close()
    except ApprovalError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    if done["state"] == "approved":
        typer.echo(f"Approved {escalation_id}; grant {done['grant_id']}")
    else:
        typer.echo(f"Rejected {escalation_id}")


@app.command()
def check(
    config: Annotated[
        Path, typer.Option("--config", dir_okay=False, help="The ritvo.yaml.")
    ] = Path("ritvo.yaml"),
    online: Annotated[
        bool, typer.Option("--online", help="Also reach the issuers and the service.")
    ] = False,
) -> None:
    """Check the config, secrets, bundle, engine and ledger. Never prints a secret."""
    results = check_config(config, online)
    for item in results:
        typer.echo(f"{item.status:<5} {item.name}: {item.detail}")
    if any(item.status == "FAIL" for item in results):
        raise typer.Exit(1)


@app.command()
def demo(
    folder: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="The demo folder.")],
    keep: Annotated[bool, typer.Option("--keep", help="Keep the temporary workspace.")] = False,
) -> None:
    """Run a demo MCP server with scripted calls and resolve one ask. Offline and throwaway."""
    from ritvo.demo.runner import DemoError, run_demo

    try:
        result = run_demo(folder, keep)
    except DemoError as exc:
        _fail(str(exc))
    typer.echo("Observe mode: every call below passed; the last column is what enforce would do.\n")
    width = max(len(o.tool) for o in result.outcomes)
    for outcome in result.outcomes:
        who = (
            f"{outcome.agent} for {outcome.user}"
            if outcome.user
            else f"{outcome.agent} (unattended)"
        )
        if outcome.passed is None:
            verdict = f"refused at the door ({outcome.reason})"
        else:
            verdict = f"passed, enforce would {outcome.would_decide}" + (
                f" [{outcome.reason}]" if outcome.reason not in (None, outcome.would_decide) else ""
            )
        typer.echo(f"  {outcome.tool:<{width}}  {who:<38} {verdict}")
    state = "verifies" if result.verified else "DOES NOT VERIFY"
    other = result.entries - result.decisions
    typer.echo(
        f"\nLedger: {result.entries} entries ({result.decisions} decisions, "
        f"{other} policy change), {state}."
    )
    typer.echo("\nWhat ritvo review --draft would draft from this record:")
    for question, answer, note in result.answers:
        typer.echo(f"  {question}: {answer}  ({note})")
    resolved = result.resolved
    if resolved is not None:
        typer.echo("\nResolved ask, in enforce mode on a throwaway copy:")
        typer.echo(f"  1. {resolved.tool} was refused pending approval ({resolved.escalation_id}).")
        if resolved.refused_approver is not None:
            typer.echo(
                f"  2. {resolved.refused_approver} tried to approve and was refused: "
                f"{resolved.refusal}."
            )
        step = 2 if resolved.refused_approver is None else 3
        typer.echo(f'  {step}. {resolved.approver} approved: "{resolved.rationale}"')
        typer.echo(f"  {step + 1}. The same call was sent again and ran.")
        typer.echo(
            f"{resolved.approver} is a scripted approver with a throwaway key. "
            "No person approved anything.\nBoth ledgers of this pass verify."
        )
    if result.workspace is not None:
        typer.echo(f"Workspace kept at {result.workspace}")
    if resolved is not None and result.workspace is not None:
        typer.echo(f"Workspace of the resolved ask kept at {resolved.workspace}")


def _introspect(
    base: object, configs: ConfigRun, connect: list[str], consent: Path | None
) -> list[ServerResult]:
    """Introspect the named servers, each after a person's agreement (SPEC 7.6)."""
    import yaml

    from ritvo.inspector.inventory import McpServer

    agreed: set[str] | None = None
    if consent is not None:
        try:
            data = yaml.safe_load(consent.read_text(encoding="utf-8"))
            servers = data["servers"]
            if data["consent_version"] != 1 or not (
                isinstance(servers, list) and all(isinstance(i, str) for i in servers)
            ):
                raise ValueError
            agreed = set(data["servers"])
        except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError, ValueError):
            _fail("the consent file must hold consent_version: 1 and a list called servers")

    def decide(server: McpServer) -> Consent:
        if agreed is not None:
            return "yes" if server.id in agreed else "skipped"
        if server.transport == "http":
            origin = server.url or "the server"
            what = f"connect to {origin} and ask for its tools, with no credential"
        else:
            what = (
                f"run {server.command} with the arguments from your config, then ask it for its "
                "tools. A server runs your config's command; do this in a sandbox if you can"
            )
        return (
            "yes" if typer.confirm(f"{server.id}: {what}. Go ahead?", default=False) else "declined"
        )

    try:
        results = run_introspection(configs.servers, configs.connect, connect, decide)
    except ModuleNotFoundError:
        _fail("--connect needs the mcp extra: pip install ritvo[mcp]")
    for item in results:
        detail = {"introspected": f"introspected, {len(item.tools)} tools"}.get(
            item.status, f"failed ({item.reason})" if item.status == "failed" else item.status
        )
        typer.echo(f"connect {item.server_id}: {detail}")
    return results


def _finish(source: Path, compare: Path | None, report: bool, redact: bool, pdf: bool) -> None:
    """The comparison, the report and the PDF, all built from the inventory file on disk."""
    current = load_inventory(source)
    current_sha = sha256_of(source)
    diff = None
    names = None
    if compare is not None:
        try:
            previous = load_inventory(compare)
        except InventoryError as exc:
            _fail(str(exc))
        previous_sha = sha256_of(compare)
        diff = diff_inventories(
            previous,
            current,
            {"name": compare.name, "sha256": previous_sha},
            {"name": source.name, "sha256": current_sha},
        )
        names = Names(previous, current) if redact else None
        written = redact_diff(diff, names) if names is not None else diff
        diff_file = source.with_name("inventory.diff.json")
        diff_file.write_text(json.dumps(written, indent=2) + "\n", encoding="utf-8", newline="\n")
        for label, (added, removed, changed) in diff_counts(diff).items():
            typer.echo(f"{label}: {added} added, {removed} removed, {changed} changed")
        findings = diff["findings"]
        typer.echo(f"findings: {len(findings['new'])} new, {len(findings['resolved'])} resolved")
        typer.echo(f"Wrote {diff_file}")
        if redact:
            diff = written
    if not report:
        return
    shown = current
    if redact:
        names = names or Names(current)
        shown = redact_inventory(current, names)
    report_file = source.with_name("report.html")
    write_inspect_report(shown, current_sha, report_file, diff, redact)
    typer.echo(f"Wrote {report_file}")
    if pdf:
        try:
            render_pdf(report_file, report_file.with_name("report.pdf"))
        except PdfError as exc:
            typer.echo(f"error: {exc}. Print {report_file} from a browser instead.", err=True)
            raise typer.Exit(1) from None
        typer.echo(f"Wrote {report_file.with_name('report.pdf')}")


@app.command("import")
def import_inventory(
    inventory: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="inventory.json")],
    config: Annotated[
        Path | None,
        typer.Option("--config", exists=True, dir_okay=False, help="An existing ritvo.yaml."),
    ] = None,
    out: Annotated[
        Path, typer.Option("--out", dir_okay=False, help="Where to write the change request.")
    ] = Path(change_request_module.DEFAULT_NAME),
) -> None:
    """Write a draft change request from an inventory. It never edits ritvo.yaml."""
    try:
        loaded = load_inventory(inventory)
        existing = load_config(config, draft=True) if config is not None else None
        data = change_request_module.build(
            loaded,
            inventory.name,
            sha256_of(inventory),
            existing,
            config.name if config else None,
            sha256_of(config) if config else None,
        )
        change_request_module.write(data, out)
    except (InventoryError, ConfigLoadError, change_request_module.ImportError_) as exc:
        _fail(str(exc))
    proposed = data["proposed"]
    typer.echo(
        f"proposed: {len(proposed['agents'])} agents, {len(proposed['tools'])} tools; "
        f"unchanged: {data['unchanged']['agents']} agents, {data['unchanged']['tools']} tools"
    )
    typer.echo(f"{len(data['blocked_by'])} block approval until they are settled")
    typer.echo(f"Wrote {out}")
