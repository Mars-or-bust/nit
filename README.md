# nit

A harness-owned provenance layer for codebases worked on with coding agents.

Nit records **why** code exists by attaching structured entries (requirements, decisions, reverts) to specific code ranges — anchored via AST node paths and content hashes so they survive edits. Your coding agent gets automatic warnings when it's about to re-introduce previously reverted code, and read-side context on why any given file looks the way it does.

Nit is a **sidecar** on top of git. Entries live in `.nit/` in your repo, travel with branches, and show up in PR diffs alongside the code they justify.

> **This is v2.** The design in `requirements.md` and older docs describes v1 (sessions, `nit.record`, `nit.explain`, `nit.confirm`). v2 is much smaller — the harness (Claude Code hooks) owns all write paths, the MCP surface is one tool (`nit.override`), and humans debug via the CLI. See `requirements-v2.md` for the current spec.

---

## What v2 gives your agent

Two failure modes agents hit constantly:

- **Code without justification.** The agent can't tell whether a piece of code is load-bearing intent or leftover experiment.
- **Loop-prone edits.** The agent re-adds code that was intentionally removed, or "cleans up" code that exists for a specific reason not visible in the file.

v2 addresses these with harness hooks (pre/post tool use) rather than tools the agent has to remember to call:

- **Pre-edit** blocks any Edit/Write that lacks a `<nit-rationale>...</nit-rationale>` tag in the assistant message, and blocks writes to ranges that were previously reverted unless the assistant adds a `<nit-override>...</nit-override>` justification.
- **Post-edit** records a `decision` entry with the rationale, anchored via tree-sitter to the enclosing Python def/class (falling back to content hash for other languages).
- **Pre-read** injects a compact provenance block into any file the agent reads, so it sees prior decisions and reverts before touching the code.

---

## Install

Requires Python 3.10+.

```bash
git clone <this-repo>
cd query_git
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Verify:

```bash
.venv/bin/nit --help
```

---

## Bootstrap a repo

```bash
nit init
```

Creates `.nit/{entries,prompts}/`, writes `.nit/config.json` with the current `schema_version`, and warns if tree-sitter Python bindings aren't loadable (AST anchors will fall back to content hashes).

Nit is **forward-only**: it does not backfill entries from git history.

---

## Wire it into Claude Code

Two pieces:

### 1. Hooks (the enforcement path)

Add to your Claude Code settings:

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Read|Edit|Write", "hooks": [{ "type": "command", "command": "/absolute/path/to/.venv/bin/nit hook pre" }] }
    ],
    "PostToolUse": [
      { "matcher": "Edit|Write", "hooks": [{ "type": "command", "command": "/absolute/path/to/.venv/bin/nit hook post" }] }
    ]
  }
}
```

### 2. MCP server (the override path)

```bash
nit mcp
```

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

The v2 MCP surface exposes exactly one tool:

| Tool | Purpose |
|---|---|
| `nit.override` | Acknowledge a blocked edit against a previously reverted range and record justification. |

Everything else (record/explain/find/list/confirm) is intentionally removed from the agent surface. Recording happens automatically via hooks; humans debug via `nit show` / `nit find`.

---

## CLI reference

| Command | Purpose |
|---|---|
| `nit init` | Bootstrap a repo. Validates tree-sitter bindings. |
| `nit show <file>` | JSON dump of all entries for a file with their resolve status. |
| `nit find <query>` | Substring search over all entry text. `--limit N`. |
| `nit metrics [--since ISO]` | Summarize `.nit/metrics.jsonl` events (blocks, overrides, revert detections). |
| `nit migrate` | Upgrade `.nit/` layout to the current `schema_version`. Idempotent. |
| `nit mcp` | Start the MCP server (stdio). |
| `nit hook pre` / `nit hook post` | Hook entry points; called by Claude Code, not by hand. |

---

## Storage layout

```
.nit/
├── config.json               # committed; { "schema_version": 1 }
├── .gitignore                # local-only files below
├── entries/
│   └── src/auth/login.py.jsonl   # one entry per line, mirrors source path
├── prompts/
│   └── 2026/08/prm_<ulid>.json   # user turn text, keyed by prompt_id
├── .current_prompt           # gitignored: active turn cookie
├── .lock                     # gitignored: advisory single-writer lock
└── metrics.jsonl             # gitignored: append-only telemetry
```

---

## The write path (automatic)

1. Agent is about to Edit/Write a file.
2. **Pre-hook** reads the last assistant message. If it lacks `<nit-rationale>...</nit-rationale>`, the edit is blocked with an actionable error. If the target range was previously reverted, the edit is blocked unless the message also has `<nit-override>...</nit-override>`.
3. Edit proceeds.
4. **Post-hook** creates a `decision` entry anchored to the enclosing Python def/class (via tree-sitter) or content hash, with the rationale as text. If the edit reintroduces content that was previously superseded, a `reverted` entry is also written.

The agent never calls a nit tool during the write path — the harness owns it.

## The read path (also automatic)

When the agent reads a file with entries, a compact `[nit] provenance for <file>:` block is injected as `additional_context` into the tool result. Reverts rank first, then most recent decisions. Capped at ~500 tokens.

---

## Testing

```bash
pytest              # runs with coverage; fails if under 80%
mypy                # strict type check on src/nit
```

CI runs the same on 3.10 / 3.11 / 3.12 (see `.github/workflows/test.yml`).

---

## Design principles

- **Harness-owned, not agent-owned.** Rationale/override enforcement lives in the hooks. The agent can't forget to call a tool because there's no tool to call.
- **Sparse.** One entry per non-obvious decision. Not one per line.
- **Append-only.** Never edit or delete entries. A change of mind is a new entry that supersedes the old one.
- **Fail loudly on write, lenient on read.** Hooks block bad writes; injection and resolve degrade gracefully (drifted / orphaned).
- **Bias to false negatives on revert detection.** Better to miss a revert than to false-positive and annoy the user.

---

## Trust model

Nit does not authenticate or sign entries. Any process that can invoke the hooks or MCP server can write entries. Trust is delegated to:

- The harness (Claude Code) — supplies the assistant message text that gets parsed for rationale/override tags.
- The repo's normal access controls (who can commit, who can push).
