# Ritvo

Ritvo is an open-source authority layer for AI agents. When an agent asks to do something its bindings do not clearly allow, Ritvo decides who may approve it, escalates along named roles, enforces separation of duties, and keeps the evidence in a tamper-evident ledger.

The name comes from the Sanskrit *ṛta*, the right order of things.

## Status

**Early, pre-alpha.** The `ritvo` package on PyPI (version 0.0.1.dev0) is a placeholder that reserves the name. It contains only the `ritvo --version` command and no features. Nothing here is ready for production use. Interfaces, file formats and commands will change without notice until the first feature release, v0.1. See [CHANGELOG.md](CHANGELOG.md) for what exists today.

## Where Ritvo sits

Gateways sit between an agent and its tools. Ritvo sits below them, next to the resource, and above them as the policy authority:

- **Enforcement points** run next to the resource. The first is middleware inside your own MCP server, added with one library call and removed the same way. They work behind any gateway, or none.
- **The Governance OS** publishes signed policy bundles to enforcement points, resolves asks along escalation ladders, and mints single-use grants. It never touches a live call.
- **The inspector** (`ritvo inspect`) is a local, read-only scan of the MCP servers and agent frameworks you name. It writes an inventory and a report; it sends nothing anywhere.
- **The diagnostic** (`ritvo review`, `ritvo diagnose`) reads files and writes a gap report and a draft `ritvo.yaml`. It never connects to anything.

The design is in [docs/PRD.md](docs/PRD.md) (what and why) and [docs/SPEC.md](docs/SPEC.md) (behaviour and interfaces). Why Ritvo is not a gateway is recorded in [docs/decisions/0001-below-the-gateway.md](docs/decisions/0001-below-the-gateway.md).

## Non-goals

- **Not a gateway.** No key issuance, budgets, provider proxying or tool allow lists. Those are well served elsewhere.
- No credential custody, no TLS interception, no autonomy scoring, no agent-authored intent.
- Not multi-tenant SaaS. One instance per organisation, plus the library inside that organisation's own MCP server.
- No vertical policy content.
- Not a security scanner for prompt injection or malicious tool descriptions.

## Quick start

The first working command is the authority gap review. To install from source:

```sh
git clone https://github.com/Ritvo-ai/ritvo.git
cd ritvo
python3.12 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
ritvo --version
```

### Try the MCP middleware

An MCP server on the official Python SDK takes Ritvo with one line, and loses it with one:

```python
protection = protect(server, "ritvo.yaml")  # observe mode: nothing is blocked
protection.remove()  # back to how it was
```

To watch it work, offline and in about two seconds, from a clone:

```sh
pip install -e ".[mcp]"
ritvo demo examples/mcp-demo
```

It runs a small MCP server with scripted calls, shows for each one what *enforce* mode would have decided (allow, ask or deny, and why), checks the ledger, and prints the gap-review answers that the record supports. It then resolves one ask in *enforce* mode on a throwaway copy: the order is refused pending approval, the agent's owner is refused as approver, a scripted approver (no person) approves, and the same call runs. The identity provider, keys and tokens are made for the run and thrown away. See [docs/SPEC.md](docs/SPEC.md) sections 5.12, 6.5 and 6.6, and `examples/mcp-demo/`. To use it on your own server: `ritvo diagnose` or `ritvo init --questionnaire` gives a draft `ritvo.yaml`; `ritvo init --draft ... --issuer ... --audience ... --jwks-url ...` completes it; `ritvo apply` signs a bundle; `ritvo check` checks the setup.

### Authority gap review

Answer 17 questions about how your organisation governs its agents, then score them:

```sh
cp examples/review/answers.yaml my-answers.yaml   # edit the answers
ritvo review my-answers.yaml
```

`ritvo review` prints one line per area and writes `review.html` beside the answers file: a one-page, self-contained result that works offline and prints on one page. It reads the one file and connects to nothing. Keep real answers out of public repositories. The questions and scoring are in [docs/SPEC.md](docs/SPEC.md) section 8.1.

### Intake templates

Record your agents, the tools they use and the people who own and approve them, for `ritvo diagnose`:

```sh
ritvo diagnose --templates intake/   # writes blank agents.csv, tools.csv and people.csv
```

Fill them in with a spreadsheet; `examples/intake/` shows them filled in for a fictional organisation. An empty cell means not known. The command never overwrites a file. Filled-in templates are client data: keep them out of public repositories. The columns are in [docs/SPEC.md](docs/SPEC.md) section 8.2. How the templates fit with the other commands is in the workflow below.

## Workflow

Every command below reads files and writes files. None connects to a platform or an MCP server, and nothing is sent anywhere. Inventories, intake files and answers for a real organisation are client data: keep them out of public repositories. Each command prints what it wrote. Run `ritvo <command> --help` for every option.

The steps run in this order. Step 4 is optional.

**1. Find what exists.** `ritvo inspect` reads one or more sources and writes `inventory.json`, with a manifest of every file it read. Sources can be combined in one run:

```sh
ritvo inspect --defaults                                      # MCP servers in the configs of Claude Code, Claude Desktop, Cursor and VS Code
ritvo inspect --config cursor:path/to/mcp.json                # one config file
ritvo inspect --code ./my-agents                              # Python source: agents, the tools they call, environment variable names
ritvo inspect --registry agentcore:agentcore-runtimes.json    # a platform's agent export
```

