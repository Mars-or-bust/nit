# nit

A git-adjacent provenance layer for codebases worked on with coding agents.

Nit records **why** code exists by attaching structured provenance entries — rooted in the verbatim human queries that triggered work — to specific code ranges. Your coding agent can look up "what code implements this requirement?" and "why does this line exist, what decisions led here, and what have we already tried and reverted?" without polluting the source with inline comments.

Nit is a **sidecar** on top of git. It doesn't wrap or replace git — nits live in `.nit/` in your repo, travel with branches, and show up in PR diffs alongside the code they justify.

---

## Why hook it into your coding assistant?

Two failure modes agents hit constantly:

- **Code without justification.** The agent can't tell whether a piece of code is load-bearing intent or leftover experiment. Inline comments at the density this demands blow the context budget when you load the whole file.
- **Loop-prone edits.** The agent re-adds code that was intentionally removed, or "cleans up" code that exists for a specific reason not visible in the file. There's no record of prior decisions to consult.

Nit gives your agent a structured, queryable, sparse-by-design record it can query natively over MCP.

---

## Install

Requires Python 3.10+.

```bash
git clone <this-repo>
cd query_git
python3 -m venv .venv
.venv/bin/pip install -e .
```

That installs the `nit` CLI. Verify:

```bash
.venv/bin/nit --help
```

---

## Bootstrap a repo

Inside any git repo:

```bash
nit init
```

This creates `.nit/`, writes a default `config.json`, initializes the SQLite index, and installs a `post-commit` hook that keeps anchors and stamps up to date after each commit.

Nit is **forward-only**: it does not backfill entries from git history. Its value compounds from the point of adoption.

---

## Wire it into your coding assistant (MCP)

Start the MCP server:

```bash
nit mcp
```

That's a stdio MCP server. Add it to your assistant's MCP config. Example for Claude Code / any MCP-capable client:

```json
{
  "mcpServers": {
    "nit": {
      "command": "/absolute/path/to/.venv/bin/nit",
      "args": ["mcp"]
    }
  }
}
```

The server auto-discovers the `.nit/` directory by walking up from `cwd` (same rule as git), so the client's working directory should be inside the repo.

### The tool surface your agent gets

| Tool | Purpose |
|---|---|
| `nit.session.start` | Open a session for a new human ask. Returns `session_id`. |
| `nit.session.append` | Add another human utterance to an ongoing session. |
| `nit.record` | Append a provenance entry (human requirement or agent decision). |
| `nit.confirm` | Elevate an agent decision with a verbatim human confirmation. |
| `nit.explain` | Bottom-up: given a file line/range, return the provenance chain. |
| `nit.find` | Top-down: substring search over entry text with filters. |
| `nit.list` | Enumerate all entries anchored in a file. |

---

## The mental model

**Session** — bundles all provenance from one human query. Store the raw utterance verbatim; every human entry in the session must quote a substring of it.

**Entry** — one provenance record. Entries form a tree per session:

- **Top-level** entries are the human requirements extracted from the utterance. They're often unanchored (they describe the whole ask).
- **Child** entries are agent decisions made while implementing the parent requirement. They're typically anchored to a code range.

**Anchor** — a hybrid identifier for the code an entry refers to: file + line range + content hash + commit snapshot. Anchors survive edits via drift recovery; if the code disappears, the entry becomes `orphaned` rather than deleted.

**Confirmation** — an agent proposal that a human explicitly approved (verbatim). Confirmed decisions outrank unconfirmed ones in status derivation and can't be silently overridden.

**Decision log** — because entries are append-only, the sequence of entries touching a range forms a history: built → edited → reverted → re-edited. Status (`canonical` / `superseded` / `reverted`) is **derived at read time**, not written.

---

## The write path your agent should follow

Give your agent an instruction like this in its system prompt:

> When a user gives you a coding ask, at the start of the turn call `nit.session.start` with the user's exact message as `raw_utterance`. Then call `nit.record` with `text_source: "verbatim"` for each distinct requirement, quoting the exact substring of the user's message.
>
> As you make decisions while implementing (choosing an algorithm, adding a defensive check, deviating from an obvious approach), call `nit.record` with `text_source: "authored"`, `created_by.kind: "agent"`, and an anchor pointing at the specific lines you wrote. Parent the entry under the human requirement it serves.
>
> Before writing code, call `nit.explain` on any range you're about to edit and `nit.find` for any concept you're about to introduce. If a prior decision has been reverted or superseded, don't re-do the reverted work — it exists in the log for a reason.
>
> If the user explicitly approves one of your proposals (e.g. "yes, use sliding window"), call `nit.confirm` with the exact quote as `utterance_span`.

### Session decisions

Deciding whether a new user message starts a new session or appends to the current one is the agent's call. Reasonable heuristic:

- **Append** (`session.append`) when the new message clearly continues the prior ask.
- **New session** (`session.start`) when the topic shifts.

Sessions are eternal — there is no `session.end`. A session id remains valid for `record`, `confirm`, and `append` indefinitely.

### The verbatim invariant

Human-authored entries (`created_by.kind: "human"`) MUST have `text_source: "verbatim"`, and `text` MUST be an exact substring of the session's utterance corpus (initial `raw_utterance` + everything appended via `session.append`). The server hard-rejects violations. This is what stops the agent from paraphrasing user intent and drifting away from what was actually asked.

Agents (`created_by.kind: "agent"`) can write whatever justification they want with `text_source: "authored"`.

### `created_by` is your responsibility

