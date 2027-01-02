# Ritvo — Technical Specification

Version 0.40-draft · 2 January 2027 · Licence: Apache-2.0

The words MUST, SHOULD and MAY are used as in RFC 2119. Items marked (verify) are unconfirmed and must be checked before they are relied on. Where this spec and any other project document differ, this spec wins; raise the difference rather than guess. Changes to this spec are recorded in Appendix A, which is append-only.

## 1. Scope

This spec defines the behaviour and interfaces of Ritvo v0.x: the Governance OS, the enforcement side (MCP-server middleware and the mock control plane), the adapter contract, the inspector, the diagnostic toolkit, the ledger and the CLI. It does not define a gateway, credential custody, a hosted service or vertical policy content.

## 2. Terms

| Term | Meaning |
| --- | --- |
| Principal chain | Who a request is for and through whom: subject, actor, hops, scopes, mode, owner |
| Subject | The end user on whose behalf an agent acts; may be absent |
| Actor | The agent making the call |
| Owner | The registered human or team accountable for an agent |
| Accountable human | The subject if present, otherwise the owner |
| Boundary | Where identity is handed off: `edge`, `mcp` or `data` |
| Enforcement point | Code next to a resource that evaluates a bundle and enforces the result |
| Tool | An upstream plus an action pattern, for example `broker.order` = `POST /orders/*` |
| Binding | agent × tool → `allow`, `ask` or `deny`, with limits, a tier and an owner team |
| Tier | `low`, `medium` or `high` risk |
| Ask | A request that is neither a clean allow nor a deny and needs a human decision |
| Grant | A signed, single-use, fingerprint-bound approval |
| Fingerprint | SHA-256 over the canonical form of the accountable human, actor, tool, action and parameters |
| Bundle | A signed, versioned set of compiled policy that an enforcement point evaluates locally |
| Inventory | A file describing the agents, tools, MCP servers and identity settings found in an estate |

## 3. Components and boundaries

| Package | Responsibility |
| --- | --- |
| `governance_os` | routing, escalation, roles, grants, precedent, policy change, authority diff, metrics |
| `enforcement/mcp_middleware`, `identity`, `bundles` | token validation, principal chain, local bundle evaluation, grant checks |
| `mock_control_plane` | test harness only: registry, binding check, hold and release, failure injection |
| `adapter_contract` | message schemas, versioning, signing, idempotency |
| `adapters` | one folder per attachable gateway; `mock` first |
| `connectors/registry` | read-only import of a client's agent directory or exports |
| `inspector` | local read-only scan that writes `inventory.json` |
| `diagnostic` | gap review and diagnostic over files; never connects |
| `ledger`, `secrets`, `config`, `cli`, `ui` | shared infrastructure |

Rules:

- `governance_os` and the enforcement side (`enforcement`, `mock_control_plane`, `adapters`) MUST NOT import each other's internals. They share `adapter_contract`, `ledger`, `secrets` and `config`.
- `inspector` MUST NOT import `governance_os`. It writes a file; `ritvo import` reads it.
- `diagnostic` MUST NOT make network calls.
- The Governance OS never touches a live call. It publishes bundles, resolves asks and mints grants.

## 4. Data model

Examples are shown in YAML for readability. The wire format for messages, bundles, grants and inventories is JSON.

### 4.1 ritvo.yaml

```yaml
mode: observe                  # observe | enforce
profile: local                 # local | cloud
enforcement:
  - id: demo-mcp
    type: mcp_middleware       # mcp_middleware | mock | adapter:<name>
    boundary: mcp              # edge | mcp | data
identity:
  issuers:
    - name: corp-idp
      jwks_url: secret://corp-idp/jwks
      audience: demo-mcp
  claims_map: { subject: sub, actor: act.sub, scopes: scope }
  unattended: require_owner    # require_owner | allow
secrets:
  backend: keyring             # keyring | env_file | memory
agents:
  - id: acme.research
    owner: alice
    owner_team: research
tools:
  - id: broker.order
    match: { method: POST, path: /orders/* }
    tier: high
    approval_ttl_minutes: 15
    approvals:                 # optional; value bands from a delegation of authority (8.4)
      parameter: order_value
      currency: EUR
      bands:
        - up_to: 10000
          ladder: [desk_head, head_of_trading, cro]
        - up_to: 50000
          ladder: [head_of_trading, cro]
        - ladder: [cro]        # no up_to: everything above the last bound
bindings:
  - agent: acme.research
    tool: broker.order
    decision: ask              # allow | ask | deny
    limits: { max_order_value: 50000 }
    owner_team: risk
policy_sections:
  - id: trading
    signoff: [risk, security]
roles:
  policy_author: alice
  escalation_reviewer: bob
  cool_off_minutes: 60
ladders:
  high: [category_owner, finance]    # ordered roles; each with a timeout
  timeout_minutes: 30
people:                        # optional; which token subjects are which person (5.4)
  - id: alice
    subjects: [{ issuer: corp-idp, id: u-1842 }]
grants:                        # optional; the enforcement point's grant files (4.5)
  path: ritvo-grants.db
  keys: ritvo-grant-keys.json
service:                       # optional; the decision service (6.2)
  host: 127.0.0.1
  port: 8740
  asks: ritvo-asks.db
  ledger: ritvo-service-ledger.db
  inventories: ritvo-inventories
  approver_keys: ritvo-approver-keys.json
  passkeys: ritvo-passkeys.db   # the passkeys of approvers (6.7)
  rp_id: localhost              # the passkey relying party ID (6.7)
  origin: http://localhost:8740 # where the approvals page is reached (6.7)
  notify:                       # optional; one webhook for pending asks (6.8)
    url: secret://ritvo/notify/url
    key: secret://ritvo/notify/key
```

`service.origin` is where an approver's browser reaches the approvals page. It is `https://<host>[:<port>]`, or `http://localhost[:<port>]`, and defaults to `http://localhost:<port>`; it is also the base of the page link in a notification. `service.rp_id` is the passkey relying party ID; it MUST equal the host of `origin` or be a parent domain of it, and defaults to `localhost`. `service.notify` has two `secret://` references, `url` and `key`; a value that is not a reference is refused (section 6.8).

Constraints: every agent MUST have an `owner` when `mode` is `enforce`. Config values that are secrets MUST be `secret://` references. `ritvo check` MUST reject a file that violates these.

Approval bands (`tools[].approvals`): a tool MAY carry value bands that name who approves an ask according to the value of one request parameter. `parameter` names that parameter; `currency` is an ISO 4217 code or null. `bands` are in ascending order of `up_to`; each `up_to` is a number, inclusive; only the last band has no `up_to`, and it covers every value above the bound before it. Each `ladder` is an ordered list of roles, as in `ladders`. A tool with `approvals` uses the band's ladder in place of the tier ladder; the tier still sets the rules of section 5.3, and section 5.4 applies unchanged. When a request does not carry the parameter, or carries one that is not a number, the last band applies. Bands are drafted by `ritvo import-doa` (section 8.4) and are used by the ask path in phase 2.

Roles, agent mode and drafts. `roles` maps a role name to a list of person IDs; a single ID is read as a list of one. `agents[].mode` is `attended`, `unattended` or `both`. A draft written by `ritvo diagnose` (section 8.5) may hold a `null` `tier` for a tool whose tier is not known; `ritvo check` rejects it in a file that is to be used, and such a tool is treated as needing a decision, never as `low`.

Loading. `ritvo.yaml` is read as YAML into the shape above and validated before anything uses it. An unknown field is an error. An error names the field path and never echoes a value, except an ID shortened to 40 characters. A file is complete or a draft.

- A complete file (the default when it is loaded) has `mode`, `profile`, at least one `enforcement` entry, `identity`, `secrets`, `roles` and `ladders`. `agents`, `tools`, `bindings` and `policy_sections` default to empty. Every tool has a `tier` and every agent has `owner` when `mode` is `enforce`.
- A draft (what `ritvo diagnose` and `ritvo init --questionnaire` write) may leave out any section, and may hold a `null` `tier`, `owner` or `owner_team`.
- Both: IDs follow the rule of section 8.2 and are unique within `enforcement`, `agents` and `tools`. A binding names an agent and a tool that are in the file. `decision` is `allow`, `ask` or `deny`. `limits` maps names to numbers. `tools[].match` has a `method` and a `path`. `approval_ttl_minutes` is a whole number of at least 1. Approval bands follow the rule above: ascending `up_to`, only the last without one, at least one band. `roles` maps a role name to a list of person IDs (a single ID is a list of one) and may hold `cool_off_minutes`, a whole number of at least 1. `ladders` maps `low`, `medium` and `high` to lists of role names and may hold `timeout_minutes`, a whole number of at least 1. Whether every role in a ladder has a holder is a check of `ritvo check`, not of loading.
- Secrets. A key whose name contains `token`, `secret`, `password`, `passwd`, `api_key`, `apikey` or `private_key`, ignoring case and except a key ending `_ref`, with a non-empty string value that does not start with `secret://` is an error. The error names the key path, never the value. `identity.issuers[].jwks_url` is a `secret://` reference, an `https://` URL, or for development a `file://` path. `identity.issuers[].issuer` is the `iss` claim of that issuer's tokens, and is the issuer's `name` when it is left out.
- Claims maps. `claims_map` maps `subject`, `actor` and `scopes`, and optionally `actor_platform`, each to a dotted path into the token's claims, for example `act.sub`; no segment is empty. `identity.claims_map` is the default for every issuer, and `issuers[].claims_map` replaces it for that issuer. Every issuer must have one, from one place or the other.
- `ledger.path` is optional: where the ledger (section 4.7) is kept, `ritvo-ledger.db` by default.
- `bundle.path` is optional: where an enforcement point reads and keeps its signed bundle (section 4.6), `ritvo-bundle.json` by default. `bundle.keys` is optional: the JWK set of the keys it trusts to sign bundles, `ritvo-keys.json` by default. An enforcement point trusts no key that is not in that file; the keys the service publishes at `/v1/keys` are how an operator fills it in.
- `decision_service` is optional: `url` (`https://`, or `http://` for localhost only), `key_id` (an ID) and `key` (a `secret://` reference to the HMAC key that signs requests, section 6.1). An enforcement point that has one fetches its bundle and sends its events there.
- `fail_open_low` is optional, `false` by default. When `true`, a `low` tool passes when the enforcement point has no usable bundle or cannot reach the decision service (section 5.6).
- `identity.jwks_leeway_seconds` is optional, 60 by default; the clock leeway when a token's expiry and not-before are checked (section 5.10).
- `people` is optional: a list of persons, each an `id` (a person ID, as used in `roles` and `agents[].owner`) and `subjects`, a list of `{issuer, id}` where `issuer` is the `name` of a configured issuer and `id` a subject claim. A subject is listed under at most one person. Section 5.4 uses it.
- `grants` is optional. `grants.path` is where an enforcement point keeps the grants it holds, the grants it has used and the asks it waits on, `ritvo-grants.db` by default. `grants.keys` is the JWK set of the keys it trusts to sign grants, `ritvo-grant-keys.json` by default. It is a different file from `bundle.keys`: a bundle key never verifies a grant, and a grant key never verifies a bundle.
- `service` is optional: the decision service (section 6.2). `host` is `127.0.0.1` by default and MUST be a loopback or private (RFC 1918 or RFC 4193) address; `port` is 8740 by default. `asks` is its ask store, `ritvo-asks.db` by default. `ledger` is its own ledger, `ritvo-service-ledger.db` by default, kept apart from an enforcement point's `ledger.path`. `approver_keys` is the JWK set of the approvers' public keys, `ritvo-approver-keys.json` by default. `inventories` is the folder where it keeps what enforcement points report, `ritvo-inventories` by default.

### 4.2 Principal

```yaml
principal:
  mode: attended               # attended | unattended
  subject: { id: u-1842, issuer: corp-idp }   # null when unattended
  actor: { id: acme.research, platform: agentcore }
  owner: alice
  chain:
    - boundary: edge
      audience: agent-platform
      scopes: [orders:read, orders:write]
      token_ref: sha256:9b1c...
    - boundary: mcp
      audience: demo-mcp
      scopes: [orders:read, orders:write]
      token_ref: sha256:41e7...
```

- Scopes MAY narrow along `chain` and MUST NOT widen. A widening hop is flagged, logged and handled per tier.
- `token_ref` is a hash or identifier. A raw token MUST NOT be stored, logged or forwarded.
- In `unattended` mode `subject` is null and `owner` MUST be set, or the request is refused when `identity.unattended` is `require_owner` in enforce mode.

### 4.3 Binding evaluation

Evaluation order for a request after the principal is built:

1. Match the tool by upstream and action pattern. No match: treat as an unknown tool (observe: allow and log as a registration candidate; enforce: deny and emit `call.denied`).
2. Find bindings for the actor and tool. None: an authority gap (observe: allow and log; enforce: deny and emit `call.denied`).
3. Apply `deny` first, then parameter limits, then `ask`, then `allow`. A parameter beyond a limit becomes an ask for `medium` and `high` tiers and a deny for `low`.
4. Evaluate ask-triggers (section 5.3).

Evaluation with Cedar. The bundle carries four Cedar policy sets (section 4.6) and the entities they refer to. The engine answers a question of the form "does this set permit this request?" for each set in turn, and the outcome is the first that does:

1. `deny`: the request is denied.
2. `over_limit`: a binding matches but a parameter is beyond a limit. The outcome is ask for a `medium` or `high` tool and deny for a `low` tool.
3. `ask`: the request is an ask.
4. `allow`: the request is allowed.
5. None permits it: there is no binding, an authority gap (step 2 above).

The request is `principal` `Agent::"<actor.id>"`, `action` `Action::"call"` and `resource` `Tool::"<tool id>"`. The entities are each agent, with its `owner_team` as a parent `Team::"<team>"`, and each tool with its `tier`. The context is `{"mode": "attended" | "unattended", "scopes": [<strings>], "widened": <bool>, "params": {<name>: <integer>}}`. A parameter that is a whole number or a float goes into `params`, a float rounded up (a limit is an upper bound, so the more cautious reading is the larger value); any other value is left out. A limit named `max_<name>` bounds the parameter `<name>`, rounded down when the limit is not whole. A parameter that is left out, or missing, is not within its limit. The engine's answer is `Allow` or `Deny`; any other answer, including `NoDecision`, an exception, or a policy that does not parse, is an engine error (section 5.9).

### 4.4 Fingerprint

`fingerprint = "sha256:" + hex(SHA-256(JCS(input)))`, where JCS is RFC 8785 JSON canonicalisation (section 4.9) and `input` is the object `{"accountable_human": {"id", "issuer"}, "actor": <actor.id>, "tool": <tool>, "action": <action>, "parameters": <parameters>}`. The accountable human is the subject, `{"id": subject.id, "issuer": subject.issuer}`, when there is one, and otherwise the owner, `{"id": owner, "issuer": null}`. If there is neither, it is `{"id": null, "issuer": null}` and the request is flagged `no_accountable_human`. Absent parameters are `{}`. The same agent acting for two users MUST produce two fingerprints.

`parameter_hash` is `"sha256:" + hex(SHA-256(JCS(parameters)))`. `principal_digest` is the same over the principal object of section 4.2, `token_ref` values included.

### 4.5 Grant

A compact JWS signed with Ed25519. Header: `alg: EdDSA`, `kid`. Payload:

```yaml
grant_id: g-7f3a
request_fingerprint: sha256:ab12...
principal_digest: sha256:77de...
tool: broker.order
parameter_hash: sha256:0c9d...
approver: bob
ladder_step: 1
issued_at: 2026-10-13T10:42:00Z
expires_at: 2026-10-13T10:57:00Z
audience: demo-mcp            # the enforcement point
single_use: true
```

Enforcement points hold public keys only. A grant is valid only if the signature verifies, the audience matches, the fingerprint matches the presented request, it has not expired, and it has not been used. Used grants MUST be recorded durably before the call executes.

Minting. The decision service mints a grant when an ask is approved (section 5.2). It signs with the grant signing key, kept in the secrets store as `secret://ritvo/grant-signing-key` (the 32-byte Ed25519 seed, base64url without padding), which is a different key from the bundle signing key. Its key ID is `grt-` and the first 8 hex characters of the SHA-256 of the public key. The JWS header is `{"alg": "EdDSA", "kid": <key ID>, "typ": "ritvo-grant"}`. The header and payload segments are compact JSON with sorted keys, base64url without padding; the signature covers the two segments as sent. In the payload:

- `grant_id` is `g-` and 16 random hex characters.
- `request_fingerprint`, `principal_digest`, `tool` and `parameter_hash` are those of the ask (section 4.4). `principal_digest` covers the `token_ref` of each hop, so a grant binds to the token that raised the ask: the same person and agent with another token cannot use it (decision of 30 November 2026).
- `approver` is the approver's person ID and `ladder_step` the 1-based step of the role they approved under (section 5.4).
- `issued_at` is the time of approval and `expires_at` is `issued_at` plus the tool's `approval_ttl_minutes`, 15 if it has none. Times are RFC 3339 in UTC, ending `Z`, in whole seconds.
- `audience` is the `source` of the `ask.requested` that opened the ask: the enforcement point that raised it.
- `single_use` is `true`.

Checking. An enforcement point checks a grant against the request it is presented with, in this order, and the first failure is the reason it is refused:

| Code | When |
| --- | --- |
| `grant_malformed` | It is not a compact JWS, the header is not as above, or the payload does not have the fields above with their types |
| `grant_bad_signature` | `kid` is not in `grants.keys`, or the signature does not verify |
| `grant_wrong_audience` | `audience` is not this enforcement point's `enforcement[0].id` |
| `grant_mismatch` | `request_fingerprint`, `principal_digest`, `tool` or `parameter_hash` differs from the request's |
| `grant_expired` | The time is at or after `expires_at`. No leeway |
| `grant_used` | `grant_id` is already recorded as used |

A grant that passes is recorded as used in `grants.path` (one row per `grant_id`, written and committed before the call runs). If that write fails for any reason other than the `grant_id` being there already, the call is refused with `grant_store_unavailable` whatever its tier (section 5.6).

### 4.6 Bundle

```yaml
bundle:
  policy_version: 42            # monotonically increasing integer
  issued_at: 2026-10-13T10:00:00Z
  cedar:                        # four policy sets, as Cedar text
    deny: "<policies>"
    over_limit: "<policies>"
    ask: "<policies>"
    allow: "<policies>"
  entities: [ ... ]             # Cedar entities in JSON: agents with their team, tools with their tier
  tools: [ { id: broker.order, tier: high, approval_ttl_minutes: 15 } ]
  bindings: [ { id: b-1, agent: acme.research, tool: broker.order, decision: ask, limits: { max_order_value: 50000 } } ]
  ask_trigger_rules: [ { id: tier, enabled: true }, { id: novelty, enabled: false } ]
  fail_modes: { low: closed, medium: closed, high: closed }
  max_age_minutes: 60
signature: { key_id: gos-1, alg: EdDSA, value: "<base64url>" }
```

The file or message holds `bundle` and `signature`. The signature is Ed25519 over the canonical JSON (section 4.9) of `bundle`. The Governance OS signs with a key it holds in the secrets store (section 4.10) as `secret://ritvo/bundle-signing-key`: the 32-byte seed, base64url without padding. Enforcement points hold public keys only, published as a JWK set of `OKP` / `Ed25519` keys, each with a `kid` (section 6.2).

An enforcement point MUST verify the signature against a key it trusts, and MUST refuse a bundle that does not verify, or one with a lower `policy_version` than the one it holds. A bundle is stale `max_age_minutes` after the later of its `issued_at` and the last time the decision service confirmed it; the confirmation is a signed answer from the service (section 6.2), so a bundle that the service keeps confirming never goes stale, and with no decision service set only `issued_at` counts, which is why `ritvo apply` has to be run again within `max_age_minutes` there. What a stale bundle does is in section 5.6. A confirmation belongs to the bundle it was given for; a different bundle starts with none. A binding's `id` is `b-<n>`, numbered from 1 in the order of `bindings` in `ritvo.yaml`. `fail_modes.low` is `open` only when `fail_open_low` is `true`.

The Governance OS compiles the bundle from a complete `ritvo.yaml` (section 4.1). For each binding it writes one policy, `permit(principal == Agent::"<agent>", action == Action::"call", resource == Tool::"<tool>")`, into the set for its decision (`deny`, `ask` or `allow`). A binding with limits has, on its `allow` and `ask` policies, `when { context.params has <name> && context.params.<name> <= <limit> }` for each limit and, in `over_limit`, the same policy with `unless` over all of its limits. A `deny` binding has no limits. Every policy carries the annotation `@id("b-<n>")`.

### 4.7 Ledger event

Fields, all required, `null` where they do not apply: `event_id`, `timestamp`, `type`, `principal` (subject, actor, chain, mode; null for an event with no request, such as a policy change), `boundary`, `tool`, `action`, `parameter_fingerprint`, `policy_version`, `binding_id`, `mode` (`observe` or `enforce`), `decision`, `would_decide` (the decision enforce mode would have made, in observe mode), `triggering_rule`, `flags`, `approver`, `approval_or_grant_ref`, `outcome`, `latency_ms`, `prev_hash`, `hash`.

- `type` is one of `decision`, `escalation`, `resolution`, `grant`, `policy_change`, `key` or `admin`. `decision` and `would_decide` are `allow`, `deny` or `ask`, or `approved`, `rejected` or `expired` for a resolution. `flags` is a list of short IDs, for example `scope_widened` or `no_accountable_human`. `parameter_fingerprint` is the fingerprint of section 4.4; the ledger holds no parameters.
- `hash` is the 64 lower-case hex characters of `SHA-256(prev_hash || JCS(entry_without_hash))`, where `prev_hash` is the previous entry's `hash` as its 64 lower-case hex characters, written as ASCII, and `entry_without_hash` is the event with `prev_hash` set. The first entry has a `prev_hash` of 64 zeros.
- Storage is one SQLite table with an increasing `seq`, a unique `event_id` and the entry as canonical JSON. The store MUST reject UPDATE and DELETE with triggers. Appending an `event_id` that is already in the ledger writes nothing and returns the entry already there, so a retried message is idempotent. Appends are serialised, so two writers never share a `prev_hash`.
- Redaction runs before hashing. A mapping key whose name contains `token`, `secret`, `password`, `passwd`, `authorization`, `api_key`, `apikey`, `cookie` or `private_key`, other than one ending `_ref`, has its value replaced by `[redacted]`. A string that looks like a JWT (`eyJ` and two more base64url segments), that starts with `Bearer `, or that contains a registered secret value (section 4.10) of 4 or more characters has that part replaced by `[redacted]`. An email address in a string is replaced by `[email]`. Redaction is a second line of defence: the schema holds no tokens and no parameters to begin with.
- `ritvo audit verify` recomputes every hash, and checks that `seq` has no gaps, that each `prev_hash` is the entry before it, and that each row's `event_id` matches its entry. It exits 0 and prints the number of entries, or exits non-zero and prints the first `seq` that fails and why. `ritvo audit export` writes each entry's canonical JSON, one per line (JSONL), to `--out` or the terminal, and never over a file. Both read `--ledger <file>`, `ritvo-ledger.db` by default. The ledger is tamper-evident, not signed: someone who can rewrite the whole file can rewrite the chain, and removing the last entries leaves a chain that still verifies. The anchor of phase 4 is what closes both. Secrets and personal data MUST be redacted before writing.

### 4.8 Inventory

`inventory.json` is what the inspector writes and what `ritvo import`, `ritvo diagnose` and the inspect report read. It is one UTF-8 JSON object. An inventory made for a real organisation is client data and MUST NOT be committed to a public repository.

```yaml
schema_version: 3
generated_at: 2026-10-13T09:30:00Z
tool: ritvo-inspect 0.1.0
manifest:                       # exactly what was read
  paths: [ ./services/agent-a, ./exports/runtimes.json ]
  files_read: 41
  unreadable: []
  servers_contacted: [ demo-mcp ]
  env_names_seen: [ ANTHROPIC_BASE_URL ]   # names only, never values
  registry_exports:
    - platform: agentcore
      sha256: 9f2c...
      agents: 3
  owner_overlays: []            # one entry per field set by --owners (section 7.4)
agents:
  - id: acme.research
    source: code                # code | config | registry | middleware
    name: null
    platform: null
    platform_ref: null
    framework: langgraph        # when detected
    owner: null                 # unknown until assigned
    owner_team: null
    credential: null
mcp_servers:
  - id: demo-mcp
    source: config
    transport: http             # http | stdio
    url: https://mcp.example.com
    command: null
    auth:
      protected_resource_metadata: true
      authorization_servers: [ https://idp.example.com ]
      scopes_supported: [ orders:read, orders:write ]
      anonymous: false            # true: tools/list answered with no credential
tools:
  - id: demo-mcp/place_order
    source: mcp                 # mcp | code
    server: demo-mcp
    sdk: null
    platform_ref: null
    calls: []
    description_hash: sha256:55aa...
    input_schema_hash: sha256:c01e...
    annotations: { readOnly: false, destructive: true, idempotent: false, openWorld: false }
    proposed_tier: high         # proposal only
    reached_by: []
  - id: code.acme.execution.orders/kiteconnect
    source: code                # found by the code scan (section 7.5)
    server: null
    sdk: kiteconnect
    platform_ref: execution/orders.py
    calls: [ place_order ]
    description_hash: null
    input_schema_hash: null
    annotations: { readOnly: null, destructive: null, idempotent: null, openWorld: null }
    proposed_tier: high
    reached_by: [ code.acme.pipeline ]
identity:
  issuers: [ https://idp.example.com ]
findings:
  - rule: agent.no_owner
    subject: acme.research
    agents: [ acme.research ]
  - rule: mcp.no_auth
    subject: demo-mcp
    agents: []
```

Fields. Every field listed is present; `null` means not known, never a safe default. IDs follow the rule in section 8.2, except tool IDs, which are `<server id>/<tool name>`.