Source is parsed, never run. `.env` files are never opened and environment values are never read. For a platform export, `ritvo inspect --help` lists the command that produces the file. The run prints how many agents have no owner, how many credential names are shared, and how many high tier tools are reached by an agent with no owner. The format is in [docs/SPEC.md](docs/SPEC.md) section 4.8 and the sources are in section 7.

Add `--report` to any of these runs to also write `report.html` beside the inventory. It is built from the inventory alone and is one file that opens offline: a view each for the platform engineer, security, the policy owner and the auditor, and an all-views mode for printing. To make a report from an inventory you already have, run `ritvo inspect --inventory inventory.json --report`; the inventory is not changed. The report is described in [docs/SPEC.md](docs/SPEC.md) section 7.2.

**2. Record who owns what.** Write the blank intake templates, fill them in, then check them:

```sh
ritvo diagnose --templates intake/    # blank agents.csv, tools.csv, people.csv
ritvo diagnose intake/                # counts, and a suggested fix for each error
ritvo diagnose intake/ --fix          # writes a corrected copy to intake/corrected/
```

`--fix` applies mechanical fixes only and never changes your files. The `agent_id` values in `agents.csv` must match the IDs in the inventory. A person who holds several roles can be listed on several rows of `people.csv`; the rows are merged.

**3. Merge the owners into the inventory.**

```sh
ritvo inspect --inventory inventory.json --owners intake/agents.csv --out inventory-owned.json
```

The inventory you name is never changed. Each owner set from the file is recorded in the manifest, and a row that matches no agent is reported and not used. The findings are worked out again.

Add `--report` to write a report from the merged inventory.

**4. Optional: read a delegation-of-authority matrix.** Export your own matrix as UTF-8 CSV, in a wide or long layout:

```sh
ritvo import-doa matrix.csv --intake intake/
```

It proposes how to read the sheet and asks you to confirm each answer, saves the answers to `matrix.mapping.yaml`, and writes `matrix.draft.yaml` with approval bands per tool and the roles that hold them. Later runs ask only about new rows; `--no-input` asks nothing. It never edits the matrix or any policy file. See [docs/SPEC.md](docs/SPEC.md) section 8.4.

**5. Draft the policy and find the gaps.** With valid intake files, and the draft from step 4 if you have one:

```sh
ritvo diagnose intake/ --doa matrix.draft.yaml    # --doa is optional
```

It writes `intake/diagnosis/` (or the folder you give with `--out`) with four files: `ritvo.draft.yaml`, a partial draft that holds only what your files say; `authority-matrix.csv`, one row for each agent and tool; `gap-report.html`, one file that opens offline; and `diagnosis.json`, which the others are built from. Eight rules each report a known gap or *not known*, and an empty cell is never read as a gap. The draft proposes an ask for every tool except low tier, and approves nothing. The files are client data: keep them out of public repositories. See [docs/SPEC.md](docs/SPEC.md) section 8.5.

**6. Score the result.** Answer the 17 questions and run the gap review, as in the first section above:

```sh
ritvo review my-answers.yaml
```

Where you have an inventory, draft the answers it supports instead of typing them:

```sh
ritvo review --draft inventory.json        # writes answers.draft.yaml; never over a file
```

The draft covers `agents.inventory`, `agents.owner` and `agents.reach`, each with its basis and the inventory's hash. It is a proposal: read it, change what is wrong, remove the `draft: true` line, add the other answers by hand, then run `ritvo review`. A draft is refused until the line is removed. See [docs/SPEC.md](docs/SPEC.md) section 8.3.

After a rescan, carry forward what a person already settled:

```sh
ritvo review --draft new/inventory.json --previous my-answers.yaml
```

An answer is carried only if what it rests on is unchanged; a changed one is drafted again and listed. Then ask for what is still open, one question at a time, without any model or network:

```sh
ritvo review --interview my-answers.yaml    # writes my-answers.interview.yaml; answers are recorded as asserted
```

An assistant can run the same interview as an agent that Ritvo governs: see `examples/interview-agent`.

No intake files yet? Answer a short questionnaire for a first draft `ritvo.yaml` with defaults per tier:

```sh
ritvo init --questionnaire                   # saves ritvo-init/questionnaire.yaml and ritvo-init/ritvo.draft.yaml
ritvo init --questionnaire --no-input        # draft from a saved or hand-written questionnaire.yaml
```

See [docs/SPEC.md](docs/SPEC.md) sections 8.6 and 8.7, and `examples/init/questionnaire.yaml`.

To try steps 1 to 3 and 5 on fictional data from a clone:

```sh
ritvo inspect --registry agentcore:examples/inspect/agentcore-runtimes.json --report
ritvo inspect --inventory inventory.json --owners examples/inspect/owners/agents.csv --out inventory-owned.json
ritvo diagnose examples/intake --out diagnosis
```

The first command writes `inventory.json` and `report.html`; open the report in a browser. The example owners file has one row that matches no agent, so the second command prints one warning. The third writes the four files of step 5 to `diagnosis/`.

**Not built yet:** phase 3: precedent and governed policy change with sign-off. The phases are in [docs/PRD.md](docs/PRD.md) section 7.

## Getting help

See [SUPPORT.md](SUPPORT.md). Report security issues privately as described in [SECURITY.md](SECURITY.md), never in a public issue.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Every commit needs a DCO sign-off. Please read the [Code of Conduct](CODE_OF_CONDUCT.md).

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). The name Ritvo is covered by [TRADEMARK.md](TRADEMARK.md).
