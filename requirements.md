# Nit — Requirements Document

**Status:** Draft v1
**Owner:** Ben Wortman
**Date:** 2026-07-31

---

## 1. Summary

Nit is a lightweight, git-adjacent provenance layer for codebases worked on with the help of coding agents. It records **why** a piece of code exists by attaching structured provenance entries — rooted in the human queries that triggered work — to specific code ranges. Agents (and humans) can look up "what code implements this requirement?" and "why does this line exist, and what decisions led here?" without polluting source with inline comments.

Nit is a sidecar system: it uses git for storage, versioning, merging, and distribution. It does not replace or wrap git.

---

## 2. Motivation

Agentic engineering shifts the value of a repository from *the code itself* to *the code + the reasoning behind it*. Two recurring failure modes today:

- **Code without justification.** Agents (and humans) can't tell whether a piece of code is load-bearing intent or leftover experiment. Inline comments at the scale required (a note per meaningful block) blow the token budget when the whole file is loaded into context.
- **Loop-prone edits.** Agents re-add code that was intentionally removed, or "clean up" code that exists for a specific reason not visible in the current file. There's no record of prior decisions to consult.

Nit gives agents a first-class, structured, queryable record of provenance keyed to code ranges, sparse enough to stay cheap and durable enough to survive edits.

---

## 3. Goals and non-goals

### 3.1 Goals

- Attach lightweight, structured provenance to specific code ranges.
- Record the two-level chain from human ask → agent decision → code.
- Play nicely with git: nits live in-tree, travel with branches, merge with normal git tooling, and appear in PR diffs alongside code changes.
- Support fast bidirectional lookup: given a line, find its provenance chain; given a requirement, find its code.
- Be sparse by design — nits exist only where there's real intent worth recording, not on every line.
- Expose the primary write and read surface as an MCP server so coding agents can use nit natively.
- Preserve a decision log for a line (built → edited → reverted → …) sufficient for agents to avoid re-doing reverted work.

### 3.2 Scale envelope (v1)

