# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Project governance: licence, notice, security policy, contributing guide, code of conduct, governance, support and trademark pages.
- Product requirements (`docs/PRD.md`), technical specification (`docs/SPEC.md`) and the first decision record, on why Ritvo sits below gateways.
- Python package skeleton with the `ritvo` CLI entry point (`ritvo --version`).
- Specification of the authority gap review (`docs/SPEC.md` section 8.1): 17 questions in five areas, the answers file, scoring and the one-page result.
- `ritvo review <answers.yaml>`: the authority gap review. Scores 17 answers in five areas and writes a self-contained one-page `review.html`. Example answers in `examples/review/answers.yaml`.
- Specification of the intake templates (`docs/SPEC.md` section 8.2): `agents.csv`, `tools.csv` and `people.csv`, their columns and validation.
- `ritvo diagnose --templates <dir>`: writes the blank intake templates and never overwrites a file. A reader validates filled-in templates for the diagnostic. Examples in `examples/intake/`.
- Specification of the inventory format (`docs/SPEC.md` section 4.8) and of registry exports from AWS Bedrock AgentCore and Google Vertex AI Agent Engine (section 7.3).
- `ritvo inspect --registry <platform>:<file>`: reads AWS Bedrock AgentCore and Google Vertex AI Agent Engine agent exports from files and writes `inventory.json`, with the findings `agent.no_owner` and `identity.shared_key_name`. Inventory models that reject another schema version, a missing field or an unknown field. Fictional example exports in `examples/inspect/`.
- `ritvo inspect --owners <agents.csv>`: the owner overlay. Sets `owner` and `owner_team` from an intake `agents.csv`, with `--registry` or on an existing inventory with `--inventory`, records each change in `manifest.owner_overlays`, and writes the result to `--out`. The inventory `schema_version` is now 1; a version 0 inventory is rejected with a message to run the inspector again. Example overlay in `examples/inspect/owners/`.
- Tools found in code: `ritvo inspect --code` records calls that act on the world (Kite orders, Stripe payments and refunds, email, Slack and Twilio messages) as tools with a proposed tier, works out which agents reach them through the project's imports, and raises `tool.destructive_unowned` for a high tier tool reached by an agent with no owner or by no known agent. It also finds agents that call a model API over plain HTTP. Inventory `schema_version` is now 2; a version 1 inventory is rejected with a message to run the inspector again.
- `ritvo inspect --code <dir>`: finds agents in Python source, one per file that imports an agent framework or model SDK, with the framework and the credential name it reads, and the names of environment variables from code and `.env.example` files. Source is parsed, never run; `.env` files are never opened; test and vendored folders are skipped. Adds `identity.shared_key_name` findings across every agent.
- `ritvo import-doa <matrix.csv>`: reads a delegation-of-authority matrix as the organisation keeps it, exported as CSV, in a wide or long layout. Proposes how to read it and asks to confirm each answer, saves the answers to `<name>.mapping.yaml` so later runs ask only about new rows (`--no-input` for scripts), and writes `<name>.draft.yaml` with approval bands per tool, ladders of roles, role holders from `people.csv`, unlinked decisions and problems. With `--intake`, decisions are linked to tools proposed from `tools.csv`. Never edits the matrix or `ritvo.yaml`. Fictional fixtures in `tests/fixtures/doa/`.
- `ritvo diagnose <dir>`: checks filled-in intake files and prints a summary, including agents with no owner and tools with no tier. Errors suggest fixes: mechanical fixes for column names, case and spaces in IDs, and hints for the closest fixed value, person, tool or column. `--fix` writes a corrected copy to `<dir>/corrected/` with the mechanical fixes applied and never changes the original files. A name or email address is never turned into an ID.
- `ritvo inspect --defaults` and `--config <client>:<file>`: config discovery (`docs/SPEC.md` section 7.1). Reads MCP servers from the configuration files of Claude Code, Claude Desktop, Cursor and VS Code in their well-known locations on macOS, Linux and Windows, or from files the operator names, and writes them to `mcp_servers[]`. Project files are found under `--project`. Server URLs keep scheme, host and port only, commands keep the executable name only, and `env` keeps key names only. Every location checked is listed in the manifest; unreadable files are listed and never echoed. Combines with `--registry` and `--owners`. Reads files only and never starts or contacts a server.
- The gap review's scoring contract (`docs/SPEC.md` section 8.1): `unknown` now scores `needs_validation`, a new level between `gap` and `partial`, instead of `gap`. Answers can carry a `basis` (`derived`, `observed` or `asserted`) and an `evidence` reference. Each area shows its evidence coverage, and an area whose answers are all asserted is capped at `partial`. The answers file is now `review_version: 1`; a version 0 file is still read, with a message, and is not rewritten.
- `ritvo inspect --report`: writes `report.html` beside the inventory, built from the inventory alone. One self-contained file with inline styles and script, the system font stack and no network requests. Four views (platform engineer, security, policy owner, auditor) and an all-views print mode, findings ranked by reach with what was seen, why it matters and the next step, unknown shown as unknown, a label and a shape on every status, light and dark themes, keyboard-operable tabs, and a starter control mapping. `--inventory <file> --report` renders a report from an existing inventory without changing it.
- `ritvo diagnose <dir> [--doa <file>] [--out <dir>]`: from valid intake files, and optionally the draft that `ritvo import-doa` wrote, writes `diagnosis/` with a draft `ritvo.yaml` (only what the files say, owners and tiers left `null` when not known, `ask` proposed for every tool but low tier), an `authority-matrix.csv` (one row for each agent and tool, safe to open in a spreadsheet), a self-contained `gap-report.html`, and `diagnosis.json`. Eight gap rules each give a known gap or a not-known result; an empty cell is never read as a gap, and a credential's name is never written. Specified in `docs/SPEC.md` section 8.5.
- `people.csv` may list a person on several rows, one role or several on each; the rows are merged and must agree on team and deputy. Roles in the draft `ritvo.yaml` list all their holders.
- `ritvo review --draft <inventory.json>`: drafts an answers file for `agents.inventory`, `agents.owner` and `agents.reach` from an inventory. The draft is a separate file marked `draft: true`, never written over a file, and refused by `ritvo review` until a person removes the line.
- `ritvo review --draft ... --previous <answers.yaml>`: additive re-run. Carries an answer forward only if the part of the inventory it rests on is unchanged (a per-question digest in the drafted evidence); other answers are carried as they are.
- `ritvo review --interview <answers.yaml>`: asks the questions still open with plain prompts (no model, no network) and records each as `asserted` in a new file.
- `ritvo init --questionnaire`: asks a short fixed set of questions, saves `questionnaire.yaml`, and writes a first draft `ritvo.yaml` with defaults per tier. `--no-input` drafts from a saved questionnaire. Example in `examples/init/`.
- Adapter contract v0.2: the message envelope and ten message types, canonical JSON (RFC 8785), fingerprints and request signing with HMAC (`ritvo/adapter_contract/`).
- The ledger: append-only SQLite with a hash chain, redaction before writing, `ritvo audit verify` and `ritvo audit export`. Tampering with a row fails verification.
- Secrets: the `secret://` reference, a get/set/delete interface, keyring, env_file and memory providers with one shared contract test suite, logged access by name, and a redactor.
- The `ritvo.yaml` loader with complete and draft files, and `examples/trading-demo/ritvo.yaml`.
- A test that the Governance OS and the enforcement side never import each other.
- Identity: token validation for RS256, ES256 and EdDSA with refusal codes, key sets fetched and cached, claims mapping, and the principal chain with scope widening handled by tier (`ritvo/enforcement/identity/`).
- The signed policy bundle: `ritvo.yaml` compiled to four Cedar policy sets, signed with Ed25519, verified and kept by the enforcement point, which refuses an older version (`ritvo/governance_os/routing/`, `ritvo/enforcement/bundles/`).
- The Cedar engine with a canary self-test that must pass before it is used, and the rule that a high tier tool always asks.
- The evaluation core shared by every enforcement point, with observe mode recording what enforce mode would have decided.
- The decision service: signed `POST /v1/events`, `GET /v1/bundles/latest` with an ETag, and `GET /v1/keys` (`ritvo/governance_os/service/`).
- A crude mock control plane that refuses or passes calls and writes the ledger (`ritvo/mock_control_plane/`).
- The MCP middleware for the official Python SDK: `protect(server, "ritvo.yaml")` adds it and `.remove()` undoes it. It evaluates `tools/call`, answers an ask or a deny with an error result carrying the escalation ID, and sends events to the decision service without waiting on it. Install with `pip install ritvo[mcp]`.
- `ritvo init --draft` (complete a draft for observe mode and make the signing key), `ritvo apply` (compile, sign and write the bundle and keys), `ritvo check` (config, secrets, bundle, engine, ledger).
- `ritvo demo` and `examples/mcp-demo`: an MCP server in observe mode with scripted calls, offline, showing what enforce mode would decide.
- `ritvo review --draft --ledger`: drafts `record.decisions` and `record.identity` from the ledger as observed answers.
- `ritvo inspect --connect <server-id>`: MCP introspection. Connects only to servers named on the command line and read by `--defaults` or `--config`, after a prompt per server or a consent file (`--consent`); spawning a stdio server runs its configured command only with that consent. Records the server's tools and whether it accepts an anonymous connection, and raises `mcp.no_auth`. Inventory `schema_version` is now 3; a version 2 inventory is rejected with a message to run the inspector again. Needs `pip install ritvo[mcp]`.
- `ritvo import <inventory.json>`: writes a draft change request (`change-request.draft.yaml`) from an inventory, optionally against an existing `ritvo.yaml`. It never edits policy.
- `ritvo inspect --compare <previous.json>`: compares with an earlier inventory, writes `inventory.diff.json` and shows the changes in the report.
- `ritvo inspect --redact`: hashes names and drops paths and commands in the report and the comparison.
- `ritvo inspect --pdf`: also writes `report.pdf` with a headless Chromium when one is installed.
- Grants: on approval the decision service mints a signed, single-use grant (Ed25519 compact JWS) bound to the request fingerprint, the principal and its token, the tool and the parameters, for the enforcement point that raised the ask. It is signed with its own key, separate from the bundle key; enforcement points trust only `grants.keys`.
- Asks: the decision service keeps asks in their own store, picks the ladder from the tool's approval bands or its tier, moves an unanswered ask up after each step's timeout, expires it at its TTL, joins retries of the same request and links a changed one to the open ask before it. Every change is written to the service's own ledger.
- Separation of duties: an agent's owner and the requester (matched through the new `people` section) cannot approve above the low tier; holders of the current or a later step may decide; a high approval needs a written rationale.
- The MCP middleware accepts a grant in `_meta` under `ai.ritvo/grant`, fetches and holds grants for the asks it raised, checks each one (signature, audience, request, expiry, single use) and records its use before the call runs. A grant it holds still works when the decision service is down.
- `ritvo serve` runs the decision service on a loopback or private address, with `/v1/decisions` for enforcement points and `/v1/asks` for approvers. `ritvo approver key <person>` makes an approver's key; `ritvo approve --list` and `ritvo approve <id> [--reject] [--rationale]` decide asks, signed with that key.
- `ritvo check` checks the grant key, that every ladder's roles have holders, a TTL shorter than its ladder, `people` issuers, and approver keys held by people with no role.
- Scenarios S11 to S21 of the conformance suite run in CI against the MCP middleware and the decision service (`tests/scenarios/`).
- Runtime dependency uvicorn (BSD-3-Clause).
- Supply chain controls for the Cedar engine: a hash-pinned `requirements.lock`, `pip-audit`, a CycloneDX SBOM, and a CI job that checks `cedarpy` against the official Cedar command line tool.
- Runtime dependencies cedarpy, cryptography, FastAPI, httpx, Jinja2, keyring, PyJWT, Pydantic, PyYAML and rfc8785 (all MIT, BSD or Apache-2.0).
- Continuous integration on Linux, macOS and Windows: lint, type check, tests, licence check, secret scan, wheel build and install test, CodeQL, and commit hygiene.
- Release workflow: on a `v*` tag, test, build, check that the tag matches the package version, attest build provenance, and publish to PyPI by trusted publishing after approval.