| Field | Type | Meaning |
| --- | --- | --- |
| `schema_version` | integer | `3` |
| `generated_at` | string | RFC 3339 time in UTC, ending `Z` |
| `tool` | string | `ritvo-inspect` and the package version |
| `manifest.paths` | strings | Every path the operator named or the inspector checked, found or not |
| `manifest.files_read` | integer | Number of files read |
| `manifest.unreadable` | strings | Paths that could not be read or parsed; their contents are never echoed |
| `manifest.servers_contacted` | strings | IDs of MCP servers contacted; empty unless `--connect` was used |
| `manifest.env_names_seen` | strings | Environment variable names seen, never values |
| `manifest.registry_exports` | objects | One per registry export read: `platform`, the file's `sha256`, and the number of `agents` taken from it |
| `manifest.owner_overlays` | objects | One per field the owner overlay changed (section 7.4): `agent` (ID), `field` (`owner` or `owner_team`), `previous` (the value it replaced, or null) and `source_row` (the line number in `agents.csv`). Never the file's other contents |
| `agents[].id` | ID | Unique in the inventory |
| `agents[].source` | string | `code`, `config`, `registry` or `middleware` |
| `agents[].name` | string or null | Display name |
| `agents[].platform` | string or null | For example `agentcore` or `vertex` |
| `agents[].platform_ref` | string or null | The platform's own identifier, such as an ARN or resource name |
| `agents[].framework` | string or null | For example `langgraph` |
| `agents[].owner` | ID or null | The accountable person |
| `agents[].owner_team` | ID or null | The accountable team |
| `agents[].credential` | string or null | The name of the identity the agent runs as, such as a role ARN or service account. A name only, never a value |
| `mcp_servers[].id` | ID | Unique in the inventory |
| `mcp_servers[].source` | string | `config` or `middleware` |
| `mcp_servers[].transport` | string | `http` or `stdio` |
| `mcp_servers[].url` | string or null | For `http`, the scheme, host and port only; never the path, query, fragment, or a user name and password (section 7.1) |
| `mcp_servers[].command` | string or null | For `stdio`, the executable name only, never its arguments |
| `mcp_servers[].auth` | object or null | `null` until the server is introspected, and for a `stdio` server always; then `protected_resource_metadata` (boolean), `authorization_servers` and `scopes_supported` (strings), and `anonymous` (boolean or null: `true` when `tools/list` answered with no credential, `false` when the server asked for one, `null` when it could not be tried) |
| `tools[].id` | string | `<server id>/<tool name>` for an MCP tool; `<file ID>/<sdk>` for a code tool (section 7.5) |
| `tools[].source` | string | `mcp` (from introspection or the middleware) or `code` (from the code scan) |
| `tools[].server` | ID or null | The `mcp_servers[].id` it belongs to; null for a code tool |
| `tools[].sdk` | string or null | For a code tool, the SDK it calls, from the catalogue in section 7.5; null for an MCP tool |
| `tools[].platform_ref` | string or null | For a code tool, the file's path inside the scanned folder; null for an MCP tool |
| `tools[].calls` | strings | For a code tool, the catalogue calls the file makes, sorted; empty for an MCP tool |
| `tools[].description_hash`, `tools[].input_schema_hash` | string or null | `sha256:` and the hex digest of the canonical JSON; never the text. Required for an MCP tool, null for a code tool |
| `tools[].annotations` | object | `readOnly`, `destructive`, `idempotent`, `openWorld`: each boolean or null |
| `tools[].proposed_tier` | string or null | `low`, `medium` or `high`; a proposal only |
| `tools[].reached_by` | IDs | The agents known to reach the tool; empty when none is known |
| `identity.issuers` | strings | Token issuers seen |
| `findings[].rule` | string | One of the finding rules in section 7 |
| `findings[].subject` | string | What the finding is about: an agent, server or tool ID, or a credential or environment variable name |
| `findings[].agents` | IDs | The agents involved, possibly none |

A reader MUST reject a file with another `schema_version`, a missing field or an unknown field, and name the field. A file with `schema_version` 0 was written before `manifest.owner_overlays` existed, one with `schema_version` 1 before tools found in code (`tools[].source`) existed, and one with `schema_version` 2 before `auth.anonymous` existed. Each is rejected with a message to run the inspector again. An MCP tool MUST have `server` and both hashes and no `sdk`, `platform_ref` or `calls`; a code tool MUST have no `server` and MUST have `sdk`, `platform_ref` and at least one call. An inventory MUST NOT contain secret values, raw config text, tokens, prompts, tool descriptions or environment variable values.

### 4.9 Canonical JSON and hashes

Every hash and signature that covers JSON uses RFC 8785 (JCS) canonical JSON, produced by the `rfc8785` library. Values are JSON types only. NaN and infinity are refused. A hash written as text is `sha256:` and 64 lower-case hex characters; the hash chain of section 4.7 is the one exception and is bare hex.

### 4.10 Secrets

Config refers to a secret as `secret://<path>`, never by value. A path is one or more segments separated by `/`; a segment is 1 to 64 characters from `a-z`, `0-9`, `.`, `_` and `-`, and not `.` or `..`. The interface has three operations: `get(path)`, `set(path, value)` and `delete(path)`.

- `get` of a path that is not set fails with `SecretNotFound`. Any other failure to read is `SecretUnavailable`. A caller treats both as a failure and the high tier fails closed (section 5.6). `delete` of a path that is not set does nothing.
- Providers: `keyring` stores each value in the operating system's keyring under the service name `ritvo` and the path as the user name. `env_file` reads and writes a dotenv-style file of `NAME=value` lines, where a path becomes a name by upper-casing it, replacing each run of characters outside `A-Z` and `0-9` with `_`, and joining segments with `__`. A value is written as a JSON string in double quotes, and a value in double quotes is read as one; any other text after `=` is the value as it is. The process environment is never read. `memory` keeps values in the process. `env_file` and `memory` are for development and tests: each logs a warning when it is created and says so in `describe()`. All three pass one shared contract test suite. CI never touches a real keyring.
- Access is logged by path, never by value. A value that is read is registered with the redactor (section 4.7), which then removes it from log lines and ledger text. Registered values shorter than 4 characters are not registered.
- Not built in this phase: `vault_kv`, cloud secret managers and KMS. The interface is ready for them.

## 5. Behaviour

### 5.1 Request evaluation at the middleware

1. Validate the inbound token: issuer is configured, audience equals this enforcement point, not expired. Failure: refuse with 401. A token meant for another audience, or an upstream token forwarded unchanged, MUST be refused.
2. Map claims through `identity.claims_map` and build the principal. Set `mode` from the presence of a subject.
3. If `mode` is `unattended` and no owner is registered: refuse in enforce mode; log in observe mode.
4. Evaluate the local bundle (section 4.3). Outcomes: allow, deny, ask.
5. Allow: execute; emit `ledger.entry`.
6. Deny: refuse with 403; emit `call.denied`.
7. Ask: if the request carries a valid grant, or the enforcement point holds one for it (section 5.12), mark it used, execute, emit `grant.used` and `request.executed`. Otherwise refuse with the error body in 5.8, emit `ask.requested`.
8. In observe mode every outcome other than a token failure executes and is logged with the decision that enforce mode would have made.

### 5.2 Ask lifecycle

| State | Entered when | Leaves to |
| --- | --- | --- |
| `requested` | `ask.requested` accepted | `pending` |
| `pending` | A ladder step is notified | `approved`, `rejected`, next step on timeout, `expired` |
| `approved` | An allowed approver resolves it; a grant is minted | `used`, `expired` |
| `rejected` | An approver rejects it | terminal |
| `used` | The grant is accepted by an enforcement point | terminal |
| `expired` | The last step times out, or `approval_ttl_minutes` passes | terminal |

Duplicate `ask.requested` events with the same fingerprint join the existing ask. A request with changed parameters or a different tool is a new ask, linked to the first. A late approval is refused and recorded.

The decision service keeps asks in its ask store (`service.asks`), a SQLite file, apart from its ledger. The rules:

1. Identity. An ask is identified by its escalation ID (section 5.8), worked out from the request fingerprint and the principal digest, and by its attempt, 1 for the first ask with that ID. An `ask.requested` joins the latest ask with its escalation ID when that ask is open (`pending`, or `approved` with its grant neither used nor expired), or `rejected` and less than the tool's `approval_ttl_minutes` (15 if it has none) have passed since the rejection: nothing changes and no second ask is queued. Otherwise it opens a new ask: with a new escalation ID the attempt is 1, and with an ID whose latest ask is `expired`, `used` or `rejected` for longer than that, the attempt is one more (decisions of 2 December 2026). So the same request with the same token joins while its ask is open, and one that comes back after the ask has ended asks again under the same ID; the same request with a new token is a new ask, because a grant for the first could not be used (section 4.5). The ID of an ask, where an ID names one of its attempts, is its escalation ID, followed by `:` and the attempt when the attempt is above 1.
2. Opening. A new ask records the message's principal, principal digest, fingerprint, tool, action, parameter hash, parameters (redacted as in section 4.7, or null when only the hash was sent), `policy_version`, the `source` as the enforcement point, the tool's tier from the service's config, its ladder and the time it was received as `requested_at`. `expires_at` is `requested_at` plus the tool's `approval_ttl_minutes`, 15 if it has none. A tool that is not in the config is treated as `high` with the `high` ladder.
3. Ladder. The ladder is the band's ladder when the tool has `approvals` (section 4.1), chosen by the value of the named parameter in the ask's parameters (the last band when the parameters are null, or the parameter is missing or not a number), otherwise `ladders.<tier>`. The ask enters `pending` at step 1 at once. An ask whose ladder is missing or empty, or none of whose roles has a holder, is `expired` at once with the reason `no_ladder`.
4. Timeouts. Each step lasts `ladders.timeout_minutes`, 30 if it is not set. When a step's time has passed and the ask is still `pending`, it moves to the next step; when the last step's time has passed, the ask is `expired` with the reason `ladder_exhausted`. When `expires_at` passes first, the ask is `expired` with the reason `ttl`. The service applies timeouts and expiries every 15 seconds, and before it reads or changes an ask.
5. Linking. When a new ask is opened while an earlier ask from the same accountable human (section 4.4) and actor is open (`pending`, or `approved` with its grant neither used nor expired), the new ask's `linked_to` is the escalation ID of the most recent such ask. Linking is recorded, never merged: the earlier ask keeps its state and its grant cannot release the new request. An enforcement point sends `linked_to` as null; the service works it out.
6. Resolving. An approver approves or rejects a `pending` ask (section 6.2). The service checks, in order: the ask exists (`not_found`); it is `pending` (`not_open`, or `expired` for an ask that has expired, which is a late approval); the approver may decide it (section 5.4: `not_eligible`, `owner_of_agent` or `requester`); to approve above the low tier, a policy author is not cooling off (section 5.4: `cool_off`); and, to approve a `high` ask, a rationale is given (`rationale_required`). A refusal changes nothing in the ask, is answered with its code and is written to the service's ledger.
7. Approval. The ask becomes `approved`, the service mints a grant (section 4.5), and keeps the grant and the rationale with the ask. A rationale is 1 to 2000 characters of text; its reference is `sha256:` and the hex SHA-256 of its UTF-8 bytes. For `high` it is required; for other tiers it is optional. An approved ask becomes `used` when the service receives `grant.used` with the outcome `accepted` for its grant, and `expired` with the reason `grant_expired` when the grant's `expires_at` passes first.
8. Rejection. The ask becomes `rejected`. A rationale is optional. For the time of rule 1 the same request with the same token is not asked again: the enforcement point refuses it (section 5.12).
9. Each change of state makes one `decision.resolved` message for the enforcement point that raised the ask: `approve` with the grant, `reject`, or `expire` (for `ttl`, `ladder_exhausted` and `no_ladder`; not for `grant_expired`). Its `event_id` is `dec-` and the ID of the ask (rule 1). The enforcement point fetches them (section 6.2).
10. Ledger. The service writes to its own ledger: each `ask.requested` (section 6.2); a move up the ladder as type `escalation`, decision `ask`, `triggering_rule` `timeout` and outcome `escalated:<step>`; an expiry as type `resolution`, decision `expired` and the reason as outcome; an approval as type `resolution`, decision `approved`, the `approver`, the grant ID in `approval_or_grant_ref` and the rationale reference, if any, as outcome; a rejection likewise with decision `rejected`; and a refused attempt as type `resolution`, decision null, the `approver` and outcome `refused:<code>`, with the `event_id` `<ID of the ask>:refused:<milliseconds since the epoch>:<person>`, cut to 128 characters. Each carries the ask's principal, tool, action and fingerprint. The `event_id` of a move, an expiry, an approval or a rejection is the ID of the ask (rule 1) followed by `:step-<n>`, `:expired`, `:approved` or `:rejected`, so it is written once. The `event_id` of a refused attempt starts with the ID of the ask in the same way.
11. Notification. Each time an ask is `pending` at a step, at opening (step 1) and on each move up the ladder, the service queues one notification of that step when `service.notify` is set (section 6.8). A resolved or expired ask queues none.

### 5.3 Tiers and ask-triggers

| Tier | Rule |
| --- | --- |
| `low` | Act; single approver if asked; no cool-off |
| `medium` | The author and reviewer of a policy change MUST differ (section 5.5, phase 3); a policy author cools off before approving an ask (section 5.4) |
| `high` | Always ask; the approver records a written rationale, stored as precedent after review; a policy author cools off before approving an ask (section 5.4) |

Ask-triggers are rule-based: authority gap, ambiguity, low confidence with high stakes, novelty (no matching precedent), goal conflict. Tier and novelty are built first; the others are rule hooks.

In phase 1 the `tier` trigger is built: a request for a `high` tool is an ask whatever the policy says, unless it carries a valid grant (section 5.9, control 4). The `novelty` trigger needs the precedent log of phase 3, so until then the bundle lists it as `{"id": "novelty", "enabled": false}` and it never fires; an enforcement point never reads a missing precedent as novelty. The other triggers are not built. Which triggers fired is recorded in the ledger's `triggering_rule`.

### 5.4 Separation of duties

- The accountable human, the agent's owner and the approver are compared, not agent identifiers.
- An agent's owner MUST NOT approve that agent's escalated action above the low tier.
- When a subject is present, the subject MUST NOT approve their own request above the low tier.
- Above the low tier, a holder of `policy_author` cools off for `cool_off_minutes` before approving (below).

Who may decide an ask (decisions of 30 November 2026):

- The approver is a person ID, authenticated as in section 6.2. They may decide an ask when they hold the role of its current step or of any later step of its ladder (`roles`, section 4.1). Once an ask has moved up, the roles of earlier steps can no longer decide it. `ladder_step` in the grant is the first step, at or after the current one, whose role they hold. Otherwise the code is `not_eligible`.
- The agent's owner is `principal.owner`. Above the low tier, an approver who is the owner is refused with `owner_of_agent`.
- The requester is the subject, when there is one. The subject is matched to a person through `people` (section 4.1): the person whose `subjects` list `{issuer, id}` equal to the subject's. Above the low tier, an approver who is that person, or whose person ID equals the subject's `id`, is refused with `requester`.
- A `medium` or `high` ask from a subject that matches no person carries the warning `subject_unmatched`, shown with the ask, because the requester check cannot then be made in full.
- The low tier has no separation of duties: any eligible approver may decide.

Cool-off (decisions of 8 and 9 December 2026). A person who writes the rules does not approve under them straight away:

- It applies to a holder of the `policy_author` role who approves a `medium` or `high` ask. It does not stop a rejection, and it applies to no one else. The ask is still shown and notified to them.
- They are refused with `cool_off` until `roles.cool_off_minutes`, 60 if it is not set, have passed since the authority rules last changed.
- The authority rules are `agents`, `tools`, `bindings`, `policy_sections`, `roles`, `ladders` and `people` in the service's config. The decision service keeps, in its ask store, a SHA-256 of their canonical JSON and the time it first held it, and records a new time when the hash differs from the last one. Signing a bundle again or restarting the service does not start the clock again. A change takes effect when the service is restarted with it. A new ask store starts the clock when it is made.
- Cool-off does not stop the author from shortening `cool_off_minutes`; a change to the rules is governed by section 5.5, which is phase 3.
### 5.5 Policy change and authority diff

A change to `ritvo.yaml` goes through author, sign-off, version and log. A change touching bindings with an `owner_team` needs sign-off from each owning team, at the tier of the most sensitive tool it touches. The authority diff compares compiled policy and flags:

1. new agent × tool reach
2. a raised parameter limit or spend cap
3. a tier downgrade
4. a removed ask
5. a new upstream host
6. a widening of scopes a user's agent can use on the user's behalf

The authority diff is worked out from the structure of the policy (section 12). It compares an earlier policy, its tools with their tiers and its bindings, with a config. An agent can act on a tool when it has a binding for it and no `deny` binding; it asks when a binding says `ask` or the tool is `high`, and a limit that several bindings give is the lowest of them. A tool with no tier is `high`. The flags built are:

| Flag | When |
| --- | --- |
| `new_reach` | An agent can act on a tool it could not before |
| `raised_limit` | A limit is higher than before, or gone |
| `tier_downgrade` | A tool's tier is lower than before |
| `removed_ask` | An agent that had to ask now does not |

The diff gives the sign-off tier, the highest tier, before or after, of any tool in a flag; the `owner_team` of the bindings in the new config that a flag touches; and the tools touched by a binding with no `owner_team`. Flags 5 and 6, a new upstream host and wider scopes, are not worked out, because `ritvo.yaml` holds no upstream host and no scopes; the diff says they were not checked, which is not a pass. Changes to `roles`, `ladders`, approval bands, `people` or `fail_open_low` are not compared. The sign-off flow that acts on the diff is phase 3.

The same check runs in `ritvo check`. A denied call records a proposed binding that a policy author can promote to a change request in one action; it is system-generated, never agent-authored.

### 5.6 Fail modes

| Condition | Low | Medium | High |
| --- | --- | --- | --- |
| No bundle held | open if configured, else closed | closed | closed |
| Bundle stale (not confirmed by the decision service for `max_age_minutes`, section 4.6) | open if configured, else closed | closed | closed |
| Decision service unreachable, no valid grant | open if configured, else closed | closed | closed |
| Valid unexpired grant, decision service unreachable | execute | execute | execute |
| Used-grant store unavailable | closed | closed | closed |

### 5.7 Modes

`observe` passes and logs everything and records what enforce would have decided. `enforce` applies decisions. The client switches modes; a new install starts in `observe`.

### 5.8 Refusal contract

Over HTTP transports an ask is refused with status 403 and a JSON body:

```yaml
error: authority_required
escalation_id: esc-31c2
request_fingerprint: sha256:ab12...
expires_at: 2026-10-13T10:57:00Z
retry: true
```

Over MCP tool results the same body is returned as a tool result with `isError` true, the body as both its `structuredContent` and, as JSON text, its only content block. A result is used, not a JSON-RPC error, so the model can read it and the caller can retry (checked against the official Python SDK, version 2.3).

`escalation_id` is `esc-` and the first 12 hex characters of the SHA-256 of the canonical JSON (section 4.9) of `{"fingerprint": <request fingerprint>, "principal_digest": <principal digest>}`, so a retry of the same request with the same token has the same ID, and one with another token does not (section 5.2). `expires_at` is the time of the refusal plus the tool's `approval_ttl_minutes`, 15 minutes if the tool has none. A denial has the body `{"error": "denied", "reason": <code>}`. A request refused because its ask was rejected (section 5.2, rule 8) has the body `{"error": "denied", "reason": "rejected"}`. A grant presented with the request that fails its check (section 4.5) has the body `{"error": "grant_refused", "reason": <code>}`, with status 403; no new ask is raised for it. A token that is refused has the body `{"error": "invalid_token", "reason": <code>}`, with a code from section 5.10, or `missing_token`.

### 5.9 Policy engine controls

The enforcement point evaluates a Cedar bundle with `cedarpy`, a community binding of the Cedar engine (decision of 23 November 2026). It runs inside the client's own process, so it is in the trust path. These controls limit what a fault in it can do:

1. The dependency is pinned by version and hash in the lockfile that ships with the library, and CI runs `pip-audit` and writes an SBOM.
2. At load, the library evaluates a fixed canary set of requests whose answers are known, with at least one must-deny and one must-ask for each tier. Any other answer makes the engine unusable: every request is then treated as an engine error.
3. A CI job checks the test corpus against the official Cedar command line tool as an oracle. A difference fails the build.
4. A request for a `high` tool is never allowed by the engine alone: if the engine says allow, the result is ask unless a valid grant is presented. Our own code enforces this, not the policy.
5. An engine error is handled by the fail modes of section 5.6, so the high tier fails closed.
6. A binding of the Cedar crate that we build ourselves is reconsidered before the first real adapter (phase 4).

Controls 2, 4 and 5 are built with the engine. Control 1 is `requirements.lock`, every runtime dependency pinned with hashes for Python 3.12 and rebuilt with `uv pip compile pyproject.toml --generate-hashes`; CI checks that it matches `pyproject.toml`, runs `pip-audit` on it with hashes required, and writes a CycloneDX SBOM as a build artifact. Control 3 is a CI job that installs the official `cedar` command line tool, pinned to the engine's version, and runs the canary and the compiled demo bundle through both it and `cedarpy`; a difference in any answer fails the job. Locally the oracle test is skipped when the tool is not installed. In use, the engine answers `Allow` or `Deny`; it answers `NoDecision` without raising when, for example, a number in the context is not a whole number, so any answer but those two is an engine error.

### 5.10 Identity

Validating the inbound token. The enforcement point accepts a JWT signed with `RS256`, `ES256` or `EdDSA`. Any other algorithm, including `none` and every `HS` algorithm, is refused. A token is refused, with a 401 and one of the codes below and never the token, when:

| Code | When |
| --- | --- |
| `malformed` | It is not a JWT, or has no `kid`, `iss`, `aud` or `exp` |
| `unknown_issuer` | `iss` is not the `issuer` of any configured issuer |
| `unsupported_alg` | The algorithm is not one of the three |
| `bad_signature` | The signature does not verify with the issuer's key for that `kid`, there is no such key, the key is not of the type the algorithm needs, or the key set cannot be had |
| `expired` | The time is at or after `exp` plus `identity.jwks_leeway_seconds`, or before `nbf` minus it. `iat` is not checked |
| `wrong_audience` | `aud`, a string or a list, does not contain the issuer's `audience`. A token for another audience, or an upstream token forwarded unchanged, ends here |

The keys of an issuer come from its `jwks_url`, which is a `secret://` reference to a URL, an `https://` URL, or a `file://` path for development. They are fetched with a 5 second timeout and kept for 10 minutes; an unknown `kid` causes one new fetch, at most once a minute. A key set that cannot be fetched and is not cached means the token cannot be validated: the request is refused.

Building the principal. The claims are read through the issuer's `claims_map` (section 4.1), each value a dotted path. `scopes` is a string of space-separated scopes or a list of strings.

- If the `actor` claim is present, the request is attended: `subject` is `{id: <subject claim>, issuer: <the issuer's name>}` and `actor.id` is the actor claim.
- If it is absent, the request is unattended: `subject` is null and the subject claim names the agent itself, so `actor.id` is the subject claim.
- `actor.platform` is the `actor_platform` claim when mapped, otherwise null. `owner` is the `owner` of the agent with that ID in `ritvo.yaml`, or null if there is no such agent or it has none.
- The chain has one hop, the enforcement point's own: `boundary` the enforcement point's, `audience` the issuer's audience, `scopes` the token's, and `token_ref` the `sha256:` and hex SHA-256 of the token's bytes. The token itself is not kept or passed on. If `claims_map` has an optional `chain` path whose claim is a list of earlier hops (each `boundary`, `audience`, `scopes`, `token_ref`), they come first, in order.
- Scopes may narrow along the chain and MUST NOT widen. If any hop has a scope that the hop before it does not, the request is flagged `scope_widened`. The flag sets `widened` in the engine's context (section 4.3) and is recorded in the ledger. It is handled by tier: a `low` tool passes, a `medium` tool is an ask, a `high` tool is denied. When the chain has one hop there is nothing to compare and no flag.
- In `unattended` mode with no `owner`, the request is flagged `no_owner`, and in `enforce` mode it is refused when `identity.unattended` is `require_owner` (section 5.1, step 3).

### 5.11 The evaluation core

One function serves every enforcement point: given a token, a tool, an action and parameters, it returns the outcome. It knows nothing of MCP or of a gateway, so each adapter is a thin layer over it. It does this in order:

1. Validate the token and build the principal (section 5.10). A failure is refused, in either mode. A request with no token at all is refused with `missing_token` in `enforce` mode. In `observe` mode it passes and is written to the ledger with no principal and the flag `no_token`, so that a server which has no tokens yet (a stdio server, for example) can be watched.
2. Match the tool: the tool IDs of the bundle. If none matches, the tool is unknown (section 4.3, step 1).
3. Evaluate the bundle (section 4.3) and apply the `tier` trigger (section 5.3), then the `scope_widened` handling (section 5.10). The result is the `would_decide`: `allow`, `deny` or `ask`.
4. Compute the fingerprint (section 4.4). In `observe` mode the outcome is `allow` whatever `would_decide` is, and a refusal for a token failure is the only refusal. In `enforce` mode the outcome is `would_decide`.
5. If the engine had an error, the fail mode of the tool's tier applies (section 5.6): `open` gives `allow`, otherwise `deny` with the reason `engine_error`; in `observe` mode the request passes either way.
6. Return the outcome, the `would_decide`, the principal, the fingerprint, the `binding_id` if one matched, the flags, the triggers that fired, the policy version and a reason. The caller writes the ledger entry and, on an ask or deny, the event of section 6.1.

### 5.12 The MCP middleware

The middleware is the first enforcement point (adapter for the official MCP Python SDK, `mcp` 2.x, an optional extra `ritvo[mcp]`). Adopting it is one call on a server the client already owns, and removing that call undoes it:

```python
from ritvo.enforcement.mcp_middleware import protect

protection = protect(server, "ritvo.yaml")  # server is an MCPServer or a low-level Server
protection.remove()  # undoes it
```