Nit v1 is designed for repositories up to roughly **100k source files** and **1M total entries**, with a working target of **<10k entries per sidecar file** and **<50ms** for a typical `explain` call against a warm index. Beyond these thresholds, sharding the sidecar layout (e.g. splitting a single source file's entries across multiple JSONL files) and index partitioning are v2 concerns. Nothing in the schema forecloses larger repos; the sidecar-per-file layout and single SQLite index are simply not tuned for them.

### 3.3 Security and trust model

Nit does **not** authenticate or cryptographically sign entries. Any process that can invoke the MCP server can write entries claiming any `created_by`. Trust is delegated to:

- The MCP client (which is responsible for supplying honest `created_by` values from its own auth or from git config), and
- The repository's normal access controls (who can commit, who can push).

This posture matches nit's role as a productivity tool sitting inside a trusted developer workflow, not a compliance or audit system. Signed entries and a stronger trust model are a v2 concern.

### 3.4 Non-goals

- Nit is **not** a version control system. It does not replace, wrap, or reimplement git.
- Nit does **not** attempt to preserve provenance across rewritten git history (force-push over shared history, aggressive rebase across branches). It degrades gracefully and surfaces dangling references via `nit doctor`.
- Nit does **not** annotate every line of code. Nits are sparse.
- Nit does **not** paraphrase user utterances. Human-authored entries must quote verbatim text from an actual user query.
- Nit does **not** ship semantic/embedding search in v1. Retrieval is substring + structured filters.

---

## 4. Core concepts

### 4.1 Session

A session bundles all provenance entries that originate from a single human query. When the agent begins work on a user ask, it calls `nit.session.start(raw_utterance)`. The full raw utterance is stored durably on the session record.

### 4.2 Entry

An entry is a single provenance record. Entries form a tree rooted in the session.

- **Authorship** and **position in tree** are independent.
- Top-level entries (`parent_id: null`) are the human requirements extracted from the session utterance. A session may have one or more top-level entries — a long multi-ask query is decomposed into multiple top-level human entries, each quoting a verbatim span.
- Child entries typically represent agent decisions made while implementing a parent requirement, but humans may also appear at depth > 0 for mid-session interjections ("actually, use sliding window").
- Entries are anchored to code ranges. Anchors are optional — a top-level requirement often describes the whole ask and does not itself anchor to a specific range; its child sub-requirements do.

### 4.3 Decision log

Because entries are append-only, the sequence of entries touching a given code range forms a decision log: built → edited → reverted → re-edited. Status (canonical / superseded / reverted) is not written by the author; it is **derived at read time** by evaluating the last N entries for a range.

### 4.4 Anchor

An anchor identifies the code an entry refers to. Anchors are hybrid, in order of preference:

1. **Symbol** (e.g. `validateToken` in `auth.ts`) — primary, when available for the file's language.
2. **Line range** — secondary, within the symbol or standalone.
3. **Content hash** — tiebreaker for disambiguation and drift detection.
4. **Commit snapshot** — the git SHA at which the above coordinates are known-valid.

`anchor.symbol` is **optional**. Nit works on any language on day one via range + content hash; symbol-aware anchoring is added per-language.

Anchors are file-agnostic: any text file in the repo can be anchored — source code, config, SQL, Markdown, IaC, prompts. Multi-language files (e.g. Vue single-file components, HTML with inline scripts) degrade gracefully to range + content hash for regions the primary parser doesn't understand. Binary files are not supported as anchor targets in v1.

### 4.5 Confirmation

An agent-authored entry may be **elevated** by an explicit human confirmation. This covers the common flow where the agent proposes an approach ("use sliding window instead of token bucket") and the user explicitly approves it ("yes, do that").

- Confirmation is an *elevation* on an existing agent entry, not a new authorship kind. The entry's `text` and `created_by` are never rewritten — the proposal stays as it was proposed.
- Confirmation requires a **verbatim** span from a user utterance (same rule as human-authored entries). Silence, moving on, or implicit approval do **not** count.
- Confirmation is **same-session only in v1**: the confirming utterance must come from the same session as the entry being confirmed. Cross-session confirmation is deferred to v2.
- Confirmation is **set-once**. A later disagreement is a *new* entry (supersession), not a mutation.
- Confirmed entries have elevated precedence in status derivation (see §8.2).

### 4.6 Orphan

If code an anchor pointed to is fully removed, the entry is marked `orphaned` and its `last_known_snippet` is populated. Orphaned entries are preserved (not deleted) so the decision log around a region remains queryable — this is what prevents agents from re-adding reverted code.

---

## 5. Data model

### 5.1 Session record

```json
{
  "id": "sess_01HW1...",
  "created_at": "2026-07-31T14:22:10Z",
  "created_by": { "kind": "human", "id": "user@example.com" },
  "raw_utterance": "Add rate limiting to login and a password strength check"
}
```

### 5.2 Entry record

```json
{
  "id": "nit_01HW3...",
  "session_id": "sess_01HW1...",
  "parent_id": "nit_01HW2..." | null,
  "created_at": "2026-07-31T14:22:15Z",
  "created_by": { "kind": "human" | "agent", "id": "user@example.com" | "claude-opus-4-7" },
  "text": "Add rate limiting to login",
  "text_source": "verbatim" | "authored",
  "anchor": {
    "file": "src/auth/login.ts",
    "symbol": "validateToken",
    "range": { "start": 42, "end": 58 },
    "content_hash": "sha256:...",
    "commit_snapshot": "abc123..."
  } | null,
  "introduced_at_commit": "abc123...",
  "supersedes": ["nit_01HW0..."] | [],
  "reverts": [] | ["nit_01HW0..."],
  "confirmed_by": {
    "user_id": "user@example.com",
    "session_id": "sess_01HW1...",
    "utterance_span": "yes, use sliding window",
    "at": "2026-08-03T10:14:22Z"
  } | null,
  "status_hint": null,
  "orphaned": false,
  "last_known_snippet": null
}
```

### 5.3 Field rules

- `id` — ULID; stable across renames.
- `parent_id` — null for top-level entries in a session; otherwise points to another entry in the same session (or, rarely, across sessions for explicit continuations).
- `created_by.kind = "human"` **requires** `text_source = "verbatim"` and `text` must be an exact substring of the session's `raw_utterance` (or, for cross-session references, of any recorded utterance). The MCP write tool **hard-rejects** entries that violate this.
- `created_by.kind = "agent"` uses `text_source = "authored"`; the agent may write whatever justification it wants.
- `anchor` is nullable. Top-level human entries often have no anchor (they describe the whole ask); sub-entries typically do.
- `introduced_at_commit` and `anchor.commit_snapshot` are populated by the post-commit hook, not by the writer. They may be updated on `git commit --amend` and rebase.
- `status_hint` is almost always null. It exists as an explicit override for the rare case where a human wants to freeze an entry's status regardless of the derived-at-read-time result.
- `confirmed_by` is nullable and set-once. Only valid on `created_by.kind = "agent"` entries. `utterance_span` must be a verbatim substring of the referenced session's `raw_utterance`, and (v1) `confirmed_by.session_id` must equal the entry's `session_id`. The MCP `confirm` tool **hard-rejects** violations.
- `parent_id`, when non-null, must reference an entry in the **same session** in v1. The MCP `record` tool **hard-rejects** cross-session parenting. Continuation of prior work is expressed by starting a new session whose top-level human entry quotes the continuation request verbatim.
- `supersedes` — optional list of entry ids that this entry explicitly replaces. Referenced entries must exist. Used by status derivation (§8.2) as an explicit override; if omitted, supersession may still be inferred implicitly from anchor overlap.
- `reverts` — optional list of entry ids that this entry explicitly undoes. Semantically distinct from `supersedes`: a reverted entry represents a decision that should *not* be re-made, while a superseded entry represents a decision that has been updated. Both are honored by status derivation.
- `created_by` is **required** on every write. The MCP server does not infer it. Callers (MCP clients) are responsible for supplying the human's identity (typically from git config) and their own model identifier. Missing or malformed `created_by` is hard-rejected.

---

## 6. Storage

### 6.1 Source of truth: in-tree `.nit/` directory

- Layout mirrors the source tree: entries for `src/auth/login.ts` live in `.nit/src/auth/login.ts.jsonl`.
- One line per entry (JSONL) so diffs and merges behave sensibly.
- Session records live in `.nit/sessions/<session_id>.json`.
- `.nit/` is committed to the repo. Nit changes travel with branches and appear in PR diffs alongside the code changes that justify them.

### 6.2 Derived index

- A local, gitignored cache at `.nit/index.db` (SQLite) provides fast top-down queries (`find`), reverse lookup (entries anchored in file X), and status derivation.
- The index is fully rebuildable from the sidecar files. It is never the source of truth.
- Nit rebuilds affected slices of the index on the post-commit hook, and can rebuild fully with `nit reindex`.

### 6.4 Configuration

Two-tier config, resolved by shallow merge with local overriding committed:

- **`.nit/config.json`** — committed. Team-shared decisions that affect the semantics of retrieval and validation.
- **`.nit/config.local.json`** — gitignored. Per-developer environmental preferences.

Initial schema (small on purpose; extend only when there's a real need):

```json
{
  "version": 1,
  "lookback_window": 10,
  "languages": ["typescript", "javascript", "python", "go"],
  "hooks": { "post_commit": true },
  "doctor": { "strict_in_ci": false }
}
```

`lookback_window` belongs in the committed file because different values produce different `explain` results — it is a shared semantic decision, not a personal preference. `hooks` belongs in local because developers may want to bypass hooks temporarily (e.g., profiling) without affecting the team.

### 6.3 Append-only

- Entry content is **append-only**: `text`, `parent_id`, `created_by`, `anchor` coordinates, and `orphaned`/`last_known_snippet` are never rewritten once committed, except by the anchor-maintenance hook updating `range`, `content_hash`, `commit_snapshot`, and `orphaned`/`last_known_snippet` as code drifts.
- **SHA stamp fields** (`introduced_at_commit`, `anchor.commit_snapshot`) are hook-maintained: set on first commit, updated on amend/rebase to match current history. This is the only intentional deviation from strict append-only, and it is bounded to the post-commit hook.

---

## 7. Write path

### 7.1 Trigger model

Hybrid, exposed as an MCP server:

1. **Root requirements are captured deterministically** at the start of each session via `nit.session.start(raw_utterance)`. The agent is never asked to paraphrase.
2. **Sub-requirements are recorded at the agent's discretion** via `nit.record(...)` during work. Sparse by design — the agent decides when a decision is worth recording.
3. **Anchors are stamped with commit metadata** by the post-commit hook after each commit that touches source files.

### 7.2 MCP tool surface

| Tool | Purpose |
|---|---|
| `nit.session.start({ raw_utterance, created_by })` | Create a session record. Returns `session_id`. |
| `nit.session.append({ session_id, utterance, created_by })` | Append another human utterance to an existing session. All appended utterances are concatenated into the session's verbatim corpus, which subsequent `record` / `confirm` calls validate against. Enables multi-turn work under one continuing ask without forcing cross-session references. |
| `nit.record({ session_id, text, text_source, created_by, anchor?, parent_id? })` | Append an entry. Hard-rejects non-verbatim human entries. |
| `nit.explain(file, line_or_range, mode?)` | Bottom-up. Return the provenance chains for a line or range. All entries whose anchor covers (or overlaps, for a range query) the target are returned, ordered by precedence tier then recency. `mode: "current"` (default) applies the derived-status window; `mode: "full"` returns the full unfiltered decision log. |
| `nit.find(query, filters?)` | Top-down. Substring search over entry `text` (v1) plus optional filters (author kind, file, orphaned state). Returns matching entries with anchors. |
| `nit.confirm({ entry_id, session_id, utterance_span })` | Elevate an existing agent entry with a verbatim human confirmation. Hard-rejects if the span is not a substring of the session utterance, if the entry is not agent-authored, if the entry is already confirmed, or (v1) if the session differs from the entry's session. |
| `nit.list(file)` | Enumerate all entries anchored in a file. |

### 7.3 Session lifecycle

- Sessions start explicitly (`nit.session.start`) and are otherwise **eternal** — there is no `session.end`. A session id remains a valid target for `record`, `confirm`, and `append` indefinitely.
- Additional human utterances that continue the same ask are added via `nit.session.append`. The session's verbatim corpus is the concatenation of the initial utterance and all appended utterances; all verbatim validation (for human-authored entries and confirmations) checks the full corpus.
- Deciding whether a new user message starts a new session or appends to the current one is the agent's judgment call. Nit does not enforce a policy. Reasonable heuristic: append when the new message clearly continues the prior ask; start a new session when the topic changes.
- The session record is the canonical source for verifying `text_source: "verbatim"` on human-authored entries and for verifying confirmation utterance spans.

### 7.4 Concurrency

- The MCP server is **single-process per repository** in v1. All writes are serialized inside the server: file appends are protected by an in-process lock, and index updates run under the same lock.
- Multiple concurrent sessions are supported — a single server can hold many active `session_id`s, and any tool call may reference any of them. This covers multi-agent workflows within a single MCP process (e.g., an orchestrator delegating to subagents).
- Running **two MCP servers against the same `.nit/` directory concurrently** is not supported in v1 (interleaved writes may corrupt JSONL). An advisory file lock at `.nit/.lock` prevents accidental double-start; if the lock is present, the second server exits with a clear error rather than proceeding.
- Read tools (`explain`, `find`, `list`) are safe to call concurrently and do not block on the write lock beyond the duration of a single line append.

---

## 8. Read path and retrieval

### 8.1 Anchor resolution

At read time, an anchor resolves in this order:

1. Match `symbol` in the current file, if provided and language is supported.
2. Match `range` + `content_hash` at the recorded lines.
3. Fuzzy match `content_hash` elsewhere in the file (in case the block moved).
4. If none succeed, the entry is treated as `orphaned` for this read; if this is the first observation of orphaning, the resolver may write back `orphaned: true` and `last_known_snippet` on the next hook run.

### 8.2 Status derivation

`nit.explain(..., mode: "current")` walks the last N entries anchored at or overlapping the target line (default N configurable, e.g. 10) and derives status:

- **canonical** — the latest active decision governing this range.
- **superseded** — a prior decision replaced by a later canonical one.
- **reverted** — a decision explicitly undone by a later entry whose text or authorship indicates reversal, or an entry whose anchor is orphaned within the lookback window.

**What counts as a conflict:** two entries conflict if their anchors overlap by at least one line in the same file, or if they anchor to the same symbol. Precedence rules apply only among conflicting entries; non-conflicting entries coexist and both remain retrievable.

**How supersession and reversion are detected:**

- **Explicit:** if entry B's `supersedes` list contains entry A, or `reverts` list contains entry A, that relationship is authoritative.
- **Implicit:** if entry B conflicts with an earlier entry A and neither of B's lists names A, B is treated as implicitly superseding A.
- **Reversion from orphaning:** if an entry's anchor becomes orphaned within the window and a later entry in the same region indicates intent not to restore, the orphaned entry is treated as reverted rather than merely superseded. In ambiguous cases, prefer `superseded`.

**Precedence rules within the window:**

- A top-level human entry outranks any agent entry that conflicts with it.
- A **confirmed** agent entry outranks unconfirmed agent entries. A later *unconfirmed* agent decision cannot silently supersede a confirmed one — supersession of a confirmed entry requires either a new human entry or a new confirmation on the superseding entry.
- Among peers at the same precedence tier, recency wins.
- An explicitly `reverted` entry, regardless of tier, is never canonical.

`nit.explain` surfaces confirmations inline in the returned chain (e.g. `"confirmed by user@example.com: 'yes, use sliding window'"`) so a reading agent immediately sees which decisions carry human weight.

Derivation is a pure function of the window; no persistent status is written.

### 8.3 Retention

- Entries are never deleted.
- The retention window is a **read-time** concept (last N per line), not a storage concern.
- `explain` in default mode returns the windowed view; in `full` mode returns everything.
- Token cost is bounded by the window, not by the size of history.

---

## 9. Git integration

### 9.1 Hooks

- **`post-commit`** — for each source file changed in the commit, re-resolve affected anchors; update `range`, `content_hash`, `orphaned`, and `last_known_snippet` as needed; stamp `introduced_at_commit` and `anchor.commit_snapshot` on entries created since the last commit; incrementally rebuild the derived index.
- Hooks are optional for correctness: passive read-time resolution always works. Hooks are an optimization that keeps the sidecar files diff-clean and the index warm.

### 9.2 File rename and delete

- **Rename:** the post-commit hook detects git's rename detection and moves the corresponding sidecar file to mirror the new source path. Each affected entry's `anchor.file` is updated. Anchors survive the rename intact.
- **Delete:** the sidecar file is left in place (entries are not destroyed). Every entry in the file is marked `orphaned: true` with `last_known_snippet` populated. The sidecar is now a historical record of a removed file — still queryable, still surfaced by `explain` when relevant, still counted by `nit doctor` (which lists deleted-file sidecars separately so the user can archive them if desired).

### 9.3 Merge behavior

- Nit sidecar files (JSONL, one entry per line) merge additively under standard git text merge in the common case: both branches added new entries → the merged file contains both, no conflict.
- The two realistic conflict cases and their handling:
  - **Both branches' post-commit hooks re-stamped the same existing entry** (different `content_hash`, `range`, or `commit_snapshot`). Git surfaces a text conflict on that JSONL line. The post-commit hook that fires on the merge commit itself resolves this by **re-stamping the entry against the merged working tree**, which produces the correct current values regardless of which side "won" the text merge. Users can `git checkout --ours` or `--theirs` on the sidecar file to unblock the merge, then let the hook fix it.
  - **Two branches added distinct entries that conflict semantically** (overlapping anchors, contradictory decisions). No text conflict — both entries land. Status derivation (§8.2) resolves precedence at read time. This is *correct*, not a bug: both decisions were made, both are recorded, the derivation surfaces the current canonical one.
- `nit doctor` after a merge lists any entries whose stamps still disagree with the working tree, so users can spot cases where the post-commit hook was bypassed.

### 9.4 History rewrites

- Rewriting history (rebase, squash, force-push over shared history) may leave dangling `parent_id` references or stale SHA stamps.
- `explain` and `find` **self-heal on read**: dangling parents surface as `dangling` in the returned chain; the reader sees what's available and is told what isn't.
- `nit doctor` reports dangling references and orphaned anchors as a health check.
- Preserving provenance across rewritten history is an **explicit non-goal**.

### 9.5 New git-adjacent nit commands

- `nit init` — install hooks, create `.nit/`, initialize the index, and write default `config.json`. In an existing repo, opens with zero entries; **historical code is not backfilled** (see §3.2 non-goals). Nit's value compounds forward from the point of adoption.
- `nit doctor` / `nit fsck` — validate SHA stamps against git history, list dangling parents and orphaned anchors, flag entries whose invariants don't hold (non-verbatim human text, cross-session parents, malformed JSON) — the primary detection surface for hand-edits to `.nit/` files. Supports `--strict` for CI use, which exits non-zero on any finding.
- `nit reindex` — rebuild the derived index from sidecar files.
- `nit recover <entry_id>` — for orphaned or drifted entries, print the original anchored code at `anchor.commit_snapshot` alongside the current state of the file. Concrete tool for the "why was this reverted, don't re-add it" workflow.

---

## 10. CLI surface (v1)

| Command | Purpose |
|---|---|
| `nit init` | Bootstrap a repo. |
| `nit explain <file>:<line> [--full]` | Human-facing wrapper over `nit.explain`. |
| `nit find <query>` | Human-facing wrapper over `nit.find`. |
| `nit list <file>` | Enumerate entries in a file. |
| `nit recover <entry_id>` | Reconstruct original code for an orphaned/drifted entry. |
| `nit doctor` | Health check. |
| `nit reindex` | Rebuild derived index. |
| `nit mcp` | Start the MCP server (stdio). |

Direct writes from the CLI are intentionally **not** in v1. Writes go through the MCP server so verbatim enforcement, session validation, and anchor stamping are consistent. Hand-editing `.nit/` files is discouraged but not blocked (git treats them as normal files); nit does **not** reject non-conforming entries at read time — instead, `nit doctor` catalogs violations, and `nit doctor --strict` is the intended enforcement point for CI.

---

## 11. Resolved design decisions

Recorded here rather than in the main body so the reasoning behind non-obvious choices is durable.

- **Hand-edits to `.nit/` files** — permitted but not sanctioned. Nit does not reject non-conforming entries at read time (that would punish readers for writer misbehavior and reduce nit's usefulness precisely when a repo is in a weird state). `nit doctor` is the sole detection surface; `nit doctor --strict` is the intended CI enforcement point.
- **No backfill in v1** — nit adoption is forward-only. Commit messages are not user queries, and `git blame` cannot reconstruct verbatim human intent; backfilled entries would violate the core invariant on day one and teach agents to trust noise. A future `nit backfill` (v2+) must produce clearly-marked `authored`/`agent` entries, never claim verbatim human intent.
- **Same-session parenting only in v1** — cross-session `parent_id` opens edge cases (window semantics, dangling-vs-legitimate disambiguation) without concrete v1 demand. Continuation of prior work is expressed by a new session whose top-level human entry quotes the continuation verbatim. Cross-session parenting deferred to v2.
- **Two-tier config** — `.nit/config.json` (committed) for shared semantics like `lookback_window`; `.nit/config.local.json` (gitignored) for per-developer environmental preferences like hook enable/disable. Shallow merge, local overrides committed.

---

## 12. Deferred to v2+

- Semantic/embedding search in `find`.
- Rich language coverage for symbol-aware anchors (v1 ships with a small set: TypeScript/JavaScript, Python, Go; others degrade to range + hash).
- Backfill from git history.
- Specialized merge drivers for `.nit/` files (beyond v1's post-commit-hook re-stamp).
- Multi-process MCP concurrency (multiple MCP servers writing to the same `.nit/` directory).
- Sharding the sidecar layout and index partitioning for repos beyond the v1 scale envelope.
- Signed entries and a stronger trust/authentication model.
- Tags / labels on entries.
- Cross-session confirmations (confirming an agent proposal from a prior session).
- Cross-session parenting (linking a new entry to a parent in a prior session).
- `nit backfill` — best-effort seeding of entries from git history for existing repos, with clear marking that backfilled entries are not verbatim human intent.
- Multi-repo / cross-repo requirements.
- Nit hosting UI (browse the provenance graph outside the CLI).