The server doesn't infer identity. Every write must include `created_by: { kind, id }`. Populate:

- `human.id` — from git config, your auth layer, or the user session.
- `agent.id` — your model identifier (e.g. `claude-opus-4-7`).

Missing or malformed `created_by` is hard-rejected.

---

## The read path

### Bottom-up: "why does this line exist?"

```
nit.explain({ file: "src/auth/login.ts", line_start: 42, line_end: 58 })
```

Returns the chain of entries whose anchors cover the range, with:

- **status** (`canonical`, `superseded`, `reverted`) derived from the last N entries touching that region.
- **confirmations** surfaced inline so the reader immediately sees which decisions carry human weight.
- **parent walk** up to the top-level human requirement.

Add `mode: "full"` to get the unfiltered decision log (useful for "what have we already tried here?").

### Top-down: "what code implements this requirement?"

```
nit.find({ query: "rate limit" })
```

Substring match over entry text, plus optional filters: `author_kind`, `file`, `orphaned`. Returns matching entries with their anchors.

---

## Storage layout

```
.nit/
├── config.json              # committed team config
├── config.local.json        # gitignored per-dev overrides
├── sessions/
│   └── sess_<ulid>.json     # one session record per file
├── src/
│   └── auth/
│       └── login.ts.jsonl   # sidecar: one entry per line, mirrors source path
├── unanchored/
│   └── <session_id>.jsonl   # top-level entries without a file anchor
├── index.db                 # gitignored, rebuildable SQLite index
└── .lock                    # advisory single-writer lock
```

Everything in `.nit/` except `index.db`, `.lock`, and `config.local.json` is committed. Nits travel with branches and merge with normal git tooling (JSONL merges additively — both branches' new entries just land).

---

## CLI reference

| Command | Purpose |
|---|---|
| `nit init` | Bootstrap a repo. |
| `nit explain <file>:<line>` | Human-facing wrapper over `nit.explain`. Add `--full` for the unfiltered log. |
| `nit find <query>` | Substring search. `--author human|agent`, `--file <path>`, `--orphaned`, `--limit N`. |
| `nit list <file>` | All entries anchored in a file. |
| `nit recover <entry_id>` | For orphaned/drifted entries, show the original snippet alongside the current file state. Concrete tool for the "don't re-add this reverted code" workflow. |
| `nit doctor [--strict]` | Health check: verbatim violations, dangling parents, cross-session parents, drift, orphans. `--strict` exits non-zero on any finding (for CI). |
| `nit reindex` | Rebuild the SQLite index from sidecars. |
| `nit mcp` | Start the MCP server (stdio). |

**Direct writes from the CLI are intentionally not exposed.** All writes go through the MCP server so verbatim enforcement, session validation, and anchor stamping stay consistent.

---

## Recommended CI integration

Add a check that runs after your normal test suite:

```yaml
- run: nit doctor --strict
```

That catches:

- Human entries whose text is no longer verbatim (someone hand-edited a sidecar).
- Dangling `parent_id` / `supersedes` / `reverts` references (history rewrite left orphans).
- Anchors that have drifted since the last commit (the post-commit hook was bypassed).
- Cross-session parents (v1 forbids these).

Read-time behavior is lenient by design — nit surfaces problems but doesn't refuse to return data. `nit doctor --strict` is the enforcement point.

---

## What's in v1 vs deferred

**In v1:** verbatim invariant enforcement, session lifecycle, anchors with content-hash drift recovery, status derivation with confirmation precedence, post-commit hook (stamp / rename / delete / drift), MCP server, CLI, SQLite index, `nit doctor`.

**Deferred to v2+ (see `requirements.md §12`):** symbol-aware anchors via tree-sitter, semantic/embedding search in `find`, `nit backfill` from git history, cross-session parenting and confirmations, signed entries and stronger trust model, multi-process MCP concurrency, sharding for repos beyond ~100k files / 1M entries.

Anchoring in v1 uses **range + content hash** for every language; symbol-aware anchoring is not shipped, but the schema reserves `anchor.symbol` for when it lands.

---

## Design principles worth internalizing

- **Sparse.** Don't record a nit on every line. Record when a decision matters — when someone reading the code later would ask "why?" and not have an obvious answer.
- **Verbatim, not paraphrased.** Human intent is captured as the user's actual words. Never paraphrase into a `human` entry.
- **Append-only.** Nits are never edited or deleted. A change of mind is a new entry that supersedes or reverts the old one.
- **Status is derived, not written.** No one sets `canonical`/`superseded`/`reverted`. The read path derives it from the log.
- **Fail loudly on write, be lenient on read.** The MCP tools hard-reject invalid writes. The read tools surface degraded state (dangling, orphaned) rather than hiding it.

---

## Tests + demo

```bash
.venv/bin/pytest                  # 11 tests covering the write/read/hook paths
```

An end-to-end demo script lives at `/tmp/nit-demo/demo.py` (created by the earlier demo run) and walks through the full lifecycle: session → verbatim reject → agent record → confirm → commit + stamp → explain → find → supersede → drift → orphan → doctor.

---

## Trust model (read this before shipping)

Nit does not authenticate or cryptographically sign entries. Any process that can invoke the MCP server can write entries claiming any `created_by`. Trust is delegated to:

- The MCP client (responsible for supplying honest `created_by` — typically from git config for humans, model id for agents).
- The repo's normal access controls (who can commit, who can push).

This matches nit's role as a productivity tool inside a trusted developer workflow. Signed entries are a v2 concern.