- `protect` loads a complete `ritvo.yaml` (section 4.1), opens the secrets provider it names, builds a token validator from `identity`, a bundle store from `bundle.path` and `bundle.keys`, the ledger from `ledger.path` and the evaluation core (section 5.11), and appends one function to the server's `middleware` list (section 12). It changes nothing else about the server. It returns a handle: `remove()` takes the function out again and closes the ledger; `refresh()` fetches the bundle from the decision service now.
- Only `tools/call` is evaluated; every other method passes. The tool ID is the tool's name and the action is `tools/call`. The arguments are the parameters.
- The token is the one the SDK's own authorization validated and kept, read with `get_access_token()`; the server keeps its own token verifier, and the middleware validates the token again against `identity` (audience, issuer, expiry) as in section 5.10. A server with no verifier has no token, and section 5.11 says what happens. `ritvo.enforcement.mcp_middleware.token_verifier(path)` is a verifier built from the same `ritvo.yaml`, for a server that has none.
- A call that is allowed runs. A call that is an ask or a deny, or whose token is refused, is answered by the middleware with the result of section 5.8 and the tool does not run; the call is not passed on. Whatever happens, one entry is written to the ledger (section 4.7) for each evaluated call that has a principal, and for each call that passed in `observe` mode with no token. A call whose token is refused has no principal and is not kept. In `enforce` mode an ask sends `ask.requested` and a deny sends `call.denied` to the decision service when `decision_service` is set; a service that does not answer is logged, never waited on, and never changes the outcome.
- Grants are read only in `enforce` mode, and only for a call whose outcome is an ask. A grant in the request's `_meta` under `ai.ritvo/grant` (a string) is checked (section 4.5); if it fails, the call is refused with `grant_refused` and its code, a ledger entry of type `grant` with outcome `refused:<code>` is written, and `grant.used` is sent with the outcome `refused` when the grant's `grant_id` can be read. When the request has no grant, the middleware looks in `grants.path` for grants it holds for the request's fingerprint, and uses the first that passes its check. A held grant that fails only on `principal_digest` is written to the ledger as type `grant` with outcome `refused:grant_mismatch`, so the ledger shows why it did not release the request; held grants that are expired, used or malformed are deleted. In `observe` mode a grant is never read or used.
- A call released by a grant runs. The middleware writes a ledger entry of type `grant` with the grant ID and outcome `accepted`, and sends `grant.used` with `accepted` and then `request.executed` with `success`, or `error` when the tool's result is an error, and the time it took.
- Fetching grants. When `decision_service` is set, the middleware records each ask it raises in `grants.path` with its expiry, and while any is open it fetches `GET /v1/decisions` (section 6.2) every 10 seconds, from a background thread that `remove()` stops. When a call is an ask and the middleware waits on an ask for the same fingerprint, it fetches once before it answers, at most once every 2 seconds. An approval's grant is kept in `grants.path`; a rejection or expiry closes the ask it waits on. The cursor of the last decision fetched is kept in the same file. A grant it holds still releases a call when the decision service cannot be reached (section 5.6). When it fetches a `reject` decision it keeps the escalation ID with a time, the decision's `timestamp` plus the tool's `approval_ttl_minutes`; a call that is an ask with that escalation ID before that time, and has no grant, is refused with `{"error": "denied", "reason": "rejected"}`, raises no ask and is written to the ledger as a decision with the outcome `rejected`. After that time, or after an ask that expired or was used, the call raises an ask as any other.
- The bundle is read at start from `bundle.path`. When it is stale or missing and a decision service is set, the middleware fetches `/v1/bundles/latest` (section 6.2), at most once every 30 seconds; a bundle that does not verify or is older than the one held is refused and logged. An answer that carries the service's signature (section 6.2) confirms the bundle held, at the time the request was made, so a bundle that is still current becomes fresh again by one round trip. If it cannot get a current bundle, section 5.6 decides.
- Self-report. When `decision_service` is set, in either mode, `protect` reports at start-up the tools registered on an `MCPServer` at that moment, before it returns; a service that does not answer is logged. A low-level `Server` has no way to list its tools without a client, so it reports nothing at start-up. After that the middleware reads the answer to each `tools/list` that passes through it, over every page, and when a tool is new or changed it sends `inventory.reported` with all the tools it has seen. The answer is passed on unchanged and the send is not waited on; a report that is lost is sent again only when a tool changes or the server restarts. The report is an inventory (section 4.8) that holds tools only: each is `source: mcp` with `server` the enforcement point's ID, the ID `<enforcement point>/<tool name>`, hashes of the description and input schema, the annotations and the proposed tier of section 7.6. The description itself is never sent. A tool added after `protect`, or any tool of a low-level `Server`, is not reported until a client lists it: a missing tool is not known to be absent.
- The SDK's middleware list is marked provisional, so the SDK is pinned to `mcp>=2.3,<3` and a test fails if the middleware signature changes.

## 6. Interfaces

### 6.1 Adapter contract v0.2

Every message carries `contract_version`, `event_id` (idempotency key), `timestamp` and an author or decider. Enforcement point to Governance OS:

- `ask.requested`: `request_fingerprint`, `principal`, `boundary`, `tool`, parameters or a parameter hash with a body reference, `policy_version`, `trace_id` if available
- `call.denied`: `principal`, `boundary`, `tool`, parameters seen, `binding_id`, reason
- `grant.used`, `request.executed`, `request.expired`: fingerprint and outcome
- `inventory.reported`: the tools an enforcement point's server offers
- `limit.near`: only where the enforcement point enforces limits

Governance OS to enforcement point:

- `policy.published`: the bundle
- `decision.resolved`: fingerprint, outcome (approve, reject, expire), approver, rationale reference, and for approvals a signed grant

Both directions: `ledger.entry`, joined to any gateway-side record by `event_id` and fingerprint.

Envelope. Every message is one JSON object with these fields, and `extra` fields are refused:

| Field | Meaning |
| --- | --- |
| `contract_version` | `"0.2"`. A message with another version is refused and the error names the supported one |
| `type` | The message name, such as `ask.requested` |
| `event_id` | 1 to 128 characters from `A-Za-z0-9._:-`. Messages with the same `event_id` are the same message: a receiver that has accepted it answers success again and does nothing |
| `timestamp` | RFC 3339 time in UTC, ending `Z` |
| `source` | The ID of the sender: an enforcement point ID, or `governance-os` |

Shared types. A `principal` is the object of section 4.2; `mode` is `attended` or `unattended`, and `token_ref` is 1 to 128 characters from `A-Za-z0-9:_-`, so a token, which holds `.`, cannot be written there. `subject` is set when `mode` is `attended` and null when it is `unattended`; whether an unattended request has an owner is a policy matter (section 5.1), not a rule of the schema. `boundary` is `edge`, `mcp` or `data`. A fingerprint or hash is `sha256:` and 64 lower-case hex characters.

| Message | Fields besides the envelope |
| --- | --- |
| `ask.requested` | `request_fingerprint`, `principal`, `boundary`, `tool`, `action`, `parameter_hash`, `parameters` (an object, or null when only the hash is sent), `body_ref` (string or null), `policy_version` (integer or null), `trace_id` (string or null), `linked_to` (the fingerprint of the first request, when the parameters or tool changed; else null) |
| `call.denied` | `principal`, `boundary`, `tool`, `action`, `parameters` (object or null), `binding_id` (string or null), `policy_version` (integer or null), `reason` (at most 500 characters) |
| `grant.used` | `request_fingerprint`, `grant_id`, `outcome` (`accepted` or `refused`) |
| `request.executed` | `request_fingerprint`, `grant_id` (string or null), `outcome` (`success` or `error`), `latency_ms` (integer or null) |
| `request.expired` | `request_fingerprint`, `reason` |
| `inventory.reported` | `inventory`: an inventory of section 4.8 that holds tools only (section 5.12), checked by the inspector's schema |
| `limit.near` | `principal`, `tool`, `limit` (name), `limit_value` and `observed` (numbers) |
| `policy.published` | `policy_version` (integer), `bundle` (the object of section 4.6), `ask_trigger_rules` (list of objects), `author`, `approvers` (list), `effective_date` (RFC 3339) |
| `decision.resolved` | `request_fingerprint`, `escalation_id`, `outcome` (`approve`, `reject` or `expire`), `approver` (string or null), `rationale_ref` (string or null), `grant` (the compact JWS of section 4.5; required for `approve`, null otherwise) |
| `ledger.entry` | `entry`: a ledger entry of section 4.7 |

Signing. Messages travel over HTTP with the headers of section 6.2. The signature is hex `HMAC-SHA256(key, method + "\n" + path + "\n" + timestamp + "\n" + hex(SHA-256(body)))`, where `method` is upper case, `path` is the request path with its query, `timestamp` is the `Ritvo-Timestamp` value in whole Unix seconds, and `body` is the bytes sent (empty for a GET). A request is refused when the signature differs, compared in constant time, or `Ritvo-Timestamp` is more than 5 minutes from the receiver's clock. Bodies are written as canonical JSON (section 4.9).

A gateway adapter is supportable only if it can: identify each agent and, when present, the user; evaluate a compiled bundle locally or route a non-allow to the decision service; accept a signed, fingerprint-bound, expiring grant, or hold and release a request; accept policy from outside with a version; and emit events for asks, denials and outcomes.

### 6.2 Decision service HTTP API

| Endpoint | Purpose | Auth |
| --- | --- | --- |
| `POST /v1/events` | Accept adapter messages | Enforcement-point HMAC |
| `GET /v1/bundles/latest` | Fetch the current bundle; supports `ETag` | Enforcement-point HMAC |
| `GET /v1/keys` | Public keys for grant and bundle verification | Public |
| `GET /v1/decisions?after=<n>` | Resolved decisions for the asks this enforcement point raised | Enforcement-point HMAC |
| `GET /v1/asks` | The open asks this approver may decide | Approver signature |
| `GET /v1/asks/{id}` | Read an ask | Approver signature |
| `POST /v1/asks/{id}/resolve` | Approve or reject | Approver signature |
| `POST /v1/approvers/{person}/enrol` | Get a one-time code to enrol a passkey | Approver signature |
| `GET /approvals`, `GET /enrol`, `/ui/...` | The approvals page and its endpoints (section 6.7) | Passkey |

In phase 1 the service has the first three endpoints; the rest are phase 2. The service is a small HTTP application that holds a ledger (section 4.7), the current signed bundle and the HMAC keys of the enforcement points it serves, each read by `key_id` from the secrets store as `secret://ritvo/ep-keys/<key_id>`.

- `POST /v1/events` takes one message (section 6.1), written as canonical JSON, with the signature headers. It answers 200 with `{"accepted": true, "duplicate": <bool>, "seq": <n>}`. A bad signature, unknown key or skewed clock is 401 with the body `{"error": "invalid_signature"}`. A body that is not a valid message is 400 with `{"error": "invalid_message"}`. A type that only the Governance OS may send (`policy.published`, `decision.resolved`) is 400 and names the type. The reason for a refusal is written to the service's log and never to the caller. A message whose `event_id` has been accepted is `duplicate` and changes nothing. A message is written to the ledger as one entry with the `event_id` of the message: `ask.requested` as type `escalation` and decision `ask`; `call.denied` as type `decision` and decision `deny`; `grant.used` as type `grant`; `request.executed` and `request.expired` as type `resolution`, the second with decision `expired`; and `inventory.reported`, `limit.near` and `ledger.entry` as type `admin`. The principal, boundary, tool, action and fingerprint of the message are kept, and parameters are not.
- `GET /v1/bundles/latest` answers with the signed bundle as canonical JSON and an `ETag` that is the hex SHA-256 of the body in double quotes. A request with a matching `If-None-Match` is 304. With no bundle it is 404. A 200 or 304 carries `Ritvo-Response-Signature` (decision of 11 December 2026), the hex HMAC-SHA-256, with the enforcement point's key, of `RESPONSE`, the `Ritvo-Signature` of the request, the status and the `ETag`, joined by newlines. It binds the answer to that one request, so a recorded answer cannot be replayed for a later one and a 304 cannot be forged without the key. The enforcement point works out the `ETag` of a 200 from the body it received, and a 304 counts only for the `ETag` it asked about, so a signed answer cannot be given another bundle's body. An enforcement point treats an answer without a valid signature, or one that fails these checks, as no confirmation: it still installs a bundle that verifies, and it does not count the answer as the service saying the bundle is current. The confirmation is dated from when the enforcement point made the request, never from when the answer arrived.
- `GET /v1/keys` answers with the JWK set of section 4.6 and the grant signing key (section 4.5), told apart by their `kid` prefixes `gos-` and `grt-`.
- Enforcement points. The service serves the enforcement points listed in `enforcement`; the HMAC key of each is `secret://ritvo/ep-keys/<id>`, and its `key_id` is its `id`. A message whose `source` is not the `key_id` that signed it is 400 `invalid_message`. When the service receives `ask.requested` it applies section 5.2 as well as writing the ledger; when it receives `grant.used` with `accepted`, or `request.executed` with a `grant_id`, it marks the ask whose grant that is `used`. An ask is shown with its `attempt`, and `GET /v1/asks/{id}` and resolve act on the latest ask with that escalation ID.
- `GET /v1/decisions?after=<n>` answers `{"decisions": [{"seq": <n>, "message": <decision.resolved>}], "next": <n>}` with up to 100 decisions, in order, for asks whose `source` is the caller's `key_id` and whose `seq` is greater than `after` (0 when it is left out). `seq` counts decisions in the ask store from 1. `next` is the last `seq` returned, or `after` when there are none.
- Approver signature (decision of 30 November 2026). Each approver has an Ed25519 key. The private key is in the approver's own secrets store as `secret://ritvo/approvers/<person>`; the public key is in `service.approver_keys`, a JWK set whose `kid` is the person ID. A request carries `Ritvo-Approver` (the person ID), `Ritvo-Timestamp` (whole Unix seconds) and `Ritvo-Signature`, the base64url Ed25519 signature of the same string as the HMAC of section 6.1. It is refused with 401 `{"error": "invalid_signature"}` when the person has no key in the file, the signature does not verify, or the timestamp is more than 5 minutes from the service's clock. A replayed request changes nothing: a resolved ask is no longer `pending`. The passkey of section 9 is used by the approvals page (section 6.7), which resolves an ask through the same `Asks.resolve` and so the same checks. A signed request and a passkey are two ways in to one decision; neither skips a check.
- `GET /v1/asks` answers `{"asks": [<ask>]}`, the `pending` asks the approver may decide (section 5.4), oldest first. `GET /v1/asks/{id}` answers one ask by escalation ID, or 404 `{"error": "not_found"}`; an approver who may not decide it still reads it. An ask is: `escalation_id`, `state`, `tool`, `action`, `tier`, `parameters`, `parameter_hash`, `principal`, `requested_at`, `expires_at`, `ladder`, `step` (1-based), `step_expires_at` (null unless the ask is `pending`), `linked_to`, `warnings`, `approver`, `rationale_ref` and `grant_id`. The rationale text is not returned.
- `POST /v1/asks/{id}/resolve` takes `{"outcome": "approve" | "reject", "rationale": <string or null>}`. It answers 200 with the ask, or 409 `{"error": <code>}` with a code of section 5.2, rule 6, or 404 `{"error": "not_found"}`. A body that is not that object, or a rationale longer than 2000 characters, is 400 `{"error": "invalid_request"}`. The approver is the signer.
- `ritvo serve` runs the service (section 6.3). It reads a complete `ritvo.yaml`, the grant signing key, the HMAC keys of the enforcement points and `service.approver_keys`, and binds to `service.host` and `service.port`. It refuses a host that is not a loopback or private address (by loading, section 4.1), and a missing grant signing key. An enforcement point whose HMAC key is not in the secrets store is logged by ID and cannot reach the service.

An `inventory.reported` is accepted only when its inventory is valid (section 4.8), has no agents, servers or findings, and every tool's `server` is the sender and its ID begins with the sender's ID and `/`; otherwise it is 400 `{"error": "invalid_message"}` and nothing is written. The service keeps the latest accepted one of each enforcement point in its config as `<service.inventories>/<enforcement point>.json`, written whole, which `ritvo import` (section 7.7) and `ritvo inspect --inventory ... --compare` (section 7.8) read.

### 6.3 CLI

| Command | Purpose |
| --- | --- |
| `ritvo review <answers.yaml>` | One-page authority gap result |
| `ritvo review --draft <inventory.json> [--ledger <file>]... [--previous <answers.yaml>] [--out <file>]` | Draft an answers file from an inventory; never written over a file, never scored until a person removes `draft: true`; with `--previous`, carry answers forward whose source is unchanged (section 8.3) |
| `ritvo review --interview <answers.yaml> [--out <file>]` | Ask the questions that are still not answered and record each as `asserted` in a new file (section 8.6) |
| `ritvo diagnose` | Draft `ritvo.yaml`, authority matrix, gap report from files |
| `ritvo diagnose <dir> [--doa <file>] [--out <dir>]` | Write the draft `ritvo.yaml`, `authority-matrix.csv`, `gap-report.html` and `diagnosis.json` from valid intake files (section 8.5) |
| `ritvo diagnose --templates <dir>` | Write the blank intake templates |
| `ritvo diagnose <dir> [--fix]` | Check filled-in intake files, suggest fixes, and with `--fix` write a corrected copy (section 8.2) |
| `ritvo inspect` | Local scan; writes `inventory.json` |
| `ritvo inspect --registry <platform>:<file>` | Read a platform's agent export into `inventory.json` |
| `ritvo inspect --defaults [--project <dir>]` | Read MCP servers from the well-known client config locations (section 7.1) |
| `ritvo inspect --config <client>:<file>` | Read MCP servers from one client config file (section 7.1) |
| `ritvo inspect --code <dir>` | Find agents and environment variable names in Python source (section 7.5) |
| `ritvo inspect --report [--compare <previous.json>] [--redact] [--pdf]` | Also write `report.html` beside the inventory (section 7.2); with `--inventory <file>` and no `--owners`, write only the report; `--compare`, `--redact` and `--pdf` are sections 7.8 to 7.10 |
| `ritvo inspect --connect <server-id> [--consent <file>]` | Introspect named MCP servers after consent (section 7.6) |
| `ritvo inspect --owners <agents.csv>` | Merge owners from an intake file into an inventory, with any source or with `--inventory <file>` (section 7.4) |
| `ritvo import <inventory.json> [--config <file>] [--out <file>]` | Write a draft change request from an inventory (section 7.7) |
| `ritvo import-doa <matrix.csv> [--intake <dir>] [--no-input]` | Read a delegation-of-authority matrix exported as CSV, confirm how it is read, and write draft approval bands and roles (section 8.4) |
| `ritvo init --questionnaire [--out <dir>] [--no-input]` | Ask a short fixed set of questions and write a first draft `ritvo.yaml` with defaults per tier (section 8.7) |
| `ritvo init --draft <file> --issuer <iss> --audience <aud> --jwks-url <url> [--name <name>] [--secrets <backend>] [--out <file>]` | Complete a draft `ritvo.yaml` for observe mode and make the bundle signing key if there is none (section 6.5) |
| `ritvo check [--config <file>] [--online]` | Check the config, secrets, bundle, engine and ledger, and show the authority diff against the applied bundle (section 6.5) |
| `ritvo apply [--config <file>]` | Compile, sign and write a bundle and the keys it needs (section 6.5). The sign-off flow is phase 3 |
| `ritvo serve [--config <file>]` | Run the decision service on `service.host` and `service.port` (section 6.2) |
| `ritvo approver key <person> [--config <file>]` | Make the approver's key in their secrets store if there is none, and add its public key to `service.approver_keys`; a different key already there under that person ID is refused (section 6.2) |
| `ritvo approve --list [--as <person>] [--service <url>]` | List the open asks this approver may decide |
| `ritvo approver enrol <person> [--as <person>] [--service <url>]` | Ask the service for a one-time passkey enrolment code, signed with the person's approver key, and print the code, its expiry and the page to open (`service.origin` plus `/enrol`). The code is shown once (section 6.7) |
| `ritvo approve <id> [--reject] [--rationale <text>] [--yes] [--as <person>] [--service <url>]` | Show an ask, confirm, and approve it or with `--reject` reject it. `--as` defaults to the only person in `service.approver_keys` whose key this secrets store holds, and the command stops when there is none or more than one; `--service` to `http://<service.host>:<service.port>` from `ritvo.yaml`. The confirmation defaults to no; a no decides nothing and exits non-zero. `--yes` skips it. A refusal prints its code and exits non-zero (section 5.2) |
| `ritvo audit verify [--ledger <file>]`, `ritvo audit export [--ledger <file>] [--out <file>]` | Recheck the hash chain; write JSONL (section 4.7) |
| `ritvo demo <folder>` | Run a demo MCP server with scripted calls in observe mode and, where the folder asks for it, resolve one ask; show the result (section 6.6) |

### 6.4 The mock control plane

The mock control plane is a crude test harness that behaves like an edge gateway. It has a registry of the agents in `ritvo.yaml`, a set of fake upstream tools and one gateway call: it validates the caller's token and builds the principal, evaluates the bundle through the evaluation core (section 5.11), refuses or passes the call, runs the fake upstream when it passes, and writes the ledger. A refusal over HTTP is a 403 with the body of section 5.8. In phase 2 it also holds and releases requests, as below. It does no provider proxying, spend enforcement or credential custody and MUST NOT be given any.

Its source is the `id` of its `enforcement` entry of type `mock`, `mock-gateway` when it has none. It talks to the decision service only through a link of three operations: send a message (true only when the service answers 200), fetch decisions after a cursor (null when the service cannot be reached) and refresh the bundle. The HTTP link signs with the HMAC key of its source (section 6.1) and is the only part of the mock that makes a request; it sends nothing else to anyone.

Holding. In `enforce` mode a call whose outcome is an ask is held under its escalation ID (section 5.8), in the mock's memory; held requests are lost when the mock stops. A held request has the ID, fingerprint, tool, action and parameters, its `expires_at` (the time of the call plus the tool's `approval_ttl_minutes`, 15 if it has none) and a state: `held`, `released`, `rejected` or `expired`. Before a call looks for its held request, the mock polls (below). Then, in one step that no other call can interleave with:

1. No held request, or one that is `expired`: the mock sends `ask.requested`. If the service does not accept it, nothing is held and the answer is 503 `{"error": "decision_service_unavailable", "retry": true}`. Otherwise the request is held and the answer is 403 with the body of section 5.8. This is the only time the mock sends `ask.requested` for it. A mock with no service link answers an ask with the 403 body and holds nothing.
2. `held`: the answer is the same 403 body. Nothing is sent and nothing is queued, so a retry, or any number of calls at once, joins the held request.
3. `released`: the held request is removed and the answer is 200 with the response stored when it was released, so one approval gives one execution however many times it is asked for.
4. `rejected`: until `approval_ttl_minutes` after the rejection the answer is 403 `{"error": "denied", "reason": "rejected"}`; after that the held request is removed and the call goes on as in 1.

Polling. The mock fetches decisions (section 6.2) from its cursor on every call that finds a held request, and whenever it is asked to. For each `decision.resolved` for a held request, and ignoring any other:

- `approve`: if `expires_at` has passed, or the request is already `expired`, the approval is late: the request becomes `expired`, a ledger entry of type `resolution`, decision null, the `approver` and outcome `refused:late_approval` is written, and `request.expired` with the reason `late_approval` is sent. Otherwise the mock releases exactly that request: it runs the tool's fake upstream with the held parameters, stores the response (the status 200 and the body of an allowed call; 502 `{"error": "upstream_error"}` if the upstream raised), sets `released`, writes a ledger entry of type `resolution`, decision `approved`, the `approver`, the grant ID in `approval_or_grant_ref` and outcome `executed` (`execution_error` if the upstream raised), and sends `request.executed` with that `grant_id`, the outcome `success` (`error` if the upstream raised) and the time it took. The grant's ID is read from its payload; hold and release does not check the grant.
- `reject`: the request becomes `rejected`, until the decision's `timestamp` plus `approval_ttl_minutes`.
- `expire`: the request becomes `expired`, with a ledger entry of type `resolution`, decision `expired` and outcome `expired_by_service`, and `request.expired` with that reason is sent.

Expiry. A held request whose `expires_at` has passed, checked on every call and every poll, becomes `expired` without waiting for the service: a ledger entry of type `resolution`, decision `expired` and outcome `ttl` is written, `request.expired` with the reason `ttl` is sent if the service can be reached, and nothing executes.

Outage. A call evaluates against the bundle it holds. When the bundle is missing or stale the mock refreshes it through the link, at most once every 30 seconds, with the same confirmation as the middleware (section 4.6), and if it still has no current bundle section 5.6 decides by the tool's tier. Held requests are not affected by an outage; they wait, and expire on the mock's own clock.

The mock does not check the caller's token again when it releases a request, and S11 to S21 do not apply to it.

Enforcement-point requests carry `Ritvo-Key-Id`, `Ritvo-Timestamp` and `Ritvo-Signature` (HMAC-SHA256 over method, path, timestamp and body hash). Requests with more than five minutes of clock skew MUST be refused. Presenting a grant: over MCP, in the request's `_meta` under the key `ai.ritvo/grant`, which works on every transport including stdio; over plain HTTP, the header `Ritvo-Grant: <jws>`.

### 6.5 Onboarding commands

All four read and write files in the current folder by default, never print a secret value, and never write over a file that exists unless this section says so.

`ritvo init --draft <file>`: the draft is a `ritvo.yaml` written by `ritvo diagnose` or `ritvo init --questionnaire` (section 8.5). The command adds `mode: observe`, `profile: local`, one `enforcement` entry (`id` from `--enforcement-id`, default `mcp-server`, type `mcp_middleware`, boundary `mcp`), `identity` from `--issuer` (the `iss` claim), `--audience` and `--jwks-url`, with `--name` (default `idp`) as the issuer's name, the default `claims_map` `{subject: sub, actor: act.sub, scopes: scope}` and `unattended: require_owner`, `secrets.backend` from `--secrets` (`keyring`, the default, `env_file` or `memory`), and, when the draft has none, `ladders: {high: [escalation_reviewer], timeout_minutes: 30}`. Anything the draft already has is kept. The result is written to `--out`, `ritvo.yaml` by default, and is refused if it exists. It is checked as a complete file (section 4.1) before it is written; a draft that cannot be completed, for example a tool with no tier, is refused with every problem listed, and nothing is written. If the secrets provider holds no signing key at `secret://ritvo/bundle-signing-key`, a new one is made and stored, and the terminal prints its key ID and never the key. The same is done for the grant signing key at `secret://ritvo/grant-signing-key` (section 4.5). A signing key that cannot be stored stops the command.

`ritvo apply`: compiles the config (section 4.6), signs the bundle with the signing key, and writes `bundle.path` and `bundle.keys` (section 4.1). The `policy_version` is one more than the version of the bundle already at `bundle.path` if it verifies with the keys already at `bundle.keys`, otherwise 1. `bundle.keys` keeps the keys it had and adds the key of this signature, so older bundles still verify. `grants.keys` is written the same way with the public grant signing key, which `ritvo apply` makes if there is none. Both files are written whole, a temporary file first. The command writes one ledger entry of type `policy_change` with the `policy_version`, `outcome` `applied` and no approver, and prints the version and the key ID. It refuses a config that is not complete and valid. In phase 1 there is no sign-off flow: the bundle is signed locally, and the command says so; the sign-off flow of section 5.5 is phase 3.