### Changed

- The escalation ID of an ask is now `esc-` and 12 hex characters over the request fingerprint and the principal digest, so the same request with a new token is a new ask. `decision.resolved` carries `escalation_id`, and the decision service refuses a message whose `source` is not the key that signed it.
- Version set to 0.0.1.dev0, a pre-alpha placeholder release that reserves the package name on PyPI.
- Spec 0.2-draft: separate `unknown` from `gap` with a `needs_validation` level, add answer provenance and evidence coverage, define drafted answers and assisted drafting.
- Spec 0.15-draft: add a `documented` basis to answer provenance, ranked below `observed` and `derived`, and cap an area at `partial` when none of its answered questions is `observed` or `derived`. Not built yet.
- PRD 0.2-draft: define phases 0 to 3 with purpose, deliverables, exit and status; add requirements for the scoring split, drafted answers, additive re-run, interview assistant, owner overlay and observe-derived proposals; correct the gap review to 17 questions. Spec 0.3-draft: add section 14 mapping phases to spec sections with build status.
- Spec 0.4-draft: define the owner overlay (`ritvo inspect --owners`), add `manifest.owner_overlays`, bump inventory schema_version to 1.
- Spec 0.5-draft: confirm the scoring contract rules. A `review_version` 0 answers file is read with `unknown` as `needs_validation`, and an area whose answers are all `asserted` is capped at `partial`.
- Spec 0.6-draft: define config discovery (`ritvo inspect --defaults`, `--config`, `--project`) for Claude Code, Claude Desktop, Cursor and VS Code, with paths checked against each client's documentation; MCP server URLs keep scheme, host and port only.
- Spec 0.7-draft: write down the config discovery rules the first build relies on (option rules, unset `APPDATA`, field parsing, manifest order and counts, strict JSON, partly unreadable files, server order, terminal output, the `--out` guard); add comments in config files to the open items; bring the phase 0 build status up to date.
- PRD draft v0.4: bring the phase 0 status up to date with what is built.
- Spec 0.8-draft: agree and define the help text and remedy hints for registry exports (section 7.3); `ritvo inspect` no longer described as needing `--registry`. PRD draft v0.5: export help moved to built.
- Spec 0.9-draft: define `ritvo diagnose <dir>` (section 8.2): the intake check and summary, suggested fixes and the corrected copy written by `--fix`. PRD draft v0.6: the intake wiring moved to built.
- Spec 0.10-draft: define the delegation-of-authority import (section 8.4) and approval bands per tool in `ritvo.yaml` (section 4.1). PRD draft v0.7: DoA import specified.
- Spec 0.11-draft: the DoA import rules the first build relies on (section 8.4). PRD draft v0.8: DoA import built.
- Spec 0.12-draft: define the code and environment scan (section 7.5). PRD draft v0.9: code scan built.
- Spec 0.13-draft: tools found in code, reach, HTTP model calls, inventory schema_version 2, and `tool.destructive_unowned` (sections 4.8, 7, 7.4, 7.5). PRD draft v0.10.
- Spec 0.19-draft and 0.20-draft: define and build the phase 0 close-out (sections 8.1, 8.3, 8.6, 8.7). PRD draft v0.14: phase 0 built. The `documented` basis now caps an area at `partial` when no answer is observed or derived.
- Spec 0.17-draft and 0.18-draft: define and build drafted answers (section 8.3); `escalation.expiry`, `policy_change.second_person`, `policy_change.owners` and `policy_change.versioning` move from Derive to Ask because an inventory holds no source for them. PRD draft v0.13.

[Unreleased]: https://github.com/Ritvo-ai/ritvo/commits/main