`ritvo check`: prints one line for each check, `ok`, `warn` or `FAIL`, and exits non-zero if any is `FAIL`. The checks are: the config loads as a complete file; the secrets provider (a provider that is for development is a `warn`); every `secret://` reference in the config resolves, by name only; the signing key is present and a valid seed; `bundle.keys` has at least one key and the bundle at `bundle.path` verifies with them (a missing bundle is a `FAIL`; a bundle older than its `max_age_minutes` is a `warn`, unless `decision_service` is set, when its age is reported as `ok`, because the service keeps it current while it is reachable; `check` cannot see whether the enforcement point has been confirmed lately); the bundle was compiled from the current config (a `warn` that names `ritvo apply` if the config has changed since); the Cedar engine loads the bundle and passes its canary; the ledger verifies; the grant signing key is present (a `warn` when it is not, as for an enforcement-only host) and `grants.keys` holds at least one key and, when this host holds the grant signing key, its public key (a `FAIL` otherwise); every tier that has an `ask` binding or a `high` tool, and every approval band, has a ladder whose roles each have at least one holder (a `FAIL`); a tool whose `approval_ttl_minutes` ends before its ladder could reach the last step, that is a TTL less than `timeout_minutes` times one less than the number of steps, is a `warn` that names both values; every `people` subject names a configured issuer; every person in `service.approver_keys` holds a role (a `warn` otherwise). With `--online` it also fetches each issuer's key set and the decision service's `/v1/keys`. When the bundle verifies, the authority diff (section 5.5) compares it with the config: `ok` when nothing is wider, otherwise one `warn` for each flag, one with the sign-off tier and owner teams, one naming tools with no `owner_team` if any, and one naming the flags not checked.

### 6.6 The demo

`ritvo demo <folder>` runs a folder that holds `server.py`, `ritvo.yaml` and `calls.yaml` in a temporary workspace, offline. It makes a throwaway identity provider (an Ed25519 key and a key set file), stores a signing key with the `env_file` provider in the workspace, runs `ritvo apply`, loads `server.py` (which builds an MCP server and calls `protect`, and defines `server` and `protection`), and sends each call of `calls.yaml` to the server's streamable HTTP application in process, with a token it signs. A call is `agent`, optionally `user`, `scope`, `tool` and `arguments`. The folder's `ritvo.yaml` names its key set `file://__JWKS_URL__`, which the demo replaces. The first pass runs in `observe` mode: it prints, for each call, whether it passed, what enforce mode would have decided and why, then the number of ledger entries and that the ledger verifies, then the answers `ritvo review --draft` would draft from them (section 8.3). It deletes its workspaces unless `--keep` is given. It is a demonstration and its tokens and keys are throwaway; nothing in it is a credential. `examples/mcp-demo` is the demo folder. The demo shows only the drafted Observe answers that are not `unknown`: an answer its one ledger holds no records for is left out.

#### The resolved ask

A folder whose `calls.yaml` has a `resolve` section gets a second pass after the observe pass, which ends with one ask approved and its call run (PRD R-DEL-1). A folder without the section behaves as above.

```yaml
resolve:
  call: { agent: acme.research, user: u-1842, scope: "orders:read orders:write", tool: broker.order, arguments: { symbol: ACME, order_value: 1200 } }
  refused_approver: alice      # owns the agent, so the service refuses them
  approver: bob
  rationale: "Within the order limit; scripted demo approval."
```

- The section. `call` (with `agent` and `tool`), `approver` and `rationale` are required and `refused_approver` is optional. Anything else is refused before either pass runs.
- Workspace. The pass runs in a second temporary workspace with its own ledgers, ask store and grant store. The folder's files are not changed and stay in `observe` mode: grants are never read in `observe` (section 5.12), so the demo sets `mode: enforce` in the workspace copy only, and adds `decision_service` and `service` there.
- Keys. The demo makes a throwaway HMAC key for the enforcement point and an approver key for each of the two people, stores the private parts with the `env_file` provider in the workspace and writes the public parts to `service.approver_keys`. `ritvo apply` makes the grant key.
- Service. The decision service is the application of section 6.2, built from the same config and served on `127.0.0.1`, on a free port chosen at run time, for the length of the pass: `protect` reports to it before it returns (section 5.12). The connection is loopback only and nothing leaves the machine: a proxy set in the environment is bypassed for `127.0.0.1`. Messages are signed as in section 6.2, and an approver decides with a signed request to `/v1/asks`: the demo has no other way to approve.
- Steps, in order. (1) The call is sent and refused with an escalation ID (section 5.8). (2) The demo waits until the service holds that ask. (3) `refused_approver`, if given, tries to approve and is refused with the service's code; `alice` gets `owner_of_agent`. (4) `approver` approves with `rationale`, which a `high` ask requires (section 5.2). (5) The same call is sent again with the same token, because a grant is bound to it (section 4.5), until it runs. A repeat joins the open ask (section 5.2), so no second ask is raised.
- Waiting. Each wait is on the state it needs, not on a fixed sleep, and gives up after 10 seconds, including the repeats of step 5. After the call has run, the demo waits until the service's ledger holds the grant's use and the outcome, which are also sent without being waited on. The ask is sent to the service without being waited on (section 5.12), and the middleware fetches decisions at most once every 2 seconds.
- Output. The terminal shows each step, names the approver as a scripted approver with a throwaway key, and says that no person approved anything. It then says that both ledgers of the pass verify. Routine log lines of this pass are left out and warnings still show. The drafted answers still come from the observe pass. `--keep` keeps both workspaces.
- Exit status. Non-zero, with the step that failed, if the ask is not raised, the refused approver is accepted, the approval is refused, the retry does not run or a ledger does not verify.

`ritvo/demo` connects the Governance OS and the enforcement point, as the test harness does. Neither side imports it, and the boundary between them is unchanged.

### 6.7 The approvals page and passkeys

Decisions of 4 December 2026 (phase 2, part C). The page is server-rendered (Jinja, autoescape on) with htmx (0BSD, vendored with its licence) and one small script for the browser's WebAuthn calls, all served from the package under `/ui/static/`; it loads nothing from another host. Passkeys are verified with the `webauthn` library (BSD-3-Clause). The service keeps passkeys in `service.passkeys`, a SQLite file apart from the ask store, and holds nothing else in it: challenges, enrolment codes and sessions are in memory, so a restart ends them.

- Enrolment. `POST /v1/approvers/{person}/enrol`, signed by that person's approver key (a signer who is not `{person}` is 403 `{"error": "not_you"}`), answers `{"code": <12 characters>, "expires_at": <time>}`. The service keeps only the SHA-256 of the code. A code is valid for 10 minutes and for one enrolment; asking again voids the earlier code. The person opens `/enrol` (a form for the person ID and the code, then the browser's passkey prompt). `POST /ui/enrol/options` and `POST /ui/enrol/verify` run the WebAuthn registration with attestation `none`, a resident key and user verification required, excluding the person's passkeys already held. The code is consumed on the verify. A person MAY hold several passkeys. The service stores for each its credential ID, public key, signature counter and creation time, and writes a ledger entry of type `admin`, outcome `passkey_enrolled`, `approver` the person.
- Login. `POST /ui/login/options` and `POST /ui/login/verify` run a WebAuthn authentication with no username: the passkey names the person through its user handle, which MUST equal the person its credential is stored for, and user verification is required. A success sets the cookie `ritvo_session`: 32 random bytes, base64url; the service keeps its SHA-256 and the person; it is `HttpOnly`, `SameSite=Strict`, `Path=/`, and `Secure` when `origin` is `https`. A session ends 10 minutes after login, or at `POST /ui/logout`. A login writes a ledger entry of type `admin`, outcome `passkey_login`. A session can list and read asks and ask for a decision challenge. It cannot decide anything.
- Reading. `GET /approvals` is the page; with no valid session it shows only the login. `GET /ui/asks` and `GET /ui/asks/{id}` are HTML fragments for the person of the session: the pending asks they may decide (section 5.4), and one ask. An ask shows its escalation ID, attempt, state, tool, action, tier, who asked (subject, actor and owner), its parameters as escaped text, the parameter hash, its step and role, when the step and the ask end, `linked_to` and `warnings`; with a text field for a rationale, and Approve and Reject. A rationale for a `high` ask is marked as required. The page never shows a grant.
- Deciding. Every decision needs a fresh passkey assertion. `POST /ui/asks/{id}/challenge` takes `{"outcome", "rationale"}` and answers WebAuthn assertion options for the passkeys of the session's person, user verification required. The challenge is the SHA-256 of the canonical JSON (section 4.9) of `escalation_id`, `attempt`, `fingerprint`, `outcome`, `rationale_sha256` (the hex SHA-256 of the rationale's UTF-8 bytes, or null when there is none), `person` and a random `nonce`, so the passkey signs the ask, the outcome and the rationale. It is valid for 2 minutes and for one use. `POST /ui/asks/{id}/decide` takes `{"outcome", "rationale", "challenge_id", "credential"}`. The service rebuilds the challenge from what it kept and what was sent, verifies the assertion against the stored public key (the origin and relying party ID of `service`, user verification required, and a signature counter that has not gone back), checks that the credential is the session person's, and only then calls the same `Asks.resolve` as `POST /v1/asks/{id}/resolve` with that person. The answer is the ask, or the same 404 and 409 codes. A challenge is spent by the first attempt to use it, whether or not the assertion verifies.
- Errors. A request with no valid session is 401 `{"error": "invalid_session"}`. A passkey that does not verify, a spent, expired or unknown challenge, an unknown credential or a bad code are all 401 `{"error": "passkey_refused"}`, and the reason goes to the service's log only. A body that is not the shape above is 400 `{"error": "invalid_request"}`. A `POST` under `/ui/` whose `Origin` header is not `service.origin` is 403 `{"error": "forbidden_origin"}`.
- Headers. Every page and fragment carries `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`. htmx is configured with `allowEval` off.
- The page is for approvers who hold a passkey. `ritvo approve` keeps its Ed25519 signature and does not open the page.

### 6.8 Notifications

Decisions of 4 December 2026. One webhook, `service.notify`; its `url` and `key` are read from the secrets store when the service starts, and a service whose references do not resolve starts with notifications off and logs that they do not resolve.

- When. Rule 11 of section 5.2. The notification for a step is queued in the ask store (an outbox), under the lock that guards the ask, straight after the ask opens or moves.
- Body. Canonical JSON: `{"notification_version": 1, "event_id": "ntf-<ask id>:<step>", "type": "ask.pending", "escalation_id", "attempt", "tier", "tool", "role" (the role at that step), "people" (the person IDs holding that role), "step", "step_expires_at", "expires_at", "link" (`service.origin` plus `/approvals`)}`. It holds no parameters, principal or rationale.
- Signing. `POST` to the URL with `Ritvo-Key-Id: governance-os`, `Ritvo-Timestamp` and `Ritvo-Signature`, the HMAC-SHA256 of section 6.1 made with `key`. A URL that is `http` is used only when its host is loopback or private (section 4.1); otherwise the delivery fails.
- Delivery. The service delivers due notifications every 15 seconds with the sweep, with a timeout of 10 seconds each. A response of 2xx is delivered. Anything else is retried after 30 seconds, 2 minutes, 10 minutes and 30 minutes; after the fifth failure it is given up. A notification whose ask is no longer `pending` at that step when its turn comes is dropped. Delivery never delays or changes an ask. Each delivery and each give-up is a ledger entry of type `admin` with the `event_id` of the notification and the outcome `notified` or `notification_failed`. The receiver SHOULD treat `event_id` as idempotent.

## 7. Inspector

Purpose: give anyone a fast, local, read-only answer to what agents and tools exist and who owns them, and feed that into Ritvo as a proposal.

Position: `inspector` is a separate package. The diagnostic never connects; the inspector may connect to MCP servers the operator names, only when told to. Its output is a file the rest of Ritvo reads.

Sources in v0:

| Source | What is read | Connects? | Phase |
| --- | --- | --- | --- |
| MCP configuration files | Server entries (name, transport, command or URL) in operator-named paths | No | 0 |
| Code and environment scan | Framework imports and the names of environment variables such as `*_BASE_URL` and `*_API_KEY`, never values, in operator-named directories (section 7.5) | No | 0 |
| Registry export | A client platform's agent export file, mapped by an adapter in `connectors/registry` (section 7.3) | No | 0 |
| MCP introspection | `initialize` and `tools/list` on a named server; tool annotations; for HTTP servers the OAuth protected resource metadata (RFC 9728) | Yes, with consent | 1 |
| Middleware self-report | The middleware sends `inventory.reported` at start-up and when listed tools change (section 5.12) | Already inside the client | 2 |

Rules:

- Read-only and local. No telemetry. No network traffic except to servers the operator names.
- The manifest in the output lists every path read and every server contacted.
- Never read environment values or print secrets. Config files are parsed in memory; values matching secret patterns are dropped before anything is written.
- Spawning a stdio MCP server runs the command in the config file. The inspector MUST NOT do so unless the operator passes `--connect` and confirms each server; it SHOULD suggest running in a sandbox.
- Tier proposals come from MCP annotations: destructive → `high`, read-only → `low`, otherwise `medium`. For a code tool they come from the catalogue in section 7.5. They are proposals, never decisions.
- Findings are inventory facts, not security verdicts. Rules in v0: `agent.no_owner`, `mcp.no_auth`, `tool.destructive_unowned`, `identity.shared_key_name`. `agent.no_owner` is an agent whose `owner` is null. `identity.shared_key_name` is a credential or key name used by two or more agents. `tool.destructive_unowned` is a tool with proposed tier `high` that is reached by no known agent, or by at least one agent whose `owner` is null; `subject` is the tool and `agents` the reaching agents with no owner. `mcp.no_auth` is an HTTP server whose `auth.anonymous` is `true`; `subject` is the server and `agents` is empty. A server that could not be introspected, or that asked for a credential, is not that finding: not known is not a pass and not a gap.

Feeding Ritvo: `ritvo import inventory.json` creates a draft change request containing new agents (owner unassigned blocks approval), tools with proposed tiers, and no bindings. It goes through the normal sign-off flow and the authority diff. It never edits `ritvo.yaml` directly. `ritvo diagnose` runs the gap rules over the draft. Re-running the inspector and importing again produces a diff of what changed.

Relationship to security scanners: tools such as Cisco's mcp-scanner (Apache-2.0) and Invariant's mcp-scan look for malicious tool descriptions and vulnerabilities, and some send tool descriptions to a remote service. The inspector answers a different question, authority, and runs fully local. A later version MAY ingest their reports as findings.

### 7.1 Config discovery

`ritvo inspect --defaults` reads the MCP configuration of the clients below from their well-known locations for the current OS. `ritvo inspect --config <client>:<file>` reads one file the operator names, in that client's format. `--config` may be given more than once. Project locations are resolved under `--project <dir>`, which defaults to the current directory. Both write servers to `mcp_servers[]` with `source: config`. They read files only, and never start or contact a server.

Locations read by `--defaults`. These paths were checked against each client's documentation on 19 October 2026. They are checked again before each release, and each has a fixture test on each OS.

| Location key | Client | File | Servers read from |
| --- | --- | --- | --- |
| `claude-code-project` | Claude Code | `<project>/.mcp.json` | `mcpServers` |
| `claude-code-user` | Claude Code | `~/.claude.json`; on Windows `%USERPROFILE%\.claude.json` | top-level `mcpServers` |
| `claude-code-local` | Claude Code | the same file | `projects.<project path>.mcpServers`, for every project listed |
| `claude-desktop` | Claude Desktop | macOS `~/Library/Application Support/Claude/claude_desktop_config.json`; Windows `%APPDATA%\Claude\claude_desktop_config.json` | `mcpServers` |
| `cursor-user` | Cursor | `~/.cursor/mcp.json`; on Windows `%USERPROFILE%\.cursor\mcp.json` | `mcpServers` |
| `cursor-project` | Cursor | `<project>/.cursor/mcp.json` | `mcpServers` |
| `vscode-user` | VS Code | `<User>/mcp.json` | `servers` |
| `vscode-profile` | VS Code | `<User>/profiles/<profile id>/mcp.json`, for every profile | `servers` |
| `vscode-workspace` | VS Code | `<project>/.vscode/mcp.json` | `servers` |

`<User>` is the VS Code user folder: macOS `~/Library/Application Support/Code/User`, Linux `~/.config/Code/User`, Windows `%APPDATA%\Code\User`. VS Code also reads `<project>/.mcp.json`. That file is read once, as `claude-code-project`.

Not built yet (verify). Each is checked against the client's documentation before it is built:

| Client or location | Why not yet |
| --- | --- |
| Claude Desktop on Linux | Claude Desktop is offered for Linux, but no config path is documented |
| `~/.copilot/mcp-config.json` (or `$COPILOT_HOME/mcp-config.json`) | Described in VS Code's documentation; to be checked against the Copilot CLI documentation |
| VS Code `settings.json` key `mcp` | An older layout; the current reference does not mention it |
| Windsurf `~/.codeium/windsurf/mcp_config.json` | Not checked yet |
| Codex CLI `~/.codex/config.toml` | Not checked yet |
| Gemini CLI `~/.gemini/settings.json` | Not checked yet |

`--config` clients: `claude-code`, `claude-desktop`, `cursor` and `vscode`. A `claude-code` file is read like `~/.claude.json`: top-level `mcpServers`, and `projects.<path>.mcpServers` if present. The whole file is one location with one key, so top-level and project servers share one set of IDs.

`--project` MUST name an existing folder and is accepted only with `--defaults`. Naming the same `--config` file twice, after resolving the path, is refused and nothing is written.

Home is pathlib's home folder: `HOME`, or `USERPROFILE` on Windows. `APPDATA` is read on Windows only. If it is not set, `claude-desktop`, `vscode-user` and `vscode-profile` are not checked and not listed in `manifest.paths`, and the terminal says that `APPDATA` is not set.

Server IDs:

- An ID is the location key, a dot and the normalised server name, for example `cursor-user.github`.
- Where one location holds several files or scopes, the key adds `-` and the first 8 hex characters of a SHA-256. That is the hash of the project path for `claude-code-local`, of the profile folder name for `vscode-profile`, and of the file path as given for `--config`. Project paths and file paths are never written to the inventory.
- `--config` keys are `<client>-config`, for example `cursor-config-1a2b3c4d.github`.
- The name is normalised to lower case. Any character outside `a-z`, `0-9`, `.`, `_` and `-` becomes `-`. Leading characters that are not a letter or digit are removed. An empty result becomes `server`. The ID is cut to 64 characters.
- If two servers in one location normalise to the same ID, the later ones get `-2`, `-3` and so on, in file order. The suffix is added after the cut, so the base is shortened to keep the ID within 64 characters.
- The same server in two locations is two entries. Nothing is merged.

Fields:

- A `command` or `url` that is not a string counts as absent.
- `transport`: `stdio` for `type` `stdio`. `http` for `type` `http`, `streamable-http`, `sse` or `ws`. With no `type`, `stdio` if there is a `command`, otherwise `http` if there is a `url`. A `type` that is not a string is an unknown type. When `type` is given it decides the transport even if the matching field is absent: `type` `stdio` with only a `url` gives `stdio` with `command` and `url` both null.
- `url`: for `http`, only the scheme, host and port. The path, query, fragment, and any user name and password are dropped, because some services put a key in the path. Scheme and host are written in lower case, and an IPv6 host in brackets. A URL that cannot be parsed, has no scheme or host, or has a port that is not valid is null. For `stdio`, `url` is null.
- `command`: for `stdio`, the executable name only: the first word of `command` split on whitespace, then the part after its last `/` or `\`. Never its arguments. For `http`, `command` is null.
- `auth`: null. It is set only by introspection (phase 1).
- The names of keys in `env` go to `manifest.env_names_seen`, each name once, sorted, together with names from other sources. Values are never read into the inventory. `headers`, `envFile`, `inputs` and every other field are ignored.

Rules:

- Every location checked is listed in `manifest.paths`, found or not, as the resolved path, each path once. The order is: registry exports, then the locations in the order of the table above, then `--config` files in the order given. For `vscode-profile`, the path is each `<profile>/mcp.json`, with profiles in order of folder name; the `profiles` folder itself is listed when it is missing or holds no profile folder. The ID hash for `--config` uses the path as given; the manifest uses the resolved path.
- `files_read` counts each file opened and read, once, even if it then fails to parse. `~/.claude.json` counts once for `claude-code-user` and `claude-code-local`, and a file reached by both `--defaults` and `--config` counts once.
- A missing file is not an error, including a file named with `--config`. The terminal reports it as missing.
- Files are read as strict JSON in UTF-8, with or without a byte order mark, and MUST hold one JSON object; any other file is unreadable. A file with comments or trailing commas is unreadable (section 12). A missing server section means no servers; it is not unreadable.
- A file that cannot be read or parsed, or whose server section is not an object, is listed in `manifest.unreadable`. In `~/.claude.json` and a `claude-code` file, a `projects` value or a project entry that is not an object counts the same way. Servers from the file's other sections are kept. Contents are never echoed, and the run continues.
- A server entry that is not an object, has neither `command` nor `url`, or has an unknown `type` is skipped. The terminal names the location key and the entry's position. It never shows the entry's values.
- Servers are written in the order of the locations above, and in file order within a file. In `~/.claude.json`, top-level servers come first, then each project's in file order.
- The terminal prints one line per location: the key, the number of servers found or `missing` or `unreadable`, and the path. `claude-code-local` has one line for all projects; `vscode-profile` has one line per profile.
- `--out` MUST NOT be any path in `manifest.paths` from this source, found or not. If it is, nothing is written.
- Home and app-data folders are resolved with `pathlib` and the variables `HOME`, `USERPROFILE` and `APPDATA` only. No other environment value is read, and no user name is hard-coded.
- This source writes MCP servers only. It writes no agents and no findings. `mcp.no_auth` needs introspection (phase 1).
- `--defaults` and `--config` can be combined with each other and with `--registry`, `--code` and `--owners`. They write a new inventory, so they cannot be combined with `--inventory`.

### 7.2 Report

`ritvo inspect --report` writes `report.html` beside `inventory.json`. It is the first thing most people will see, so it is part of the product, not an export.

Requirements:

- The report is generated from `inventory.json` alone, plus the previous inventory when one is given for the comparison. It does not scan again.
- It is one self-contained file: inline styles, scripts and data, the system font stack, and no network requests when opened. It states the SHA-256 of the inventory it was built from.
- It opens with a cover, a one-line summary of what was found, and four readings: agents, MCP servers, tools, findings. Below that a role switcher shows one view per reader, plus an all-views mode for print.
- Findings carry a priority and three fields: what was seen, why it matters, and the next step. Priority ranks by what an agent or server can reach and is not a measure of exploitability. The report says so on the page.
- Unknown is never shown as safe. A server that was not inspected, a tier that cannot be proposed and a tool list that is missing are shown as unknown, with the reason.
- Colour never carries meaning alone: every status has a label and a shape. Text meets WCAG AA contrast in light and dark. Tabs work from the keyboard.
- Print: a print stylesheet uses the light palette and puts each view on its own page. `ritvo inspect --pdf` renders the same file to PDF with a headless Chromium when one is installed (no Python package is needed, so there is no `ritvo[pdf]` extra). Without it, the user prints from a browser.
- `--redact` replaces agent, owner, server and tool names with stable short hashes and drops paths and commands, so a report can be shared outside the team.
- The report never contains secret values, raw configuration text, tokens, prompts or full tool descriptions (hashes only).

Views and what each one holds:

| View | Reader | Contents |
| --- | --- | --- |
| Platform engineer | Wires in the middleware | Tools per server by proposed tier; servers with transport, authorization and a suggested order; every tool with its annotations; the files each fact came from; next commands |
| Security | Checks exposure | Findings with priority; servers that run local code and whether the scan started them; scopes advertised by HTTP servers; credential names seen (names only) |
| Policy owner | Decides who may do what | Decisions needed with a suggested role for each; agents with owner, team and high-tier reach; an agent-by-server reach matrix |
| Auditor | Judges the evidence | Command, paths, files read and servers contacted; what the report does not show; changes since the previous scan; a starter control mapping with status; a sign-off block |

The starter control mapping covers inventory, named ownership, access control on tool servers, human oversight and logging. It is a starting point to review with a compliance lead and is not a conformity assessment. Areas the scan cannot see are marked not assessed.

Design reference: `docs/design/inspect-report-sample.html` is a sample with fictional data. It is a design target, not a template. The shipped report must not load web fonts or any remote resource.

#### Rules of the first build

Phase 0 builds the report from one inventory; the comparison, `--pdf` and `--redact` are defined in sections 7.8 to 7.10.

- `--report` is an option of `ritvo inspect`. It writes `report.html` in the folder of the inventory the report is built from: the folder of `--out` when the run writes an inventory, or the folder of `--inventory` when `--inventory <file> --report` is given without `--owners`. In that case nothing else is written and the inventory is not changed, and `--out` is refused because nothing is written there. The report is rendered from the inventory file that is hashed, read back from disk. `--inventory` without `--owners`, `--report` or `--compare` is refused. An inventory that cannot be read is refused and no report is written. An existing `report.html` is replaced.
- The SHA-256 on the page is that of the inventory file as written or read, in lower-case hex, and is the `sha256` shown on the cover and in the auditor view.
- The report is written out by the tool as finished HTML, so it reads without a script. A small script adds the role switcher and the tier filter. Without it every view is shown, in order. With it the switcher is a tab list: Left and Right arrows move between tabs and wrap, Home and End go to the first and last, and the page address fragment (`#security`) opens a view. The last tab shows all four views for print.
- The cover holds no organisation name, because an inventory has none. It shows the scan time, the tool and version, the number of paths and files read, and the inventory hash. The summary line states the counts of agents, MCP servers and tools, then, only when true, how many agents have no owner and how many servers were not inspected. The four readings are agents (with a named owner), MCP servers (inspected, and HTTP servers that advertise authorization), tools (proposed high tier, and tier unknown) and findings (priority 1).
- A server is inspected when its ID is in `manifest.servers_contacted`. For an HTTP server, authorization is "Unknown: not inspected" when `auth` is null, "None found" when `protected_resource_metadata` is false, and "Advertised" with its authorization servers otherwise. A stdio server is "Local process". The suggested order is "Inspect first" for a server not inspected, "Confirm authorization first" for one with none found, "Wrap early" when it has a high tier tool and "Wrap later" otherwise.
- A tool with a null `proposed_tier` shows the tier "Unknown". An annotation that is null shows "unknown", not "no". A tool found in code shows "found in code" in place of annotations. The tier bar of a server not inspected says "Not inspected: tools unknown".
- Findings are listed by priority, then in the order `tool.destructive_unowned`, `mcp.no_auth`, `agent.no_owner`, `identity.shared_key_name`, then by subject. Priority 1 ("Fix first") is `tool.destructive_unowned`, `mcp.no_auth`, and `agent.no_owner` for an agent known to reach a tool proposed at the high tier. Every other finding is priority 2 ("Review"). The three fields are written by the tool from the inventory: "Saw" states the facts (for `agent.no_owner`, how many tools found in code the agent reaches and how many are high tier, or that no reach is known), "Why" and "Next" are fixed text per rule.
- Policy owner view. Decisions needed are derived: name owners for the agents with none (role "Agent sponsor"); confirm that high tier tools ask on every call (role "Policy owner"); decide whether to inspect each server not inspected (role "Platform lead"). The agents table shows, for each agent, the high tier tools it is known to reach and the highest tier among them, or "Unknown" when no reach is known. The reach matrix has a column for each tool that some agent reaches and a row for each agent. The inventory does not record which agent uses which MCP server, so the matrix covers tools found in code only and the page says that reach to MCP servers is unknown, not absent.
- Security view. Servers that run local code are the stdio servers, with the executable name and whether the scan started them (it did when the ID is in `servers_contacted`). Scopes are listed for HTTP servers; a server not inspected shows "unknown: not inspected" and an inspected one with no scopes shows "none advertised". Credential names are the environment variable names in `manifest.env_names_seen` that end in `_API_KEY`, `_KEY`, `_TOKEN`, `_SECRET`, `_PASSWORD` or `_CREDENTIALS`, together with every agent's `credential`, each with the agents that use it. Names only.
- Auditor view. The inventory does not record the command line, so the view shows the manifest: tool, scan time, counts of paths, files read and unreadable files (the unreadable paths are listed), servers contacted, registry exports (platform, agents and the first 12 characters of the file hash), owner fields set from an overlay, and the number of environment names. "What this report does not show" always lists runtime traffic, permissions inside a server, approvals and bindings, which agent uses which MCP server, and whether an owner is the right person, and adds a line for each server not inspected. The change section says "Not compared" unless a previous inventory was given (section 7.8). The sign-off block has Prepared by, Reviewed by and Date.
- Control mapping statuses are "Evidence found", "Partial", "Gap" and "Not assessed". Inventory: not assessed when nothing was found; partial when any server was not inspected or any file was unreadable; otherwise evidence found. Named ownership: not assessed with no agents; evidence found when every agent has an owner; gap when none has; partial otherwise. Access control: not assessed with no HTTP servers; gap when any HTTP server shows no authorization; partial when any is not inspected; otherwise evidence found. Human oversight and logging are always not assessed, because a scan cannot see them.
- Next commands on the engineer view are only commands that exist in this version: the `--owners` and `--report` run on the inventory, and, for each platform whose export was not read, the export commands of section 7.3. `ritvo import` is not offered until it is built.
- Text meets a contrast ratio of 4.5 to 1 against its background in the light, dark and print palettes. A test checks every colour pair in the style block.

### 7.3 Registry exports

`ritvo inspect --registry <platform>:<file>` reads an agent list that the operator exported from a client platform with that platform's own tool, and writes its agents to `inventory.json` with `source: registry`. It reads only the named files and never calls the platform. `--registry` may be given more than once. `--out` sets the inventory path; the default is `inventory.json` in the current directory. Each run writes a new inventory from the sources it is given. `ritvo inspect` needs at least one `--registry`, `--code` (section 7.5), `--defaults` or `--config` (section 7.1), or `--inventory` with `--owners` (section 7.4).

Platforms:

| Platform | Export | Accepted file |
| --- | --- | --- |
| `agentcore` (AWS Bedrock AgentCore Runtime) | `aws bedrock-agentcore-control list-agent-runtimes --output json`; optionally `aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id <id> --output json` for each runtime | An object with `agentRuntimes` (list output), or one runtime object with `agentRuntimeArn` at the top (get output) |
| `vertex` (Google Vertex AI Agent Engine) | The `reasoningEngines.list` or `reasoningEngines.get` REST method, saved as JSON | An object with `reasoningEngines`, a JSON array of reasoning engines, or one reasoning engine object with `name` at the top |

Mapping to `agents[]`:

| Field | `agentcore` | `vertex` |
| --- | --- | --- |
| `id` | `agentcore.` and `agentRuntimeName` in lower case | `vertex.` and the last segment of `name` |
| `name` | `agentRuntimeName` | `displayName` |
| `platform` | `agentcore` | `vertex` |
| `platform_ref` | `agentRuntimeArn` | `name` |
| `framework` | null | `spec.agentFramework` |
| `owner` | null | label `ritvo-owner` |
| `owner_team` | null | label `ritvo-owner-team` |
| `credential` | `roleArn` (get output only) | `spec.effectiveIdentity`, else `spec.serviceAccount`, else null |

Rules:

- The reader copies only the fields in the mapping. It MUST NOT copy environment variables (`environmentVariables` in AgentCore, `spec.deploymentSpec` in Vertex) or any other field, and their values never reach the inventory, the terminal or an error. Unknown fields are ignored.
- A file with a non-empty `nextToken` (AgentCore) or `nextPageToken` (Vertex) holds one page only. The inspector stops with an error saying to export every page, and writes nothing.
- The same agent in several files (the same `platform_ref`) is one agent; a field that is null in one file takes the value from another. Two different `platform_ref` values that give the same `id` are an error.
- Owners come only from the two Vertex labels. A label value that is not a valid ID is ignored, the owner stays null, and the terminal names the agent and the label. Vertex label values cannot contain `.`, so an owner named in a label needs an ID without one. AgentCore exports carry no tags, so AgentCore owners are null until assigned through `agents.csv` (section 8.2) or `ritvo import`.
- A missing `agentRuntimeArn` or `agentRuntimeName` (AgentCore), or `name` (Vertex), is an error. Errors give the file name and the agent's position in the file, never field values other than IDs, and nothing is written.
- Findings from this source: `agent.no_owner` for each agent whose owner is null, and `identity.shared_key_name` for each credential that two or more agents share, with `subject` the credential and `agents` the agents that share it.
- The manifest lists each file in `paths`, counts it in `files_read`, and adds one `registry_exports` entry per file.
- The terminal prints the number of agents read from each file, the number of findings by rule, and the path written. Exit status: 0 when the inventory is written, non-zero otherwise.

Help and remedies:

- `ritvo inspect --help` ends with, for each platform, what to export and the command for each accepted file, with a suggested output file name: for `agentcore`, `list-agent-runtimes` to `agentcore-runtimes.json` and optionally `get-agent-runtime` per runtime to `agentcore-runtime-<id>.json`, which adds the role the runtime runs as; for `vertex`, the `reasoningEngines.list` REST method called with `curl` and a `gcloud` access token, to `vertex-reasoning-engines.json`. The inspect report (section 7.2) shows the same commands.
- A file that is missing, is not UTF-8 JSON, is not one of the accepted shapes, or whose agent list is not a list is refused with an error that ends with the export commands for that platform.
- A partial page is refused with what to re-export: for `agentcore`, without `--max-items` or `--no-paginate`, so the whole list is in one file; for `vertex`, with a larger `pageSize`, or with the `reasoningEngines` of every page combined into one JSON array.
- A Vertex owner label that is not a valid ID gives a warning that it was ignored and the field stays unknown.
- Errors about one agent (a missing required field, a name that gives no valid ID, an entry that is not an object) name the file and position and carry no remedy.
- A remedy never echoes a field value from the file.

### 7.4 Owner overlay

`ritvo inspect --owners <agents.csv>` sets `owner` and `owner_team` on the agents of an inventory from an `agents.csv` file (section 8.2). Registry exports often carry no owner (section 7.3), and an agent with no owner blocks approval of an import (section 7). The overlay assigns owners without anyone editing `inventory.json` by hand.

Use:

- With `--registry`, `--code`, `--defaults` or `--config`, the overlay applies to the inventory built in the same run.
- On its own, `--inventory <file>` names an existing inventory to read. That file is never changed. The result goes to `--out`.
- `--out` MUST NOT be the file named by `--inventory`. That is refused, and nothing is written.
- `--owners` needs one of those sources or `--inventory`. Without one, it is an error.

Reading the file:

- The file is read by the intake reader of section 8.2, in the format of section 8.2. No other format is accepted, and the file is named `agents.csv`.
- If `people.csv` is in the same directory, it is read too, and every `owner` MUST name a person in it.
- `owner` and `owner_team` are IDs under the rule of section 8.2. An invalid file is an error as in section 8.2, and nothing is written.
- Only `agent_id`, `owner` and `owner_team` are used. The other columns are validated as in section 8.2, and not merged.

Matching:

- A row matches the inventory agent whose `id` equals the row's `agent_id`. There is no other way to match.
- A row that matches no agent is a warning that names its line number and its `agent_id`. It is never dropped silently, and it does not stop the run.

Merging:

- A non-empty `owner` or `owner_team` sets that field on the matched agent.
- If the agent already has a different non-null value, the overlay wins.
- An empty cell never changes a field. A field that nothing sets stays null, meaning not known. It is never defaulted.
- Each field the overlay changes adds one entry to `manifest.owner_overlays` (section 4.8): `agent`, `field`, `previous` and `source_row`. A value equal to the one already there changes nothing and is not recorded.
- Each intake file read is listed in `manifest.paths` and counted in `manifest.files_read`.
- With `--inventory`, the result keeps the input's agents, MCP servers, tools, identity and manifest, adds the overlay's entries, and gets a new `generated_at` and `tool`.
- `agent.no_owner` and `tool.destructive_unowned` findings are worked out again from the merged agents. Other findings are kept as they were.

The terminal prints the number of fields set, how many of them replaced a non-null value, each warning, and the path written. Exit status: 0 when the inventory is written, non-zero otherwise.

### 7.5 Code and environment scan

`ritvo inspect --code <dir>` reads Python source in a folder the operator names and writes the agents it finds to `agents[]` with `source: code`, the actions it finds to `tools[]` with `source: code`, and the names of environment variables to `manifest.env_names_seen`. Source is parsed with Python's `ast` module. It is never imported or run, and no environment value is read. `--code` may be given more than once; naming the same folder twice is refused. It combines with every other source and with `--owners`, and not with `--inventory`.

What is read:

- Every `.py` file under the folder, in name order. Folders whose names start with `.`, and folders named `node_modules`, `__pycache__`, `site-packages`, `build`, `dist`, `venv`, `env`, `tests` and `test`, are skipped. Files named `test_*.py`, `*_test.py` and `conftest.py` are skipped. Symbolic links are never followed, to folders or to files.
- `.env.example`, `.env.sample` and `.env.template`, for variable names only: each line of the form `NAME=` or `export NAME=` gives `NAME`. A `.env` file, or any other `.env.*` file, is never opened, because it holds real values.
- A file larger than 1,000,000 bytes, a file that is not UTF-8, and a Python file that does not parse are listed in `manifest.unreadable`, and the run continues.

Agents:

- Each Python file that imports an agent framework or a model SDK is one agent. So is a file that imports an HTTP client (`httpx`, `requests` or `aiohttp`) and holds a string naming a model API host: `api.perplexity.ai`, `api.anthropic.com`, `api.openai.com`, `generativelanguage.googleapis.com`, `api.mistral.ai`, `api.groq.com`, `api.deepseek.com` or `api.cohere.com`. A host read from a variable at run time is not seen, and a file that only imports such a file is not an agent.
- Imports are read from `import` and `from ... import` statements anywhere in the file, including inside functions. A relative import is resolved against the file's own package.
- Frameworks, by module, in the order one is chosen when a file imports several: `langgraph` (langgraph), `crewai` (crewai), `autogen` and `autogen_agentchat` (autogen), `llama_index` (llama-index), `pydantic_ai` (pydantic-ai), `semantic_kernel` (semantic-kernel), `smolagents` (smolagents), `google.adk` (google-adk), `strands` (strands), `langchain` and `langchain_core` (langchain), `mcp` and `fastmcp` (mcp).
- Model SDKs: `anthropic`, `openai`, `google.genai`, `google.generativeai`, `mistralai`, `cohere` and `groq`. A file that imports only an SDK is an agent with `framework` null.
- `id` is `code.`, the folder's name, and the file's path inside it without `.py`, joined by `.`, in lower case, with any character outside `a-z`, `0-9`, `.`, `_` and `-` replaced by `-`: `agents/research.py` in `app` gives `code.app.agents.research`. An ID longer than 64 characters is cut to 55 and given `-` and the first 8 hex characters of the SHA-256 of the relative path. A clash gets `-2`, `-3` and so on, in scan order.
- `platform_ref` is the file's path inside the folder, with `/` as separator. `name`, `platform`, `owner` and `owner_team` are null.
- `credential` is the first variable name the file reads that ends in `_API_KEY`, `_KEY`, `_TOKEN`, `_SECRET`, `_PASSWORD` or `_CREDENTIALS`, or null. An SDK that reads its key without the file naming it leaves `credential` null: unknown, not absent.

Tools found in code:

- A file makes a catalogue call when it calls one of the SDK's methods below and the SDK is imported by the file itself or by a project file it imports directly. A call is matched on the names along the call target, through attributes and calls: `self.kite.place_order(...)` and `smtplib.SMTP(host).send_message(...)` both match.
- Catalogue, with the proposed tier. `kiteconnect` (`high`): `place_order`, `modify_order`, `cancel_order`, `exit_order`, `place_gtt`, `modify_gtt`, `delete_gtt`. `stripe` (`high`): `create`, `confirm` or `capture` after one of `PaymentIntent`, `Charge`, `Refund`, `Transfer`, `Payout`, `payment_intents`, `charges`, `refunds`, `transfers`, `payouts`. `smtplib` (`medium`): `send_message`, `sendmail`. `slack_sdk` (`medium`): `chat_postMessage`. `twilio` (`medium`): `create` after `messages`.
- Each file and SDK with at least one catalogue call is one tool. `id` is the file's ID, built as for agents, a `/` and the SDK; `calls` lists the matched calls, written `method` or `Object.method`. Hashes are null and annotations all null.
- Reach: the project files a file imports, as above, are followed transitively. `reached_by` lists, sorted, every agent whose file is the tool's file or leads to it. Only static imports are seen.

Environment variable names:

- Names come from string literals in `os.environ[...]`, `os.environ.get`, `os.environ.setdefault`, `os.environ.pop` and `os.getenv`, and the same calls through `from os import environ, getenv`. A name built at run time is not seen.
- Every name seen, from code and from the example files, goes to `manifest.env_names_seen`, sorted and each once. Values, including default values in the code, are never read into the inventory.

Rules:

- The manifest lists each folder in `paths` as the resolved path and counts each file read in `files_read`.
- Findings are worked out again over every agent and tool in the inventory: `agent.no_owner`, `identity.shared_key_name` for a credential name two or more agents read, and `tool.destructive_unowned` (section 7).
- `--out` MUST NOT be inside a `--code` folder. That is refused, and nothing is written.
- The terminal prints, for each folder, the number of Python files read and the agents and tools found, then the findings by rule.
- Python only in this version. Other languages are an open item (section 12).

### 7.6 MCP introspection

`ritvo inspect --connect <server-id>` connects to the MCP servers the operator names, reads what they offer, and adds it to the inventory. It is the only place the inspector connects, and it never connects unless it is told to. It needs the `mcp` extra (`pip install ritvo[mcp]`) and the official SDK.

- `--connect` may be given more than once. Each ID MUST be a server read in the same run by `--defaults` or `--config`: only those runs hold the full address or command, which the inventory deliberately does not. An ID that is not one of them is an error that lists the valid IDs, and nothing is written. `--connect` cannot be combined with `--inventory`.
- Consent. Nothing connects until a person agrees to that server. For each named server, in the order given, the terminal says what will happen and asks `y/N`, with `N` as the default: for an `http` server, "connect to <scheme and host> and ask for its tools, with no credential"; for a `stdio` server, "run <the executable name> with the arguments from your config, then ask it for its tools", with the advice to do so in a sandbox. The arguments, the URL's path and query, and environment values are never printed. `--consent <file>` replaces the prompts for a run that has no terminal: the file is written by a person, `consent_version: 1` and `servers: [<server-id>, ...]`, and the tool never writes it. With `--consent`, a named server that is in the file connects and one that is not is skipped with a message, and there are no prompts at all. A server that is declined or skipped is left exactly as it was and is not in `manifest.servers_contacted`.
- A `stdio` server is started with the executable and arguments from its config entry, without a shell, in an environment that holds only `PATH`, `HOME`, `USERPROFILE`, `APPDATA`, `SYSTEMROOT`, `TMP` and `TEMP`, each as it is in the inspector's own environment. The `env` values of the config entry are not passed, and neither is anything else of the inspector's environment, so a credential in either never reaches the server. A server that cannot start that way is not introspected, which is recorded as a warning and is not a pass. The server is stopped when the answer has been read.
- An `http` server is asked first for `/.well-known/oauth-protected-resource` (RFC 9728) at its origin, with no credential: if it answers with a JSON object, `protected_resource_metadata` is `true` and `authorization_servers` and `scopes_supported` are its fields of those names that are lists of strings; if it answers 404, `protected_resource_metadata` is `false`. It is then sent `initialize` and `tools/list` with no credential. If `tools/list` answers, `anonymous` is `true` and the tools are read; if the server answers 401 or 403, `anonymous` is `false` and no tools are known. Any other failure, or no answer within 10 seconds, leaves the server as it was, with a warning that names the server and a reason code and never the response.
- The tools of an introspected server are written as `source: mcp` tools (section 4.8): `description_hash` and `input_schema_hash` are hashes of the canonical JSON of the description text and of the input schema, and the text itself is never kept; `annotations` are the tool's `readOnlyHint`, `destructiveHint`, `idempotentHint` and `openWorldHint`, each `null` when the server does not give it. The proposed tier is `high` when `destructive` is true; otherwise `low` when `readOnly` is true; otherwise `medium` when at least one of the two is known to be false; otherwise `null`, unknown. It is a proposal only. Tools are written in the order the server listed them.
- A server contacted is added to `manifest.servers_contacted` once its answer has been read. Findings are worked out again over the whole inventory, including `mcp.no_auth` (section 7). The terminal prints one line for each named server: its ID and `introspected`, `declined`, `skipped` or `failed (<reason code>)`, with the number of tools.
- An inventory from a run that connected still holds no secret, no tool description, and no URL path.

### 7.7 Import

`ritvo import <inventory.json>` writes a draft change request: a proposal of what to add to `ritvo.yaml`, so that it can go through the sign-off flow (section 5.5) and the authority diff when that exists (phase 3). It reads files only. It never edits `ritvo.yaml`, never applies anything, and never proposes a binding: who may do what is for a person to decide.

- The inventory is read with section 4.8. `--config <file>` is an existing `ritvo.yaml`, read as a draft or complete file (section 4.1), so the proposal holds only what that file does not already have: an agent or tool whose ID is in it is `unchanged` and counted, not listed. Without `--config` everything is new.
- `--out` is where it is written, `change-request.draft.yaml` by default. It is refused if it exists.
- The file:

```yaml
change_request_version: 1
status: draft
inventory: { name: inventory.json, sha256: <hex> }
base: { name: ritvo.yaml, sha256: <hex> }      # or null without --config
proposed:
  agents:
    - { id: acme.research, platform: null, owner: null, owner_team: null, source: code }
  tools:
    - { id: demo-mcp/place_order, server: demo-mcp, proposed_tier: high, source: mcp }
unchanged: { agents: 0, tools: 0 }
blocked_by:
  - { rule: agent.owner_missing, subject: acme.research }
  - { rule: tool.tier_unknown, subject: demo-mcp/list_things }
```

- An agent with no owner is in `blocked_by` as `agent.owner_missing`: a change request with a new agent that nobody is accountable for cannot be approved. A tool whose `proposed_tier` is null is `tool.tier_unknown`. Each list is in the order of the inventory, and `blocked_by` is agents first and then tools. The file holds IDs, tiers and hashes only: no credential name, no URL, no command and no path.
- Terminal: the counts proposed and unchanged, the number that block approval, and the path written. Exit status 0 when it is written.

### 7.8 Comparison with a previous scan

`ritvo inspect --compare <previous.json>` compares the inventory of this run with an earlier one, and `--report` then shows the result. It needs a run that writes or reads an inventory (`--report`, with or without `--inventory`). The previous file is read with section 4.8, never changed, and refused if it cannot be read.

- Things are matched by ID. For agents, servers and tools it finds those added, those removed, and those changed. An agent changed is one whose `owner`, `owner_team`, `platform`, `framework` or `credential` differs; a server one whose `transport`, `url` or `auth` differs; a tool one whose `proposed_tier`, `annotations`, `description_hash`, `input_schema_hash` or `reached_by` differs. Findings are matched by `rule` and `subject`: new findings and resolved findings. Lists are in the order of the inventory they come from, removed ones in the order of the previous one.
- `inventory.diff.json` is written beside the inventory: `diff_version` 1, the name and SHA-256 of both inventories, and the added, removed and changed lists, each changed item with the names of the fields that differ and their old and new values (never a value that the inventory itself does not hold). It is written with `--compare` whether or not `--report` is given, and replaced if it exists. With `--redact` it is written with the same hashed names as the report.
- The auditor view's "Changed since the previous scan" section lists the same, with counts, and the engineer view's header shows the number of changes. With no `--compare` it says "Not compared. No previous inventory was given."
- Terminal: one line with the counts added, removed and changed for each of agents, servers and tools, and the new and resolved findings.

### 7.9 Redacting a report

`--redact` makes a report that can leave the team. It changes what is shown and never the inventory file.

- The report is built from a redacted copy of the inventory. In it, every agent ID, agent name, owner, owner team, server ID, tool ID, credential name and environment variable name is replaced by `h-` and the first 8 hex characters of the SHA-256 of the name, so the same name is the same hash everywhere in the report and in the diff. A tool ID `<server>/<name>` is `<hash of server>/<hash of name>`; the SDK name in a code tool's ID, and its calls, are catalogue names and stay. An environment variable name keeps its ending when it ends in `_API_KEY`, `_KEY`, `_TOKEN`, `_SECRET`, `_PASSWORD` or `_CREDENTIALS`, as `h-1a2b3c4d_API_KEY`, so the security view can still tell what it is.
- Paths and commands are dropped: `manifest.paths` and `manifest.unreadable` become empty lists (the counts stay), `platform_ref` is null, `command` is null and `url` is null.
- Finding subjects are hashed with the same rule. The inventory's SHA-256 on the page is that of the original file, and the cover says the report is redacted.
- A hash of a short, guessable name can be guessed. The report says so on the page: `--redact` removes names but is not anonymisation.
- A test checks that no name of a fixture inventory appears in a redacted report or diff.

### 7.10 PDF

`ritvo inspect --pdf` writes `report.pdf` beside `report.html`, from the same file, and implies `--report`. It needs a Chromium-based browser, found by looking on the path for `chromium`, `chromium-browser`, `google-chrome`, `google-chrome-stable`, `chrome` and `msedge`, and at the usual install places on macOS and Windows. It runs the browser without a shell, headless, with `--print-to-pdf`, `--no-pdf-header-footer` and a temporary profile folder that it removes, on the local file only. Nothing is fetched, because the report has no remote resource. If no browser is found, or the browser fails or writes nothing, the command says so, names `report.html` as the file to print from a browser, and exits non-zero; `report.html` has been written. An existing `report.pdf` is replaced only when the new one has been written whole.

## 8. Diagnostic

Files in, report out. Areas of the gap review: which agents exist and what they can do; who may approve what; what happens when nobody answers; how the rules change; what record exists. Scoring is rule-based with four levels per area (section 8.1). Gap rules over a draft `ritvo.yaml`: no named approver; owner can approve own agent; no escalation path; no approval expiry; policy change with no second person; high tier set to allow; shared keys; unattended agent with no owner. They are defined in section 8.5.

### 8.1 Gap review

`ritvo review <answers.yaml>` reads a file of answers to 17 fixed questions in the five areas, scores each area, and writes a one-page result. It reads one file, makes no network calls and holds no credential.

Levels, used for each question and each area:

| Level | Meaning |
| --- | --- |
| `gap` | The control is known to be missing |
| `needs_validation` | Nobody could say whether the control exists, or the answer rests on assertion with no evidence. It is not a failure and gets no credit toward `in_place` |
| `partial` | The control exists for some agents or some of the time, or informally |
| `in_place` | The control exists, is written down and applies to every agent |

An unanswered question is `not_answered`. It is never scored as `in_place`. Order from worst to best: `gap`, `needs_validation`, `partial`, `in_place`.

A known gap and an unknown are different facts. Scoring them alike would read an uninformed first pass as an accusation, so they are kept apart and the report shows how much of the result rests on evidence (see Scoring and Provenance below).

Questions. Every question also accepts `unknown`, which scores `needs_validation`. (Before version 0.2 of this spec, `unknown` scored `gap`.)

| ID | Question | `gap` | `partial` | `in_place` |
| --- | --- | --- | --- | --- |
| **Agents and what they can do** | | | | |
| `agents.inventory` | Is there a list of every AI agent in use, including those built outside the central IT or platform team? | `none` | `partial` | `complete` |
| `agents.owner` | Does every agent have a named person who is accountable for it? | `none` | `some` | `all` |
| `agents.reach` | For each agent, is it written down what it can access and do, and which of its actions are high risk? | `none` | `some` | `all` |
| `agents.new_tools` | When a new tool or capability becomes available to an agent, what happens before the agent can use it? | `automatic` | `informal` | `needs_decision` |
| **Who may approve what** | | | | |
| `approval.named` | When an agent needs approval for something outside its normal permissions, who decides? | `no_one` | `informal` | `named_role` |
| `approval.self` | Can an agent's owner, or the person who asked the agent to do the task, approve that agent's own request? | `yes` | `not_prevented` | `prevented` |
| `approval.context` | When someone approves, do they see exactly what they are approving: the agent, the person who asked the agent to do the task, the tool and the parameters? | `no` | `partly` | `yes` |
| **What happens when nobody answers** | | | | |
| `escalation.path` | If the approver does not respond, does the request move to someone else? | `no` | `ad_hoc` | `defined` |
| `escalation.expiry` | Do approvals expire, and are they tied to the one request they approve? | `no` | `some` | `all` |
| `escalation.waiting` | While a request waits for a decision, what does the agent do? | `proceeds` | `held_no_rule` | `rule_by_risk` |
| `escalation.stop` | Can an agent be suspended immediately during a run, and is it decided who may do it? | `no` | `informal` | `named_role` |
| **How the rules change** | | | | |
| `policy_change.second_person` | Does a change to an agent's permissions need approval from someone other than its author? | `no` | `sometimes` | `always` |
| `policy_change.owners` | Does a change that affects a team's systems need that team's sign-off? | `no` | `informal` | `required` |
| `policy_change.versioning` | Can you say which version of the rules was in force when a given decision was made? | `no` | `partly` | `yes` |
| **What record exists** | | | | |
| `record.decisions` | Is every approval and refusal recorded with who decided, when and why? | `no` | `partly` | `yes` |
| `record.tamper` | Could the record be changed or deleted without anyone noticing? | `yes` | `logged` | `no` |
| `record.identity` | Does the record show both the agent and the person who asked the agent to do the task, with a distinct identity for each agent? | `no` | `agent_only` | `both` |

Answer values use these option IDs. For `record.tamper`, `logged` means changes are possible but are themselves logged; `no` means the record is append-only or tamper-evident. For `agents.new_tools`, `automatic` means the agent can use a new tool as soon as it appears. For `escalation.stop`, `informal` means an agent can be stopped but nobody is named to do it.

Answers file:

```yaml
review_version: 1
organisation: Example Logistics Ltd   # optional; shown on the result
answers:
  agents.inventory: partial
  agents.owner: some
  approval.self: not_prevented
  # questions left out are not_answered
basis:                                # optional, per question; see Provenance
  agents.inventory:
    source: derived                   # observed | derived | documented | asserted
    evidence: inventory.json sha256:<hash>   # a reference, never a value
notes:                                # optional, one line per question
  agents.owner: Finance agents have owners; support agents do not.
```

Validation: `review_version` MUST be `1`. A file with `review_version: 0` is also accepted. Every `unknown` in it is read as `needs_validation`, and the file is not rewritten. The terminal prints a message that names the file, says it was read as version 0, and says grades may improve because unknown answers no longer count as a gap. The result notes that the answers file is version 0. An unknown question ID or option ID is an error that names the valid IDs, and nothing is written. An omitted question is `not_answered`.

Scoring, per area:

1. If no question in the area is answered, the area is `not_answered`.
2. Otherwise the area takes the lowest level among its answered questions, in the order above: one gap makes the area a gap, and one `needs_validation` keeps it from being better than `needs_validation`.
3. If some questions in the area are unanswered, the area cannot be `in_place`: it is capped at `partial` and marked incomplete with the number answered.
4. If no answered question in the area has a basis of `observed` or `derived`, that is, every answered question is `documented` or `asserted`, the area cannot be `in_place`: it is capped at `partial`, and the result says why. An answer with no `basis` is `asserted`. The cap applies to the area; each question keeps its own level.

There is no total score across areas. Each area also shows its evidence coverage: how many of its questions have a `basis` of `derived` or `observed`, out of the questions in the area. A `documented` answer is not counted. Coverage is a count, not a score.

Provenance. `basis` records where an answer came from. `derived` means read from a file or registry export, `observed` means taken from logs or records, `documented` means the answer rests on a document a person supplied, such as a policy or a delegation-of-authority matrix, and `asserted` means a person said so. From strongest to weakest the bases are `observed`, `derived`, `documented`, `asserted`. Both bases that a machine reads outrank a document, because a document shows intent, not operation. `evidence` is a reference, such as the SHA-256 of `inventory.json` and a `manifest.registry_exports` entry, and MUST NOT contain a value from a file, a credential value, or any secret. For a `documented` answer it is the document's file name, without its folders, and the SHA-256 of its bytes: `<name> sha256:<hex>`. The file itself is never read or copied by Ritvo. The name `basis` is used so it is not confused with `agents[].source`, which says how an agent was discovered.

A `null` in an inventory is not known. An answer drafted from a `null` is `needs_validation`, never `gap` and never a pass.

Output:

- `review.html` beside the answers file, or at `--out`. It is one self-contained file under the same rules as the inspect report (section 7.2): inline styles, the system font stack, no network requests, light and dark themes, every level shown with a label and a shape as well as colour, and a print stylesheet that fits one page.
- It shows the organisation, the date, the SHA-256 of the answers file, the five areas with their levels and evidence coverage, and for each question scored `gap`, `needs_validation`, `partial` or `not_answered`: the answer given, its basis, why it matters, and a next step. It states that the answers are self-reported and that the result is not a conformity assessment.
- It MUST NOT contain the answers file's path. Notes are shown as plain text, escaped.
- The terminal prints one line per area with its level and the path of the written file.
- Exit status: 0 when the result is written, whatever the levels; non-zero when the answers file is invalid.

### 8.2 Intake templates

Three CSV files record what an organisation has today: its agents, the tools they use, and the people who own and approve them. `ritvo diagnose` reads them, with a registry export or a delegation-of-authority matrix where available, to draft `ritvo.yaml` and run the gap rules. A file filled in for a real organisation is client data and MUST NOT be committed to a public repository.

`ritvo diagnose --templates <dir>` writes the three blank templates into `<dir>`, each one a header row only, and creates `<dir>` if it does not exist. If any of the three files already exists it writes nothing and exits non-zero. It reads no other file and makes no network calls. Filled-in examples for a fictional organisation are in `examples/intake/`.

File format, for all three files:

- UTF-8, with or without a byte order mark. Comma-separated, quoted as in RFC 4180.
- The first row is the header. Column names are exact and lower case; their order is free. An unknown or repeated column, or a missing required column, is an error that names the valid columns.
- A list cell holds values separated by `;`. Spaces around values are ignored.
- An empty cell means not known, and `unknown` means the same where a column takes fixed values. Not known is never read as a safe default: an empty `tier` is not `low`, and an empty `owner` is not an owner.
- Fixed values, including `unknown`, are matched ignoring case: `High` reads as `high`. Column names and IDs are matched exactly.
- Rows whose cells are all empty are ignored. A row with fewer cells than the header has the missing cells empty; a row with more cells than the header is an error.
- An ID is 1 to 64 characters from `a-z`, `0-9`, `.`, `_` and `-`, starting with a letter or digit. IDs are unique within their file, except `person_id` in `people.csv` (below). Team IDs and role names follow the same rule.

`agents.csv`:

| Column | Required | Meaning |
| --- | --- | --- |
| `agent_id` | yes | The agent's ID; becomes `agents[].id` |
| `name` | no | Display name |
| `platform` | no | Where the agent runs, as free text, for example `copilot-studio` or `custom` |
| `built_by_team` | no | The ID of the team that built it |
| `owner` | no | The `person_id` of the person accountable for it |
| `owner_team` | no | The ID of the team accountable for it |
| `mode` | no | `attended`, `unattended` or `both` |
| `credential` | no | The name of the credential, key or service account the agent uses to call tools. A name only, never a value |
| `tools` | no | List of the `tool_id`s the agent can use today |

`tools.csv`:

| Column | Required | Meaning |
| --- | --- | --- |
| `tool_id` | yes | The tool's ID; becomes `tools[].id` |
| `system` | no | The system or server the tool acts on |
| `access` | no | `read` or `write`. Anything that changes or deletes data, sends a message or moves money is `write` |
| `description` | no | One line on what the tool does |
| `tier` | no | `low`, `medium` or `high` |
| `owner_team` | no | The ID of the team that owns the system; becomes the `owner_team` of bindings to this tool |
| `approval_ttl_minutes` | no | A whole number of minutes, at least 1; becomes `tools[].approval_ttl_minutes` |

`people.csv`:

| Column | Required | Meaning |
| --- | --- | --- |
| `person_id` | yes | The ID used in `owner` and `deputy`. Use an ID, not an email address or full name. It MAY repeat: see below |
| `team` | no | The ID of the person's team |
| `roles` | no | List of role names, for example `policy_author; escalation_reviewer; finance` |
| `deputy` | no | The `person_id` who acts when this person is absent; never the person themselves |

A person who holds several roles MAY be written on several rows, one role or several on each. The rows of one `person_id` are merged into one person: their roles are joined, and a `team` or `deputy` given on more than one row MUST be the same on each, otherwise the later row is a problem that names the line of the first. A role given twice for the same person is a problem. The row of a single person with a `;` list in `roles` is read as before. The count of people is the count of distinct `person_id`s.

Validation:

- `owner` and `deputy` MUST name a person in `people.csv`, and `tools` MUST name tools in `tools.csv`, when that file is given. Any of the three files may be absent; references into an absent file are not checked.
- An error gives the file name, line and column, and nothing is written, except the corrected copy that `--fix` writes (below). An error MUST NOT echo a cell's content, except an ID or a fixed value, shortened to 40 characters.
- The `credential` column is compared across agents to find shared keys (section 8). Its value is never written to a report or to the draft `ritvo.yaml`.

Checking intake files with `ritvo diagnose <dir>`:

- `ritvo diagnose` takes either an intake folder or `--templates <dir>`, not both and not neither. `--fix` needs an intake folder. At least one of the three files MUST be in the folder; otherwise the error says how to write blank ones.
- The files are read with the rules above. When they are valid, the terminal prints one line per file: for `agents.csv` the number of agents and how many have no owner; for `tools.csv` the number of tools and how many have no tier (empty or `unknown`); for `people.csv` the number of people. A file that is absent is shown as not given, and for `tools.csv` and `people.csv` the line says which references were not checked. The count of people is the count of distinct `person_id`s. The command then goes on to write the diagnosis of section 8.5 (with `--fix` it writes only a corrected copy, below), and the exit status is 0.
- When they are not valid, every problem is printed on its own line, nothing is written, and the exit status is non-zero. If any problem has a mechanical fix, the terminal says how many do and that `--fix` writes a corrected copy.

Suggested fixes. Each problem may carry a mechanical fix, which `--fix` applies, or a hint, which is never applied:

- Column name: a name that is not valid is trimmed, put in lower case, and each run of spaces and hyphens becomes `_`. If the result is a valid column that is not already in the header, it is the fix, and the rows are checked under the fixed header in the same run. Otherwise the hint names the closest valid column. When a header problem has no fix, that file's rows are not checked in this run.
- ID: in every ID column, and for each item of a list of IDs, each run of whitespace becomes `_` and the value is put in lower case. If the result is a valid ID, it is the fix. A value containing `@` has no fix. In `person_id`, `owner` and `deputy`, a value containing whitespace or `@` has no fix either: the error says to use a `person_id`, not a full name or an email address. A name or an email address is never turned into an ID.
- Fixed value: the hint names the closest of the column's values, including `unknown`.
- Reference: for an `owner` or `deputy` not in `people.csv` the hint names the closest `person_id`; for a tool not in `tools.csv`, the closest `tool_id`.
- The closest candidate is the one most similar to the value, with a similarity ratio of at least 0.6 as computed by Python's `difflib.SequenceMatcher`. If none reaches it, there is no hint.
- A fix or a hint is an ID, a column name or a fixed value, shortened to 40 characters. It never carries other cell content.

The corrected copy (`ritvo diagnose <dir> --fix`):

- If the files are valid, the terminal prints the summary and that there is nothing to fix, and nothing is written; the diagnosis of section 8.5 is not written either. If no problem has a mechanical fix, the problems are printed, nothing is written, and the exit status is non-zero.
- Otherwise the copy is written to `<dir>/corrected/`, one file for each intake file in `<dir>`, under the same name. If `<dir>/corrected` already exists, nothing is written and the exit status is non-zero. The files in `<dir>` are never changed.
- Only fixed cells and fixed column names change. The rest is written back as CSV: UTF-8 without a byte order mark, CRLF line endings, fields quoted only where needed (RFC 4180). Blank rows are kept. A fixed row shorter than the header is padded with empty cells. A row with more cells than the header is written back unchanged. A file that cannot be read into rows (not UTF-8, not valid CSV, no header row, or a header problem with no fix) is copied byte for byte.
- The copy is then checked with the same rules. If problems remain, they are printed and the exit status is non-zero. Otherwise the summary of the copy is printed and the exit status is 0. Hints are left for a person to apply.
- The copy is client data, like the files it was made from.

### 8.3 Drafted answers

The inspector comes first. Where an inventory exists, the answers file is drafted from it, and a person confirms the draft instead of composing it.

- The draft is written as a separate file. It is never written over an answers file, and it is never scored until a person has confirmed it.
- Each of the 17 questions is routed one of three ways. **Derive**: read from files or an export. **Observe**: taken from logs or records. **Ask**: only a person can say. A question routed to a person stays `not_answered` in the draft.
- Every drafted answer carries a `basis` and an `evidence` reference. A `null` in the inventory becomes `needs_validation`.
- Routing, as a first reading from the question text (verify each against the inventory fields that exist when this is built):

| Route | Questions |
| --- | --- |
| Derive | `agents.inventory`, `agents.owner`, `agents.reach` |
| Observe | `record.decisions`, `record.identity`, `agents.new_tools`, `approval.self`, `escalation.waiting` (from the ledgers, below) |
| Ask | `approval.named`, `approval.context`, `escalation.path`, `escalation.stop`, `record.tamper`, `escalation.expiry`, `policy_change.second_person`, `policy_change.owners`, `policy_change.versioning` |

- Checked against the inventory (section 4.8), an inventory holds no approval expiry, no policy change data and no version of the rules, so `escalation.expiry`, `policy_change.second_person`, `policy_change.owners` and `policy_change.versioning` are routed to a person until a source for them exists. They moved from Derive to Ask for that reason. An intake file or an observe-mode record may later supply them.
- The Observe questions are drafted from the ledgers given with `--ledger <file>`, which may be given more than once: the middleware's ledger (it holds the decisions, section 4.7) and the decision service's ledger (it holds the asks, approvals, refusals and executions, section 5.2 rule 10). The entries of all of them are read together; the same file twice is an error. Each ledger is read, never written, and MUST verify (section 4.7), otherwise the command stops and nothing is written. A question the ledgers given hold no records for is drafted `unknown`, with a note that says so.
- Each is drafted with `basis.source: observed` and `basis.evidence: <name> sha256:<head hash>[; <name> sha256:<head hash>]... question sha256:<digest>`, one name and head hash for each ledger given, where the head hash is the `hash` of the last entry of that ledger, and the digest is the SHA-256 of the canonical JSON of the counts the answer used. An entry with a `principal` and a `mode` is an observed decision. An answer drafted from the ledgers is carried by `--previous` under the same rule as one drafted from the inventory: only if the digest is unchanged, which a ledger that has grown will not be.
- `record.identity`: no observed decisions is `unknown`. If every observed decision has an actor ID, and every attended one also a subject, it is `both`; if any lacks an actor, `no`. A request with no accountable human at all is not a reason for `no`: the question is whether the record shows both when both exist. Its note says how many decisions, and how many attended and unattended.
- `record.decisions`: no observed decisions is `unknown`. Otherwise `partly`, never `yes`: the ledger holds who, when and why for each decision it saw, but a decision with no principal (a refused token) is not kept, and no approval has been recorded yet, so it cannot show that every approval and refusal is. A person who knows better changes it. Its note counts the decisions and those with a `would_decide` of `ask` or `deny`.
- `approval.self` and `escalation.waiting` count only ledgers that record asks, that is have an `escalation` entry with decision `ask`, which is the decision service's ledger. The mock's ledger and the middleware's hold approvals and runs of the same requests, and counting them too would count each twice. Given only ledgers that record no asks, both are `unknown` and the note says to add the decision service's ledger.
- `agents.new_tools` (decision of 17 December 2026): an observed decision with the flag `unknown_tool` is a call to a tool the bundle does not know. None: `unknown`. If any of them was allowed (it ran, as in observe mode): `automatic`. If all were refused: `needs_decision`. `informal` is never drafted. The note counts how many ran and how many were refused, and says that a refusal shows the tool could not be used, not that a named role decides. The digest is of those two counts.
- `approval.self`: a `resolution` entry with the outcome `refused:owner_of_agent` or `refused:requester` shows the control refused an approver who owned the agent or made the request: `prevented`. Without one: `unknown`, because an ask nobody tried to approve for themselves does not show it would have been refused. `yes` and `not_prevented` are never drafted: the ledger holds no risk tier, so an approval by the agent's owner or the requester may be a low tier one, which is allowed (section 5.4). The note counts the refusals, the approvals, and the approvals by an approver who is the agent's owner or whose ID is the requester's subject ID (a person who is mapped to the subject through `people` is not matched), and says the ledger holds no tier. No asks recorded: `unknown`.
- `escalation.waiting`: an ask is an `escalation` entry with decision `ask` and no outcome, by fingerprint. If the request of any ask ran (a `resolution` with outcome `success` or `error`, or a `grant` entry accepted) before an `approved` entry for the same fingerprint, or with none: `proceeds`. If asks were recorded and none did: `held_no_rule`. None recorded: `unknown`. `rule_by_risk` is never drafted, because the ledger does not show that a rule by tier was set; a person who knows it was changes the answer. The note counts the asks and those that ran before a decision. The digest of `approval.self` and `escalation.waiting` is of the counts of asks, approvals, approvals by the owner or requester, runs before a decision and refusals.

The command. `ritvo review --draft <inventory.json> [--out <file>]` reads one inventory and writes a draft answers file. It reads that one file, makes no network call and holds no credential.

- With `--draft`, the argument is an inventory, not an answers file. The inventory is read with the rules of section 4.8. If it cannot be read, or is not valid (including a `schema_version` other than the current one), the error says why, nothing is written and the exit status is non-zero.
- The draft is written to `answers.draft.yaml` beside the inventory, or to `--out`. If the target exists, nothing is written and the exit status is non-zero: a draft is never written over any file. `--out` MUST NOT be the inventory itself.
- The file is an answers file (section 8.1) with `review_version: 1`, a top-level `draft: true`, no `organisation`, and an `answers`, `basis` and `notes` entry for each question drafted. Questions routed to a person or to observation are left out, so they are `not_answered`.
- `ritvo review <file>` refuses a file that has `draft: true`: the error says it is a draft, that a person should read it, change what is wrong and remove the `draft` line, and nothing is written. The refusal is the only effect of the key; a draft is scored only after a person has confirmed it by removing the line.
- Every drafted answer has `basis.source: derived` and `basis.evidence: <inventory file name> sha256:<hex> question sha256:<hex>`: the file name without its folders, the SHA-256 of the file's bytes, and the question digest (below). A drafted answer is a proposal. Its note is one line of counts, never an agent ID, an owner or a tool name.

Drafting rules for the three Derive questions. N is the number of agents in `agents[]`.

| Question | Draft |
| --- | --- |
| `agents.inventory` | N is 0: `unknown`. N is 1 or more: `partial`. An inventory shows the agents a scan found, not that none was missed, so `complete` is never drafted |
| `agents.owner` | N is 0: `unknown`. Every agent has an `owner`: `all`. Any agent has `owner: null`: `unknown`. A null owner is not known, so `none` and `some` are never drafted |
| `agents.reach` | An agent has recorded reach when its ID is in the `reached_by` of at least one tool. N is 0: `unknown`. Every agent has recorded reach: `all`. Some do and some do not: `some`. None does: `unknown`. A scan that found no reach does not show there is none, so `none` is never drafted |

- `agents.reach` reads reach the scan found. It does not show that anyone wrote it down, and a `proposed_tier` is a proposal only, so a tier never changes the answer. The note says how many tools have a proposed `high` tier, so the person can judge the high-risk part of the question.
- A `null` in the inventory is never drafted as a gap and never as a pass (section 8.1).
- The note says what the answer rests on, for example `3 of 5 agents have an owner recorded.` or `2 of 5 agents reach a tool found by the scan; 1 tool has a proposed high tier.`
- Terminal: one line per drafted question with its answer, a line saying how many questions are left to a person, and the path written. Exit status 0 when the draft is written.

Question digest. The digest of a question is the SHA-256 of the canonical JSON (keys sorted, separators `,` and `:`, UTF-8, non-ASCII kept) of the part of the inventory that decided the answer:

| Question | What is hashed |
| --- | --- |
| `agents.inventory` | The sorted list of agent IDs |
| `agents.owner` | The list of `[id, owner]` for every agent, sorted by ID |
| `agents.reach` | `{"agents": <sorted agent IDs>, "tools": <list of [id, proposed_tier, sorted reached_by] for every tool, sorted by ID>}` |

Additive re-run. `ritvo review --draft <inventory.json> --previous <answers.yaml>` drafts from a new inventory and keeps what a person has already settled. `<answers.yaml>` is an answers file (section 8.1) or an earlier draft; it is read, never changed, and a `review_version` 0 file is refused with a message to convert it. Each answer in it is treated as follows:

- A `derived` answer to one of the three questions in this section is compared with the new draft. If its evidence has a question digest and it equals the new digest, the previous answer, basis and note are carried unchanged: a person may have edited the answer after the first draft, and that confirmation survives. If the digest differs, or the evidence has no question digest, the question is drafted again from the new inventory and listed as changed.
- Every other answer in the previous file is carried unchanged with its basis and note: an `asserted`, `documented` or `observed` answer, or a `derived` answer to some other question. Its source is not this inventory, so this inventory cannot show that it changed.
- A drafted question that the previous file did not answer is drafted and listed as new.
- `organisation` is carried. The result is a new draft file with `draft: true` and is written under the rules above: a separate file, never over any file, and never scored until a person has removed the line.
- Terminal: for each of the three questions, its answer and `carried`, `changed` or `new`; for a changed answer, the previous answer as well; a line with the number of other answers carried; and the path written.

### 8.4 Delegation-of-authority import

Most organisations keep their delegation of authority (DoA) as a spreadsheet owned by finance or legal. `ritvo import-doa <matrix.csv>` reads that spreadsheet as the organisation keeps it, exported as CSV, and turns it into draft approval bands (section 4.1) and the roles they name. Nobody rewrites the matrix into a Ritvo format. The command reads files only, never edits the matrix, and never writes `ritvo.yaml`. A matrix, its mapping file and its draft are client data and MUST NOT be committed to a public repository.

Input:

- One CSV file per run: the sheet that holds the matrix, exported with the spreadsheet's own "Save as CSV". `.xlsx` is not read.
- UTF-8, with or without a byte order mark. A file that is not UTF-8 is refused with a message to export again as "CSV UTF-8".
- The delimiter is `,`, `;` or tab, detected from the file and confirmed. The proposal is the one that gives rows the most filled cells (the median over rows); a tie goes to `,`, then `;`. Quoting as in RFC 4180. Spaces around cells are ignored, and rows whose cells are all empty are skipped.
- Title rows, blank rows and note rows above the header are allowed. The proposed header row is the first row with at least two filled cells and at least half as many as the widest row. Merged cells arrive as one filled cell followed by empty cells; an empty decision cell under a filled one continues the decision above it. A row with an empty decision cell and no decision above it is a problem and is skipped.

Layouts. Two layouts are read and turned into the same records:

- **Wide**: one row per decision, one column per authority level. A cell holds that level's limit for that decision.
- **Long**: one row per decision and level, with a column for the level and a column for its limit.

Example, wide:

| Decision | Ref | Manager | Director | CFO | CEO |
| --- | --- | --- | --- | --- | --- |
| Supplier payment | F-01 | 10,000 | 100,000 | 1,000,000 | Unlimited |
| Customer refund | S-04 | 500 | 5,000 | | |
| New supplier contract | L-02 | — | R | A | A |

The same, long:

| Decision | Approver | Limit |
| --- | --- | --- |
| Supplier payment | Manager | 10,000 |
| Supplier payment | Director | 100,000 |

Every layout becomes records of one shape: decision, role, limit, where the limit is a number, unlimited, or no authority. Bands are derived from those records alone, so a new layout needs only a new way to read rows.

Proposed layout and columns. Columns are named by their header cell; a blank or repeated header cell is named `column <n>`.

- The layout is long when one header names a level (it contains `approver`, `approved by`, `authority`, `level`, `role`, `signatory` or `delegate`) and another names a limit (`limit`, `threshold`, `up to`, `amount`, `value` or `max`). Otherwise it is wide.
- The decision column is the first other header containing `decision`, `action`, `activity`, `transaction`, `category`, `matter`, `item` or `description`; failing that, the first column holding text that does not read as limits; failing that, the first column.
- In the wide layout, the level columns are the columns other than the decision column in which at least half the filled cells read as a limit, unlimited, no authority or a letter code. In the long layout, a row with an empty level cell is skipped.

Reading cells:

- A number, with thousands separators, an optional currency symbol or ISO 4217 code, and an optional suffix `k`, `m` or `bn` (any case), is a limit. Whether `.` or `,` is the thousands separator is detected from the file and confirmed; the other one is the decimal mark. Groups after the first hold exactly three digits, so with `,` as the separator `10,00` is not a number. The proposal is the separator seen more often between digit groups; a tie goes to `,`. A number that comes to zero is no authority.
- `unlimited`, `no limit`, `any` and `full` are unlimited. An empty cell, `-`, an en or em dash, `n/a`, `none` and `0` are no authority. Matching ignores case and surrounding spaces.
- A letter code, one or two letters such as `A`, `R` or `I`, is asked about once per code: it means approves without limit, or no authority. The proposal is approves for `A` and no authority for any other code. Only approval gives a role a place in a ladder.
- Any other value in a level cell is a problem: it is reported by line and column, and that cell is read as no authority.
- One currency per matrix, detected from symbols and codes and confirmed. The symbols read are `€` (EUR), `$` (USD), `£` (GBP), `¥` (JPY) and `₹` (INR); a three-letter upper-case code next to the number is read as that code. A matrix with more than one currency, or a currency other than the one confirmed, is a problem; the draft uses the confirmed one. No currency at all is allowed; the draft's `currency` is then null.

From records to bands, for each decision:

- Each distinct limit becomes the `up_to` of a band, in ascending order. A last band without `up_to` is added.
- A band's ladder lists every role whose limit is at least the band's `up_to`, or unlimited, ordered from the smallest limit to the largest, then the unlimited roles in column order. The first role is the lowest level with enough authority, and the ask moves upward from there.
- The last band's ladder lists the unlimited roles. If there are none, its ladder is empty and the problem "no approver above <limit>" is reported.
- A decision with no role holding authority is reported and gives no bands.
- The same decision and role with two different limits is a problem; the smaller limit is used, and a number is smaller than unlimited. A cell with no authority never conflicts with a limit.

Roles. A level name becomes a role ID: lower case, each run of characters outside `a-z`, `0-9`, `.`, `_` and `-` becomes `_`, leading characters that are not a letter or digit and trailing `_` are removed, and the result is cut to 64 characters. `VP Finance` becomes `vp_finance`; `CFO / COO` becomes `cfo_coo`. When nothing is left, the proposal is `role`. The proposed ID is confirmed and MUST be a valid ID. Approvers are roles only: a name in a level column is read as a role, and `people.csv` (section 8.2) says who holds each role.

Linking decisions to tools. The matrix speaks of business decisions; bands belong to tools. With `--intake <dir>`, the `tools.csv` and `people.csv` in that folder are read with the rules of section 8.2:

- For each decision the closest tool is proposed, by the similarity of the decision text in lower case to each `tool_id`, read with `.` and `_` as spaces, and to its `description` in lower case, with the ratio of section 8.2. With no tool close enough, the proposal is none. The operator accepts it, picks other tools from `tools.csv`, or links none. A decision may link to several tools.
- For each linked tool the operator confirms the parameter the limit applies to, which MUST be a valid ID. The proposal is `amount`.
- An `--intake` folder whose files are not valid is refused, with the problems and a pointer to `ritvo diagnose <dir>`, and nothing is written.
- Without `--intake`, or without `tools.csv`, the operator types tool IDs, which MUST be valid IDs, or links none.
- A decision linked to no tool is kept in the draft as unlinked, never dropped.
- If two decisions link to the same tool, that is a problem: the tool gets no bands until a person chooses between them in the mapping file.
- With `people.csv`, each role that nobody holds is reported.

Confirmation and the mapping file:

- The command proposes how to read the file: the delimiter, the header row, the layout, the decision column, the level columns and their role IDs (or, for the long layout, the level and limit columns), the number format, the currency, the meaning of each letter code, and the link of each decision to tools and a parameter. Columns it does not use, such as `Ref` or `Notes`, are listed as ignored.
- Each proposal is shown with its default. Pressing Enter accepts it; the operator may type another answer. An answer that is not valid is refused with the reason, and the question is asked again. Nothing is written until every question is answered.
- The answers are saved beside the matrix, in a file named after it: `doa.csv` gives `doa.mapping.yaml`. The file holds `doa_mapping_version: 1`, the matrix's SHA-256, the delimiter, the header line and its cells, and every answer. A later run whose header line still holds the same cells reuses the mapping and asks only about decisions, levels or codes it does not cover. A run whose header has changed asks again from the start and replaces the mapping only after the new answers are confirmed. A mapping file that is not valid is refused, naming the fields, and nothing is written.
- `--no-input` never asks: it uses the mapping file and fails, writing nothing, if there is no mapping file or any question is unanswered. CI and scripts use it.
- The mapping file is the contract for any front end. A later interface (phase 1) asks the same questions and writes the same file.

Output:

- A draft beside the matrix, named after it (`doa.csv` gives `doa.draft.yaml`), replaced on each successful run. It holds `doa_draft_version: 1`; `source` with the file name and SHA-256; `roles`, in the order of the levels, each with its holders from `people.csv`, or an empty list when `people.csv` was not given; `tools`, each with `id`, the `decision` it came from, and `approvals` in the shape of section 4.1; `unlinked`, the decisions linked to no tool, each with its bands; and `problems`. A decision with no authority has no bands, and a tool linked to it is left out of `tools`.
- The draft is a proposal. It never edits `ritvo.yaml`. `ritvo diagnose` will merge it into the draft `ritvo.yaml` (section 6.3), and any change to `ritvo.yaml` goes through section 5.5.
- The terminal prints the ignored columns, each problem, the number of decisions, roles, linked tools and problems, and the paths written. Exit status: 0 when the draft is written, non-zero otherwise. A problem in the matrix does not stop the draft; it is listed in it.
- Errors and problems name the line and column. The terminal and the draft show decision names and level names, because a person must recognise them to confirm; they never show any other cell content.

### 8.5 Draft ritvo.yaml, authority matrix and gap report

`ritvo diagnose <dir>` turns the intake files (section 8.2) and, when given, a delegation-of-authority draft (section 8.4) into three things: a draft `ritvo.yaml`, a static authority matrix, and a gap report. It reads files only, holds no credential and connects to nothing. Everything it writes is a proposal. It never approves, signs, activates or publishes, and it never edits a `ritvo.yaml` that exists. Its output for a real organisation is client data and MUST NOT be committed to a public repository.

Command:

```
ritvo diagnose <dir> [--doa <file>] [--out <dir>] [--fix]
```

- `<dir>` is the intake folder of section 8.2. The files in it are checked first, with the rules and the exit status of that section. If they are not valid, nothing is written.
- `--doa <file>` is the `<name>.draft.yaml` that `ritvo import-doa` wrote (section 8.4). It is read with its `doa_draft_version`, and a file that is not valid is refused with the field named, and nothing is written. Without it, no approval bands are drafted and every rule that needs them reports not known.
- `--out <dir>` is where the outputs go. The default is `<dir>/diagnosis/`. The four files below are replaced on each successful run; no other file there is touched. `--out` MUST NOT be `<dir>/corrected`, and MUST NOT be a file; either is refused before anything is written. `--doa` and `--out` need an intake folder and cannot be combined with `--templates`. `--fix` cannot be combined with `--doa` or `--out`: with `--fix` the command only writes the corrected copy of section 8.2, and on valid files it says there is nothing to fix and writes no diagnosis.
- Inventory as an input is not in this version (section 12).

Outputs, deterministic: the same files give the same bytes, apart from `generated_at` in `diagnosis.json`. Agents, tools, people and bindings keep the order of the files. UTF-8, LF line endings (CRLF in the CSV). The four files are built before any is written, so a failure leaves the folder as it was.

| File | What it is |
| --- | --- |
| `diagnosis.json` | `diagnosis_version` 1, `generated_at`, the tool and version, the name and SHA-256 of every input file (names only, no paths), the agents, tools and people as read, the roles and their holders, the proposed bindings, the findings, what was not drafted and notes. The other three files are built from it. The credential's name is not in it: an agent holds only the other agents it shares a credential with. |
| `ritvo.draft.yaml` | A draft in the shape of section 4.1 |
| `authority-matrix.csv` | One row for each agent and tool that the agent can use today |
| `gap-report.html` | The findings and the matrix on one page |

#### What the draft holds

The draft is partial on purpose. It holds only what the inputs say, and nothing else is invented.

- `mode: observe` and `profile: local`.
- `agents`: for each row of `agents.csv`, `id`, `owner`, `owner_team` and `mode` (`attended`, `unattended`, `both`). A cell that is empty is written as `null`, never defaulted. The name of the credential is never written (section 8.2).
- `tools`: for each row of `tools.csv`, `id`, `tier` (`null` when not known, never `low`) and `approval_ttl_minutes` (omitted when empty). With `--doa`, `approvals` from the draft, in the shape of section 4.1, for each tool it links. `match` is not drafted, because intake cannot say it.
- `bindings`: one for each agent and tool pair in `agents.csv`, with `owner_team` taken from the tool. The decision is proposed from the tier: `high` → `ask`; `medium` → `ask`; `low` → `allow`; not known → `ask`. Nothing is drafted as `deny`, and a tier that is not known is never read as `allow`.
- `roles`: every role named in `people.csv` or in the DoA draft, each with all its holders (below). `policy_author` and `escalation_reviewer` are filled the same way when `people.csv` names them. `cool_off_minutes` is not drafted.
- Not drafted, and listed as such in `diagnosis.json` and the report with the reason: `enforcement`, `identity`, `secrets`, `policy_sections`, `ladders`, `tools[].match`, `cool_off_minutes`. The draft is not expected to pass `ritvo check`. It says what is missing and does not guess.

Changes to section 4.1 that the draft needs:

- `roles` maps a role name to a list of person IDs. A single ID is read as a list of one. Today the file maps each role to one person, while `people.csv` and a DoA can give a role several holders. This settles that open item.
- `agents[].mode` is `attended`, `unattended` or `both`.
- A `null` `tier` is allowed in a draft. `ritvo check` rejects it in a file that is to be used, and a tool whose tier is not known is treated as needing a decision, never as `low`.

#### Facts and their basis

The rules read facts. Each fact has a basis (section 8.1): a fact from an intake file is `asserted`, because a person filled the file in; a fact from the DoA draft is `documented`, because it comes from a document a person supplied. A finding carries the bases of the facts it rests on, and shows the weakest. Evidence outranks assertion, so a finding that rests only on `asserted` facts says so.

The facts: for each agent its owner, mode and the tools it can use; for each tool its tier and `approval_ttl_minutes`; for each person their roles and deputy; for each tool linked in the DoA draft, its approval bands and ladders. The tools an agent can use today are taken as reach: the agent can call them, and Ritvo is not in the path yet.

#### Gap rules

Each rule gives one of three results: **gap**, a known absent control; **not known** (level `needs_validation`), where a file the rule reads was not given or the cell it needs is empty; or no finding. An empty cell means not known (section 8.2), so a rule never reads it as a gap. Every finding names its rule, its subject, the agents and tools involved, what was seen, why it matters, a next step, and the bases of the facts it rests on (strongest first, so the last is the weakest). A finding that is not known also says what would settle it. The credential name is never shown.

Files. A rule reads the files in its "Reads" column. If any of them was not given, the rule is not run for any subject: it gives one finding that is not known, with subject `*`, that names the files it needs. This is said once for the rule and not once for each agent or tool. `--doa` is the DoA draft; the other names are intake files.

Tiers. A rule that needs a `medium` or `high` tool looks only at tools of that tier that at least one agent can use. A tool whose tier is not known is not evaluated by those rules; `tier.high_allow` reports it as not known.

| Rule | Subject | Reads | Gap when | Not known when |
| --- | --- | --- | --- | --- |
| `approver.none` (no named approver) | tool | agents, tools, people, DoA | the DoA draft does not link the tool, no role in its ladder has a holder in `people.csv`, or a band of its ladder is empty (the draft's "no approver above" problem), so that some requests have nobody to answer | never, once the files are given |
| `approver.self` (owner can approve own agent) | agent | agents, tools, people, DoA | the agent's owner holds a role in the ladder of a tool the agent can use, or is the deputy of someone who does (section 5.4) | the agent has no owner |
| `escalation.none` (no escalation path) | tool | agents, tools, people, DoA | fewer than two people could answer in turn: the holders of the ladder's roles and their deputies. A tool with nobody to ask is left to `approver.none` | never, once the files are given |
| `expiry.none` (no approval expiry) | tool | agents, tools | never | `approval_ttl_minutes` is empty |
| `policy.one_person` (policy change with no second person) | role | people | nobody holds `policy_author` or `escalation_reviewer`, or one person is the only holder of both | never, once the file is given |
| `tier.high_allow` (high tier set to allow) | tool | agents, tools | the tool's tier is `high` and an agent can use it today, so no ask stands in the way | the tier is empty or `unknown` and an agent can use the tool |
| `credential.shared` (shared keys) | the agents, joined by `+` | agents | two or more agents have the same `credential`. The finding names the agents, not the credential | never |
| `unattended.no_owner` (unattended agent with no owner) | agent | agents | `mode` is `unattended` or `both` and `owner` is empty | `mode` is empty and `owner` is empty |

A tool an agent can use is one in that agent's `tools` list. A finding is listed gap first, then by rule in the order of the table, then by subject.

`tier.high_allow` describes today, before Ritvo: the draft proposes `ask` for the same pair.

A rule that needs a file that was not given says which one, once. The terminal and the report show the number of gap and not known findings for each rule.

#### The authority matrix

`authority-matrix.csv` has one row for each agent and tool in `agents.csv`: `agent_id`, `agent_name`, `owner`, `owner_team`, `mode`, `tool_id`, `system`, `access`, `tier`, `tool_owner_team`, `proposed_decision`, `approval_ladder` (roles, `;`-separated, empty when none), `ladder_holders` (person IDs, `;`-separated), `gaps` (the rules whose findings name the agent, and the tool when the finding names tools; `;`-separated, in the order of the table; a finding that is not known is written `rule:unknown`). A value that is not known is an empty cell. Values are written as CSV (section 8.2, RFC 4180, CRLF), and a cell that starts with `=`, `+`, `-`, `@`, tab or carriage return is written with a leading `'` so that a spreadsheet does not read it as a formula.

#### The gap report

`gap-report.html` is built from `diagnosis.json` alone, under the rules of section 7.2: one file, inline styles and script, the system font stack, no network requests, light and dark themes, a label and a shape on every status, text at 4.5 to 1 contrast, and a print stylesheet. It states the SHA-256 of every input file and of `diagnosis.json`. It shows:

- the count of gap and not known findings, by rule;
- each finding, gaps first, with what was seen, why it matters and the next step, and the weakest basis it rests on;
- an agent-by-tool grid of the proposed decision, with the tier;
- what was not drafted and why, and which input would fill each rule that reports not known;
- a statement that the intake is self-reported, that the draft is a proposal, and that the report is not a conformity assessment.

It shows agent IDs and names and tool IDs and descriptions, in the grid, so that a person can recognise them, and no credential name and no other cell content. A finding for a missing file rests on no fact, and shows an empty basis. A starter control mapping is not in this version (section 12).

#### Terminal and exit status

The terminal prints the intake summary of section 8.2, then one line for each rule with its gap and not known counts, then the paths written. The exit status is 0 when the files are written, whatever the findings, and non-zero when the intake or the DoA draft is not valid.

### 8.6 Interview

`ritvo review --interview <answers.yaml> [--out <file>]` asks the person the questions that are still not answered, and records what they type. It uses plain prompts: there is no model, no network call and no credential, so it cannot approve, sign, activate or publish anything. It writes only the new answers file described here. The file contract is the answers file of section 8.1, which a person or a later interface can write directly; the prompts only fill it in.

- `<answers.yaml>` is an answers file or a draft (section 8.3), read with the rules of section 8.1 except that `draft: true` is accepted. A `review_version` 0 file is refused with a message to convert it. An invalid file is refused with the problem named, and nothing is written.
- The questions asked are those with no answer in the file, in the order of section 8.1. Every question that already has an answer is left as it is and is not asked.
- For each question the terminal shows the question, the option IDs, and `unknown`. An empty reply leaves the question unanswered. Any other reply must be an option ID or `unknown`, otherwise the question is asked again.
- Each reply is recorded in `answers` with `basis: {source: asserted}` and no `evidence`: a person said so. An interview never records another basis.
- Everything else in the file is carried over unchanged: `organisation`, existing answers, bases, notes and, if it was there, `draft: true`. The file is written again as YAML, so comments in it are lost.
- The result is written to `<name>.interview.yaml` beside the input, or to `--out`. If the target exists, or is the input, nothing is written and the exit status is non-zero. If no question is unanswered, nothing is written and the terminal says so. Exit status 0 when the file is written.
- Terminal: after the last question, the number of answers recorded and the path written. A file the interview wrote from a draft is still a draft.

### 8.6.1 The interview as a governed agent

An assistant can run the interview of section 8.6 for a person. It does so as an agent that Ritvo governs like any other. `examples/interview-agent` is the working example: an MCP server that `protect` wraps (section 5.12), with its own `ritvo.yaml`. Some limits hold whatever the mode, because the server's code fixes them: the paths, the two tools, no change to an answer, and the `asserted` basis. The rest are Ritvo's own rules and hold when the middleware enforces them: only the registered agent with its bindings can call the tools, and every call is in the ledger. In `observe` mode, as the example's `ritvo.yaml` is set so that `ritvo demo` can run it, a call from any agent passes and is recorded with what enforce mode would have decided. It needs the `mcp` extra; the command line and the diagnostic do not import `mcp`, and the diagnostic still makes no network call and holds no credential. The model, if there is one, is the operator's own and is not part of Ritvo.

- The operator fixes two paths when the server starts: the answers file (or draft) to read, and the proposals folder to write. An assistant passes a question ID and a reply and never a path, so it cannot reach `ritvo.yaml`, a bundle or the ledger. The server does not start if the input is missing, unreadable or `review_version` 0.
- The agent is registered with an owner and has two bindings, both `allow` at the low tier: `interview.open_questions`, which takes no arguments and returns each question that has no answer with its ID, text and the replies it accepts; and `interview.record_answer`, which takes `question_id` and `reply`. There is no tool that approves, signs, applies or publishes anything, and adding one is a change to the policy that goes through the usual sign-off.
- `interview.record_answer` records one reply as `asserted` with no `evidence`, as in section 8.6, and never another basis. It refuses, and writes nothing, when the question is not one of section 8.1, when the question already has an answer (an `observed`, `derived` or earlier `asserted` answer is never changed), or when the reply is not one of the question's options (`unknown` is one) or is empty. It returns the question ID, the basis and the number of questions still open.
- The result is `<name>.interview.yaml` in the proposals folder, created on the first recorded answer and written again on each one after it, so a later call and a restart read it and not the input. The input is never written. `organisation`, existing answers, bases and notes, and `draft: true` if it was there, are carried over unchanged. Calls are handled one at a time.
- The middleware writes each call to the ledger like any other (section 5.12); the assistant cannot write the ledger.
- The example runs with `RITVO_INTERVIEW_ANSWERS=examples/interview-agent/answers.yaml RITVO_INTERVIEW_PROPOSALS=<a new folder> ritvo demo examples/interview-agent`, which runs the two scripted calls in `observe` mode; without both variables the server exits with a message that names them. Use a new proposals folder for each run, because the scripted answer is refused once the question has one.
- Ritvo cannot tell that a reply is a person's. It records what it is given as `asserted`, which section 8.1 caps and section 9 says is shown as such.

### 8.7 Questionnaire init

`ritvo init --questionnaire [--out <dir>] [--no-input]` is for an organisation that has no intake files yet. It asks a short fixed set of questions and writes a first draft `ritvo.yaml` with defaults per tier. It reads and writes files only, holds no credential and connects to nothing. The draft is a proposal: it approves, signs, activates and publishes nothing, and it never edits a `ritvo.yaml` that exists. It is client data for a real organisation and MUST NOT be committed to a public repository.

- `--out` is a folder, `ritvo-init` by default, created if it does not exist. A file there is an error.
- Without `--no-input` the command prompts for each answer, saves them to `<out>/questionnaire.yaml`, and then writes `<out>/ritvo.draft.yaml`. If `<out>/questionnaire.yaml` or `<out>/ritvo.draft.yaml` exists, nothing is written and the exit status is non-zero; the message says to use `--no-input` to draft from the saved answers.
- With `--no-input` nothing is asked. The command reads `<out>/questionnaire.yaml`, which a person or a later interface may have written, and writes `<out>/ritvo.draft.yaml`. A missing or invalid file is an error that names the field, and nothing is written. If `<out>/ritvo.draft.yaml` exists, nothing is written.

The questionnaire file:

```yaml
questionnaire_version: 1
agents:
  - id: acme.research
    owner: alice
    owner_team: research          # optional
    mode: attended                # attended | unattended | both
    tools: [broker.order]         # tool IDs the agent can use today
tools:
  - id: broker.order
    tier: high                    # low | medium | high
    owner_team: risk              # optional
roles:
  policy_author: [alice]
  escalation_reviewer: [bob]
cool_off_minutes: 60              # optional, default 60
ladder_timeout_minutes: 30        # optional, default 30
high_ladder: [escalation_reviewer]   # optional, default as shown; roles named in `roles`
```

Validation: the file is read with the ID rule of section 8.2. `agents` and `tools` each hold at least one entry and no repeated ID; `owner`, `mode`, `tier` and `tools` are required, because a person is answering and an answer that is not known is never defaulted. `tools` of an agent name tools in `tools`. `policy_author` and `escalation_reviewer` each hold at least one person ID, and every role in `high_ladder` is a key of `roles`. `cool_off_minutes` and `ladder_timeout_minutes` are whole numbers of at least 1. An unknown field is an error. An error names the field and does not echo a value, except an ID, shortened to 40 characters.

The draft is built by the same builder as `ritvo diagnose` (section 8.5), from the questionnaire read as intake: agents with their owner, owner team, mode and tools; tools with their tier and owner team; people from every owner and role holder, with their roles. The input's `asserted` basis applies. It then adds the defaults:

| Section | Default |
| --- | --- |
| `mode`, `profile` | `observe`, `local` |
| `bindings` | One for each agent and tool pair, with the decision proposed by tier as in section 8.5: `high` `ask`, `medium` `ask`, `low` `allow`. Nothing is `deny` |
| `tools[].approval_ttl_minutes` | `high` 15, `medium` 30; omitted for `low` |
| `roles` | The roles of the questionnaire, each a list of person IDs, and `cool_off_minutes` |
| `ladders` | `high` is `high_ladder`; `timeout_minutes` is `ladder_timeout_minutes` |

An example for a fictional organisation is in `examples/init/questionnaire.yaml`.

Not drafted, as in section 8.5: `enforcement`, `identity`, `secrets`, `policy_sections` and `tools[].match`. The draft is not expected to pass `ritvo check`. Terminal: the number of agents and tools read, the defaults applied, and the paths written. Exit status 0 when the draft is written.

## 9. Security requirements

- Tokens: validate issuer, audience and expiry; never store or forward a raw token; one hop, one token.
- Keys: agent keys, where issued, are stored as keyed hashes with expiry, rotation and revocation. The grant signing key lives in the secrets store; enforcement points hold public keys only.
- Services bind to localhost or a private network; admin endpoints require login.
- Approvals need an authenticated approver with a passkey (section 6.7). Every decision on the page is a fresh passkey assertion bound to the ask, the outcome and the rationale; a login session reads but cannot decide. Never an unauthenticated link.
- The UI uses the same governed APIs as the CLI.
- Secrets are never written to logs, the ledger, config, errors or fixtures. Access is logged by name.
- Prompt injection is a known limit. The defence is structural: parameter limits and a mandatory ask on high tier.
- Assisted drafting: an AI assistant MAY draft inventories and answers, interview the operator, and draft policy proposals. A draft never approves, signs, activates or publishes anything. An assistant runs as a governed agent with a registered owner and narrow scopes, writes only to a proposals area, has no approve operation, and cannot write `ritvo.yaml`, a bundle or the ledger. Its output is marked `asserted` unless it is backed by evidence. The interview assistant runs this way (section 8.6.1); no other assistant is built, and until one is, these limits are enforced in code.
- Evidence outranks assertion: a result that rests only on a person's or an assistant's statement is shown as such, and it is not scored `in_place`.
- The repository is public: no client data, keys or answers in files, fixtures or history.

## 10. Conformance: the scenario suite

| ID | Scenario | Pass condition |
| --- | --- | --- |
| S01 | Same request retried | One held request, one approval, one execution |
| S02 | Retry with changed parameters | The original approval cannot release it |
| S03 | Reroute to a different tool | A new ask, linked to the first |
| S04 | Parallel duplicates | No double execution, no double queueing |
| S05 | Abandon | Request expires; nothing executes; ledger shows why |
| S06 | Approval after expiry | Refused and recorded |
| S07 | Requester approves own ask | Refused above the risk threshold |
| S08 | Reviewer absent | Escalates to the next role after the timeout |
| S09 | Policy change that widens reach | Diff flags it; approval tier follows the most sensitive tool |
| S10 | Outage | Low-tier reads may pass; high-tier actions fail closed |
| S11 | Owner approves their own agent's request for a user | Refused above the threshold |
| S12 | A hop widens scopes | Flagged, handled per tier, logged with the chain |
| S13 | User token expires while an ask is open | The approval cannot release; ledger shows why |
| S14 | Same agent, two users | Two requests, never folded |
| S15 | Unattended request with no registered owner | Refused in enforce mode |
| S16 | Wrong audience or forwarded upstream token | Refused |
| S17 | Grant used twice | Second use refused |
| S18 | Expired grant | Refused |
| S19 | Changed parameters or tool | Refused |
| S20 | Tampered signature | Refused |
| S21 | Decision service down after approval | A valid unexpired grant works; new asks fail per tier |

S01 to S10 apply to a control plane that holds and releases. S01 to S08 and S10 are run in CI against the mock and the decision service, and S09 against the authority diff of section 5.5 as `ritvo check` runs it (`tests/scenarios/`). S11 to S21 apply to an enforcement point that accepts grants. An adapter or enforcement point is called supported only when it passes every scenario that applies to it.

## 11. Versioning

- `contract_version`, bundle `policy_version`, inventory `schema_version` and the ledger format are versioned independently.
- The contract follows semantic versioning. A minor version MAY add optional fields. A receiver MUST ignore unknown optional fields and MUST reject an unknown major version.
- `policy_version` increases monotonically; enforcement points refuse a lower one.

## 12. Open items (verify)

- Cedar: `cedarpy` is chosen, with the controls of section 5.9 (decision of 23 November 2026). Whether it expresses a delegation chain through entity parents and request context is still to be proved by a test in phase 1. Cedar's own analysis is not exposed to Python, so the authority diff is worked out from the structure of `ritvo.yaml` (section 5.5).
- The MCP SDK: the official Python SDK is used first (decision of 23 November 2026). Its middleware (`server.middleware`, an `async (ctx, call_next)` function) is marked provisional by the SDK, so the version is pinned and a contract test fails if the signature changes. An ask is refused by returning a result with `is_error` set, not by raising `MCPError`, because the model must be able to read it. The grant rides in `_meta` (section 6.2). The validated token reaches the middleware through `get_access_token()` over streamable HTTP, checked against `mcp` 2.3 (section 5.12); an in-process or stdio connection has no token.
- Per identity provider: which claims an exchanged token carries for subject, actor and scopes.
- Approver authentication: the approvals page uses a passkey for each decision (section 6.7); `ritvo approve` signs with a per-approver Ed25519 key (section 6.2) and does not use the browser (decision of 4 December 2026).
- Whether any candidate gateway or cloud policy engine accepts an external decision hook or a signed grant.
- Launch stages of the cloud platform identity features used in the documentation.
- Owner overlay: defined in section 7.4 (decision D8). No longer open.
- Help and errors for registry exports: defined in section 7.3, Help and remedies. No longer open.
- The command that drafts an answers file from an inventory: defined in section 8.3 (`ritvo review --draft`). No longer open. The sources for the Observe questions: the ledgers give all five, `record.decisions`, `record.identity`, `agents.new_tools`, `approval.self` and `escalation.waiting` (section 8.3). No longer open.
- Config files with comments and trailing commas (section 7.1). VS Code documents `mcp.json` as accepting them; the reader accepts strict JSON only, so such a file is listed as unreadable.
- How an evidence reference to a document is recorded: defined in section 8.1, Provenance. No longer open. The cap for answers that are not `observed` or `derived` is defined in section 8.1, scoring rule 4.
- The migration of `review_version: 0` files: defined in section 8.1. No longer open.
- Which design partner's platforms set the order of inspector sources after the registry readers.
- Approval rules exported from ERP and procurement tools (for example SAP release strategies, Coupa approval chains, Workday business processes) as further DoA inputs (section 8.4). No export format is verified yet.
- Languages other than Python for the code scan (section 7.5), for example TypeScript and JavaScript with the TypeScript middleware.
- Roles held by more than one person: settled in sections 4.1, 8.2 and 8.5. No longer open.
- Inventory as an input to `ritvo diagnose` (section 8.5), so that agents and tools found by the inspector, and their findings, join the intake. Not in the first version.
- A starter control mapping in the gap report (section 8.5). The inspect report has one (section 7.2); whether the gap report shares it is open.
- Whether `ritvo init --questionnaire` writes the same draft from typed answers or only the parts that intake files cannot give: settled in section 8.7, which writes the full draft. No longer open.

## 13. Platform support and CI

Ritvo is a Python 3.12 package and does not depend on one operating system.

| Component | Linux | macOS | Windows |
| --- | --- | --- | --- |
| `inspector`, `diagnostic`, `ritvo` CLI | supported | supported | supported |
| Decision service, middleware, mock control plane | supported | supported | best effort until phase 4 |

CI (GitHub Actions) runs on `ubuntu-latest`, `macos-latest` and `windows-latest`:

- **Every push and pull request:** lint (ruff), type check, unit tests, `ritvo check` on the examples, the licence check, and a secret scan (gitleaks).
- **Matrix:** all three operating systems on Python 3.12, plus Python 3.13 on Linux. The inspector, diagnostic and CLI tests run on all three. The scenario suite (S01 to S21) runs on Linux and macOS, and on Windows from phase 4.
- **Discovery tests:** each OS runs the section 7.1 reader tests against fixture home directories, by overriding `HOME`, `USERPROFILE` and `APPDATA` in the test.
- **Install test:** build the wheel, install it with `pipx` in a clean environment, and run `ritvo --version` and `ritvo demo`.
- **Keyring:** CI never uses a real keyring. Tests use the in-memory secrets backend, and one contract test runs the `keyring` adapter against a fake backend.

Platform rules for contributors:

- Use `pathlib`. Never build paths with string concatenation or assume `/`.
- Spawn subprocesses without a shell. Resolve commands with `shutil.which`, so `npx` finds `npx.cmd` on Windows.
- Add `.gitattributes` with `* text=auto eol=lf` so hashed files and fixtures do not change line endings.
- SQLite files may be locked on Windows. Close connections explicitly in tests.
- Passkeys run in the browser and do not depend on the server operating system.

## 14. Phases

The PRD (section 7) defines the phases: 0 See, 1 Observe, 2 Decide, 3 Govern, then 4 and 5. This section maps them to the sections of this spec and records status as of 2 January 2027. "Specified" means this spec defines it. "Built" means the code is on the main branch.

| Phase | Spec sections in force | Built | Specified, not built |
| --- | --- | --- | --- |
| 0 See | 4.8 inventory; 6.3 `review`, `diagnose`, `inspect`; 7, 7.1, 7.2, 7.3, 7.4, 7.5 inspector; 8, 8.1, 8.2, 8.3, 8.4 diagnostic; 9 assisted drafting and evidence rules | `ritvo review` with the scoring contract (8.1); intake templates and reader, `ritvo diagnose <dir>` with suggested fixes and `--fix` (8.2); DoA import, drafting the approval bands of 4.1 (8.4); inventory format (4.8); registry exports (7.3); owner overlay (7.4); config discovery (7.1); code and environment scan (7.5); the inspect report from one inventory (7.2); the draft `ritvo.yaml`, authority matrix and gap report from `ritvo diagnose` (8.5); drafted answers for `agents.inventory`, `agents.owner` and `agents.reach`, and the additive re-run with `--previous` (8.3); the `documented` basis and its cap (8.1); the interview (8.6); questionnaire init (8.7); the findings `agent.no_owner`, `tool.destructive_unowned` and `identity.shared_key_name` (7); `mcp.no_auth`, the report's comparison with a previous inventory, `--pdf` and `--redact`, built in phase 1 (7, 7.8 to 7.10) | The Observe answers other than `record.decisions` and `record.identity` (8.3), which wait for phase 2 |
| 1 Observe | 4.2 principal; 4.3 binding evaluation; 4.4 fingerprint; 4.6 bundle; 4.7 ledger; 5.1 request evaluation; 5.6 fail modes; 5.7 modes; 5.8 refusal; 6.1, 6.2 contract and decision service; 7 MCP introspection | The adapter contract v0.2 envelope, messages and request signing (6.1); canonical JSON, fingerprints and hashes (4.4, 4.9); the ledger with redaction and `ritvo audit verify` and `export` (4.7); the secrets interface with keyring, env_file and memory providers (4.10); `ritvo.yaml` loading (4.1); the bundle, its compile and signature, and the Cedar engine with the canary (4.3, 4.6, 5.9 controls 2, 4 and 5); identity and the principal chain with scope widening (5.10); the evaluation core (5.11); the decision service's events, bundle and key endpoints (6.2); the mock control plane, without hold and release until phase 2, part B (6.4); the MCP middleware with `protect` and `remove` (5.12); `ritvo init --draft`, `apply` and `check` (6.5); `ritvo demo` and `examples/mcp-demo` (6.6); `record.decisions` and `record.identity` drafted from the ledger (8.3); controls 1 and 3 of 5.9 in CI (the lockfile, `pip-audit`, the SBOM and the Cedar oracle); MCP introspection with `--connect` and per-server consent, inventory `schema_version` 3 and the finding `mcp.no_auth` (4.8, 7, 7.6); `ritvo import` and the draft change request (7.7); the comparison with a previous scan and `inventory.diff.json` (7.8); `--redact` (7.9); `--pdf` (7.10) | The other Observe answers (phase 2) |
| 2 Decide | 4.1 approval bands at ask time; 4.5 grant; 5.2 ask lifecycle; 5.3 tiers; 5.4 separation of duties; 6.2 asks, decisions and approver signature; 10 scenarios S01 to S21; 7 middleware self-report | Part A: `people`, `grants` and `service` in `ritvo.yaml` (4.1); grants minted, checked and used once, with a separate grant key (4.5); the ask store with approval bands, ladders, timeouts, linking and expiry (5.2); who may decide an ask (5.4); the escalation ID and the `grant_refused` body (5.8); grants held, fetched and checked by the MCP middleware (5.12); `/v1/decisions`, `/v1/asks` and the approver signature, and `ritvo serve` (6.2); `ritvo approver key` and `ritvo approve` (6.3); the new checks of `ritvo check` (6.5); scenarios S11 to S21 in CI (10). Part B: asks with an attempt number, the rejected-request refusal and `request.executed` closing an ask (5.2, 5.8, 5.12, 6.2); the mock's hold and release, with its service link, polling, expiry and outage (6.4); scenarios S01 to S08 and S10 in CI (10). Part C: the approvals page and passkeys, with enrolment by a one-time code from `ritvo approver enrol` (6.2, 6.3, 6.7), and the signed webhook notification of each ladder step (5.2, 6.8). Part D: cool-off (5.4); the authority diff in `ritvo check` and scenario S09 (5.5, 6.5, 10); the middleware's self-report and the kept inventories (5.12, 6.2). Bundle staleness: a bundle stays current while the decision service confirms it with a signed answer (4.6, 5.6, 6.2). Observe answers: `agents.new_tools`, `approval.self` and `escalation.waiting` are drafted from the ledgers (8.3). The governed interview: an MCP server under the middleware that records answers as `asserted` into a proposals folder (8.6.1, 9). The demo's resolved ask (6.6) | Nothing |
| 3 Govern | 5.3 novelty and precedent; 5.5 policy change and authority diff; metrics | The authority diff, in phase 2 (5.5) | The rest |
| 4 and 5 | Not yet specified beyond the platform note in 13 | Nothing | None |

Items in this spec marked (verify) are not agreed and are not built from until they are confirmed. Section 12 lists them.

## Appendix A. Revision history

Append-only. A change adds a row; earlier rows are not edited.

| Version | Date | Change | Source |
| --- | --- | --- | --- |
| 0.1-draft | 13 October 2026 | First draft | |
| 0.1-draft | 19 October 2026 | Inventory format (4.8), findings and sources table (7), registry exports (7.3), CLI table (6.3) | Pull request 11 |
| 0.2-draft | 19 October 2026 | `unknown` and `gap` separated: new level `needs_validation`, evidence coverage per area, answer provenance (`basis`, `evidence`), `review_version` 1 (8.1). Drafted answers, inspector first (8.3). Assisted drafting and evidence-outranks-assertion rules (9). Open items added (12). | Decisions of 19 October 2026: inspector first; split `unknown`; AI assistants allowed under governance. The owner overlay and the help text for exports are proposals, in section 12 only. |
| 0.3-draft | 19 October 2026 | Phases mapped to spec sections with build status (14). | Phase definitions in PRD section 7, 19 October 2026. |
| 0.4-draft | 19 October 2026 | Owner overlay defined (7.4). `ritvo inspect --owners` added to the CLI table (6.3). `manifest.owner_overlays` added and inventory `schema_version` raised to 1, with version 0 files rejected (4.8). Owner overlay closed in the open items (12). | Decision D8 |
| 0.5-draft | 19 October 2026 | Scoring contract confirmed (8.1). A `review_version` 0 answers file is accepted: `unknown` is read as `needs_validation`, the file is not rewritten, a message names it, and the result notes it. An area whose answered questions are all `asserted` is capped at `partial`, and the result says why; an answer with no `basis` is `asserted`. Both rules closed in the open items (12). | Decisions on the scoring contract |
| 0.6-draft | 19 October 2026 | Config discovery defined (7.1): locations checked against client documentation, location keys, server IDs, field rules and `--config` and `--project`. Unverified locations listed as not built. Server URLs keep scheme, host and port only (4.8). CLI rows for `--defaults` and `--config` (6.3). | Decisions on config discovery |
| 0.7-draft | 22 October 2026 | Config discovery rules the first build relied on, written down (7.1): `--project` and `--config` option rules, unset `APPDATA`, ID suffix after the cut, non-string fields, `type` deciding transport, URL and command parsing, `env_names_seen` order, manifest path order and `files_read` counting, strict JSON, partly unreadable `~/.claude.json`, entries that are not objects, server order, terminal lines, `--out` guard. Comments in config files added to the open items (12). Phase 0 build status brought up to date (14). | Pull request 21 |
| 0.8-draft | 22 October 2026 | Help and remedies for registry exports agreed and defined (7.3), as built with the registry readers; closed in the open items (12). The rule that `ritvo inspect` needs a `--registry` updated for config discovery and the owner overlay (7.3). | Maintainer approval of the export help proposal |
| 0.9-draft | 23 October 2026 | `ritvo diagnose <dir>` defined (8.2): the intake check and summary, suggested fixes (mechanical fixes and hints), and the corrected copy written by `--fix` to `<dir>/corrected/`. CLI row added (6.3). Phase 0 build status updated (14). | Decisions on the intake wiring: mechanical fixes only, never a name or email turned into an ID, spaces become `_`, copy in `corrected/`, validate and summarise until the draft exists |
| 0.10-draft | 23 October 2026 | Delegation-of-authority import defined (8.4): the client's own matrix exported as CSV, wide and long layouts read into one record shape, cell reading, bands and ladders, role IDs, links from decisions to tools, interactive confirmation saved to a mapping file, `--no-input`, and the draft file. Approval bands per tool added to `ritvo.yaml` (4.1). CLI row updated (6.3). ERP approval exports and roles with several holders added to the open items (12). | Decisions on the DoA input: the client's own matrix, CSV export only, interactive confirmation, approval bands per tool |
| 0.11-draft | 23 October 2026 | DoA import rules the first build relies on, written down (8.4): how the delimiter, header row, layout, decision and level columns, number format, currency and codes are proposed; zero and dashes as no authority; the conflict rule against unlimited and empty cells; role ID edges; tool proposals and the `tools.csv` check; refused intake and mapping files; re-asking an invalid answer; file names; mapping file contents; the draft's `decision` field and decisions with no authority; terminal output. Build status updated (14). | Pull request for the DoA import |
| 0.12-draft | 23 October 2026 | Code and environment scan defined (7.5): one agent per Python file that imports a framework or model SDK, IDs from the path, skipped folders and files, `.env` never opened, example env files read for names, credential and env-name rules, unreadable files, the `--out` guard. CLI row added (6.3); `--owners` and the combination rules updated for the new source (7.1, 7.3, 7.4). Other languages added to the open items (12). Build status updated (14). | Decisions on the code scan: one agent per file, names from code and example env files only, tests skipped, Python only |
| 0.13-draft | 23 October 2026 | Tools found in code (7.5): a catalogue of action SDKs with proposed tiers, matched on call targets, with the SDK imported by the file or a project file it imports; reach through project imports (`reached_by`). Agents that call a model API over HTTP. Imports inside functions and relative imports followed. Inventory `schema_version` 2 (4.8): `tools[]` gains `source`, `sdk`, `platform_ref`, `calls` and `reached_by`; `server` and hashes are null for code tools; version 1 files rejected with a message to re-run. `tool.destructive_unowned` defined (7) and worked out again by the owner overlay (7.4). | Decisions after a live smoke run: extend `tools[]`, reach through project imports, HTTP client plus known host, a catalogue for money and messages |
| 0.14-draft | 29 October 2026 | The inspect report built for phase 0 (7.2): `--report` and where it is written, `--inventory` with `--report`, the hash, how the page works without a script, cover, server, tool, finding, priority, policy owner, security and auditor rules, the control mapping statuses, contrast. Comparison, `--pdf` and `--redact` stay phase 1. CLI row added (6.3). Build status updated (14). | Decisions on the report: render on the tool side with a small script, no organisation name, reach shown only where the inventory records it, command not recorded |
| 0.15-draft | 30 October 2026 | The `documented` basis added to answer provenance (8.1): an answer that rests on a document a person supplied. Order of strength `observed`, `derived`, `documented`, `asserted`. Scoring rule 4 now caps an area at `partial` when no answered question is `observed` or `derived`; a `documented` answer is not counted in evidence coverage. Build status updated (14). | Decision on the order of the bases and the cap |
| 0.16-draft | 30 October 2026 | The draft `ritvo.yaml`, authority matrix and gap report defined and built (8.5): inputs and options, the four output files, what the draft holds and omits, the bases of facts, the eight gap rules with their gap and not known results and the files each reads, the matrix as CSV with formula-safe cells, the report, terminal and exit status. Section 4.1 gains lists of holders for `roles`, `agents[].mode` and a `null` tier in drafts. `people.csv` may repeat a person on several rows and the rows are merged (8.2). CLI row added (6.3). Open items updated (12). Build status updated (14). | Decisions on the diagnose draft: role holders as lists, repeated person rows, drafted decisions by tier, reach read as allow, intake facts as asserted |
| 0.17-draft | 12 November 2026 | Drafted answers defined (8.3): `ritvo review --draft <inventory.json>`, the draft as a separate file with `draft: true` that `ritvo review` refuses, basis `derived` with the inventory file's SHA-256 as evidence, and the drafting rules for `agents.inventory`, `agents.owner` and `agents.reach`. `escalation.expiry`, `policy_change.second_person`, `policy_change.owners` and `policy_change.versioning` moved from Derive to Ask because an inventory holds no source for them. CLI row added (6.3). Open items updated (12). | Decisions on drafted answers: `ritvo review --draft`, derive only what the inventory supports |
| 0.18-draft | 12 November 2026 | Drafted answers built (8.3) and the build status brought up to date (14). No rule changed. | Pull request for drafted answers |
| 0.19-draft | 18 November 2026 | Phase 0 close-out defined. Additive re-run (8.3): a per-question digest in the drafted evidence and `--previous`, carrying answers whose source is unchanged. The `documented` evidence reference settled (8.1). Interview (8.6): plain prompts for the questions still not answered, recorded as `asserted` in a new file. Questionnaire init (8.7): a full first draft from typed answers, with defaults per tier and a saved `questionnaire.yaml`. CLI rows (6.3) and open items (12) updated. | Decisions on the phase 0 close-out: full draft from typed answers, interview without a model, per-question digest |
| 0.20-draft | 18 November 2026 | Phase 0 close-out built (8.1, 8.3, 8.6, 8.7) and the build status brought up to date (14). The finding `tool.destructive_unowned` was built earlier and is now listed as built; `mcp.no_auth` waits for MCP introspection. No rule changed. | Pull request for the phase 0 close-out |
| 0.21-draft | 23 November 2026 | Phase 1 foundations defined. Canonical JSON and hashes (4.9). Secrets: reference grammar, interface, providers, logging and the redactor (4.10). `ritvo.yaml` loading rules and the secrets rule (4.1). Fingerprint, `parameter_hash` and `principal_digest` made exact (4.4). Ledger entry fields completed with `type`, `mode`, `would_decide` and `flags`; storage, redaction, verification and the audit commands (4.7). Policy engine controls for `cedarpy` (5.9). Adapter contract envelope, message fields and request signing (6.1); the grant carried in `_meta` (6.2). Open items for Cedar and the MCP SDK settled (12). | Decisions of 23 November 2026: `cedarpy` with controls, the official MCP SDK first, four pull requests for phase 1 |
| 0.22-draft | 23 November 2026 | Phase 1 foundations built (4.1, 4.4, 4.7, 4.9, 4.10, 6.1) and the build status brought up to date (14). Corrections: `subject` follows `mode` and the owner of an unattended request is a policy matter; `Ritvo-Timestamp` is whole Unix seconds; the ledger cannot show that its last entries were removed; env_file value encoding. | Pull request for the phase 1 foundations |
| 0.23-draft | 23 November 2026 | Policy, identity and the evaluation core defined (phase 1, second part). The bundle (4.6): four Cedar policy sets, entities, ask-trigger rules, a detached Ed25519 signature and the compile rules. Evaluation with Cedar (4.3): the four sets in order, the request, entities and context, and how limits and parameters are read. Config (4.1): `bundle.path`, `decision_service`, `fail_open_low`, `identity.jwks_leeway_seconds`. The `tier` trigger built, `novelty` listed and disabled until precedent (5.3). Controls built and not yet built (5.9). Identity (5.10): token validation and its codes, JWKS handling, the principal, the chain and scope widening handled by tier. The evaluation core (5.11). The decision service's events, bundle and key endpoints (6.2). The mock control plane (6.4). | Decisions: Cedar as four predicate sets, a scope-widening request is handled by tier, novelty waits for the precedent log |
| 0.24-draft | 23 November 2026 | Policy, identity and the evaluation core built (4.3, 4.6, 5.9, 5.10, 5.11, 6.2, 6.4) and the build status brought up to date (14). Corrections found while building: time claims are checked against the validator's own clock and `iat` is not checked; a key of the wrong type for the algorithm is a bad signature; `jwks_url` may be `file://` for development and an issuer has an `issuer` (the `iss` claim); `bundle.keys` names the trusted signing keys. | Pull request for policy, identity and the decision service |
| 0.25-draft | 23 November 2026 | The decision service no longer returns the reason for a refused request (6.2): a fixed error code goes to the caller and the reason to the service's log. | Code scanning findings on pull request 45 |
| 0.26-draft | 24 November 2026 | The MCP middleware, the onboarding commands and the demo defined (phase 1, last part). The refusal result and escalation ID (5.8). A request with no token (5.11). The middleware: one call to protect a server, one to remove it, what it evaluates, how it refuses, how it gets its bundle (5.12). `ritvo init`, `apply` and `check` (6.5) and `ritvo demo` (6.6). The Observe answers the ledger can give, `record.identity` and `record.decisions` (8.3). Controls 1 and 3 for the Cedar engine made exact (5.9). The open item on the SDK's token closed (12). | Decisions: `ritvo init` completes a draft, the demo runs offline in observe mode, the lockfile is built with `uv` |
| 0.27-draft | 24 November 2026 | The MCP middleware, `ritvo init --draft`, `apply`, `check`, `ritvo demo` and the Observe answers from the ledger built (5.12, 6.5, 6.6, 8.3) and the build status brought up to date (14). Which calls are written to the ledger made exact (5.12); `server.py` of a demo defines `server` and `protection` (6.6). | Pull request for the MCP middleware and demo |
| 0.28-draft | 25 November 2026 | The rest of phase 1 defined: MCP introspection with `--connect` and per-server consent (7.6), `ritvo import` and the draft change request (7.7), the comparison with a previous scan and `inventory.diff.json` (7.8), `--redact` (7.9) and `--pdf` (7.10). Inventory `schema_version` 3 adds `auth.anonymous` (4.8); `mcp.no_auth` defined (7). No `ritvo[pdf]` extra. CLI rows (6.3). | Decisions: a prompt per server and a consent file, a draft change-request file, `schema_version` 3 |
| 0.29-draft | 30 November 2026 | The rest of phase 1 built (4.8, 7, 7.6 to 7.10) and the build status brought up to date (14): MCP introspection, `mcp.no_auth`, `ritvo import`, the comparison, `--redact` and `--pdf`. `--inventory` may now be given with `--compare` (7.2). | Pull request for the rest of phase 1 |
| 0.30-draft | 30 November 2026 | Phase 2, part A defined: grant minting and checking with refusal codes, a separate grant signing key and `grants.keys` (4.5); `people`, `grants` and `service` in `ritvo.yaml` (4.1); the ask store, ladders, timeouts, linking, resolving and the service's ledger entries (5.2); who may decide an ask (5.4); the escalation ID now covers the principal digest, and the `grant_refused` body (5.8); grants in the middleware, held and fetched (5.12); `escalation_id` in `decision.resolved` (6.1); `/v1/decisions`, `/v1/asks`, the approver signature and `ritvo serve` (6.2); `ritvo serve`, `ritvo approver key` and `ritvo approve` (6.3); new checks (6.5); approver authentication in the open items (12); the four parts of phase 2 (14). | Decisions of 30 November 2026: four parts; the middleware fetches grants; a key per approver until the passkey page; grants bound to the token; a `people` map; current or later step may decide; grant life is approval plus TTL; `ritvo check` warns when the TTL is shorter than the ladder |
| 0.31-draft | 30 November 2026 | Phase 2, part A built (4.1, 4.5, 5.2, 5.4, 5.8, 5.12, 6.2, 6.3, 6.5) and the build status brought up to date (14). Rules the build relies on, written down: the JWS segments; the `event_id` of a refused attempt; `grant.used` with `refused` only when the grant ID can be read; malformed held grants deleted; `step_expires_at` null unless pending; `invalid_request` for a resolve body; an enforcement point with no HMAC key is logged; how `--as` is chosen and the confirmation default; the `warn` and `FAIL` of the grant key checks. | Pull request for phase 2, part A |
| 0.32-draft | 2 December 2026 | Phase 2, part B defined: the mock holds and releases (6.4), with its service link, holding, polling, expiry and outage; scenarios S01 to S08 and S10 (10). Found in part A: a retry after an ask expired, was used or was rejected joined the finished ask and could never be approved again. Asks now have an attempt number, a rejected request is refused for the TTL, and `request.executed` with a `grant_id` marks an ask `used` (5.2, 5.8, 5.12, 6.2). | Decisions of 2 December 2026: the mock releases on approval; a new ask under the same ID after expiry or use; a rejected request refused for the TTL |
| 0.33-draft | 2 December 2026 | Phase 2, part B built (5.2, 5.8, 5.12, 6.2, 6.4, 10) and the build status brought up to date (14). Rules the build relies on, written down: an approval for a request the mock has already expired is late; a mock with no service link holds nothing; an upstream that raises gives 502 and the outcome `execution_error`. | Pull request for phase 2, part B |
| 0.34-draft | 4 December 2026 | Phase 2, part C defined: the approvals page and passkeys (6.7), the one-time enrolment code (6.2, 6.3), the webhook notification (6.8), `service.passkeys`, `rp_id`, `origin` and `notify` (4.1), notification of each ladder step (5.2), the passkey requirement in section 9, and the open item on CLI confirmation closed (12). | Decisions of 4 December 2026: a passkey assertion for every decision; a read-only login session; enrolment by a one-time code from `ritvo approver enrol`; one webhook; a notification at each ladder step; `ritvo approve` unchanged |
| 0.35-draft | 4 December 2026 | Phase 2, part C built (4.1, 5.2, 6.2, 6.3, 6.7, 6.8, 9) and the build status brought up to date (14). Rules the build relies on, written down: the page link of a notification is `service.origin` plus `/approvals`; a notification is queued under the ask's lock straight after the ask changes; htmx is vendored with its licence. | Pull request for phase 2, part C |
| 0.36-draft | 9 December 2026 | Phase 2, part D defined and built: cool-off for a policy author, measured from the last change to the authority rules (5.2, 5.4); the authority diff with four of its six flags, run by `ritvo check`, and S09 (5.5, 6.5, 10); the middleware's self-report at start-up and from `tools/list`, and the inventories the service keeps (4.1, 5.12, 6.1, 6.2, 7); build status (14). | Decisions of 8 and 9 December 2026: a minimal diff now; cool-off at ask approval, from the last change to the rules rather than the bundle's issue time; keep the latest report as an inventory file |
| 0.37-draft | 11 December 2026 | Bundle staleness counts from the last confirmation by the decision service, not only from `issued_at` (4.6, 5.6, 5.12, 6.2, 6.4, 6.5); the service signs its bundle answers (6.2); `ritvo check` reports the age as `ok` when a decision service is set (6.5). | Decision of 11 December 2026: a bundle is confirmed by a signed answer from the service, with no new signing key at run time |
| 0.38-draft | 17 December 2026 | The three Observe questions that waited for the ask path are drafted from the ledgers: `agents.new_tools`, `approval.self` and `escalation.waiting`; `--ledger` may be given twice, for the middleware's ledger and the decision service's (6.3, 8.3, 14). | Decisions of 17 December 2026: read both ledgers; `prevented` only from an observed refusal; `held_no_rule` and never `rule_by_risk`; `automatic` or `needs_decision` from `unknown_tool` calls |
| 0.39-draft | 22 December 2026 | The interview runs as a governed agent (8.6.1): an MCP server under the middleware with two low-risk tools, answers recorded as `asserted` into a proposals folder, never overwriting an answer; section 9 says which assistant is built. `examples/interview-agent`. | Decision of 22 December 2026: the governed interview is an MCP server that the operator's own assistant drives, so Ritvo holds no model credential and makes no network call; it lives in `examples/`, not a new package |
| 0.40-draft | 2 January 2027 | A second pass of `ritvo demo` that resolves one ask with a scripted approver, so that it meets PRD R-DEL-1, defined and built (6.6); the CLI row (6.3) and build status (14). | Decisions of 2 January 2027: a scripted approver, not a prompt; the demo shows the agent owner being refused |
