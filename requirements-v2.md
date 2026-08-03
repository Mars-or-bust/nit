# Nit v2 — Requirements Document

**Status:** Draft
**Owner:** Ben Wortman
**Date:** 2026-08-03
**Supersedes:** `requirements.md` (v1)

---

## 1. Summary

Nit v2 is a **memory layer the coding harness maintains on the agent's behalf**, not a database the agent queries. The agent does not need to know nit exists. Relevant provenance is injected on file read; edits that touch previously-reverted ranges are blocked with prior reasoning surfaced. Writes are captured by wrapping the harness's existing prompt and edit paths — not by asking the agent to remember to call a `record` tool.

The v1 mental model (agent-authored entries, sessions, two-level trees, verbatim-quote invariant enforced by convention) is replaced with a harness-authored model where trust flows from the harness's control of the I/O surface.

---

## 2. What changed from v1 and why

| v1 | v2 | Reason |
|---|---|---|
| Agent calls `nit.record` / `nit.confirm` | Harness auto-writes entries by wrapping user prompts and agent edits | Agents don't reliably self-instrument; the harness already sees the ground truth |
| Agent calls `nit.explain` / `nit.find` on demand | Nits are pre-injected on file read within the viewed byte range | "Available via MCP" ≠ "actually consulted" |
| Nothing prevents re-editing reverted code | Edits touching a range with a `reverted` entry are blocked until acknowledged | The single concrete anti-loop win git can't provide |
| Line-range anchors | AST-node anchors (tree-sitter) with content-hash fallback; degrade to file-scoped when both fail | Line anchors drift on the first reformat; one confidently-wrong `explain` kills trust |
| Session + two-level entry tree | Flat entries with a `prompt_id` (derived from timestamp window over user turns) | The tree adds ceremony without carrying retrieval weight |
| SQLite index + substring search | JSONL sidecars + grep; add index only past 10k entries anywhere in the repo | Ship the smallest thing that works; index when measured need appears |
| `created_by` is agent-supplied (honor system) | `created_by` is set by the harness from its own auth / git config | The one interesting invariant in v1 had no enforcement |
| ~2100 LOC target | ~600 LOC target | Every surface is maintenance; v2 must earn each one |

---

## 3. Goals

- **Push, not pull.** Provenance reaches the agent without a tool call.
- **Block the loop.** Reverted ranges cannot be silently re-edited.
- **Trustworthy anchors.** An entry either points at the code it was written about, or is explicitly orphaned — never confidently wrong.
- **Zero write friction for the agent.** No `record` API in the agent's tool surface.
- **Measurable.** Ship with instrumentation sufficient to answer "does this change agent behavior?" within two weeks of daily use.

## 3.1 Non-goals

- Backfilling from git history (unchanged from v1).
- Cross-history preservation through force-push / aggressive rebase (unchanged).
- Semantic / embedding search.
- A cryptographic trust model. Trust derives from harness control of I/O, not signatures.
- Human-facing UI beyond a minimal CLI for inspection.

---

## 4. Architecture

### 4.1 Storage

- `.nit/entries/<path-mirroring-source>.jsonl` — one file per source file, append-only. One entry per line.
- `.nit/prompts/<yyyy>/<mm>/<prompt_id>.json` — the verbatim user turn (or window of turns) a set of entries derives from.
- No SQLite. No index. Retrieval is grep + JSON parse until measured need.

### 4.2 Entry schema

```json
{
  "id": "ulid",
  "prompt_id": "ulid",
  "kind": "requirement | decision | reverted",
  "text": "harness- or model-authored reasoning",
  "anchor": {
    "type": "ast | hash | file",
    "node_path": "module.ClassName.method_name",   // ast only
    "content_hash": "sha256:...",                   // hash fallback
    "byte_range": [start, end]                      // best-effort, advisory
  },
  "created_by": "harness-supplied identity",
  "created_at": "iso8601",
  "supersedes": ["entry_id", ...]                   // for reverts
}
```

### 4.3 Write path (harness-owned)

- **On user turn:** harness writes a `prompt` record with the verbatim message. Assigns `prompt_id`.
- **On agent edit:** harness diffs pre/post, and for each hunk writes a `decision` entry anchored to the enclosing AST node, with `text` populated from the model's own reasoning in the surrounding turn (extracted, not paraphrased). `prompt_id` links back.
- **On revert (git or agent-authored):** harness detects a hunk that reintroduces prior content or removes recently-added content and writes a `reverted` entry that `supersedes` the prior `decision`.

The agent has **no write API**. This eliminates the honor system entirely.

### 4.4 Read path (harness-owned)

- **File open (Read tool wrap):** harness intercepts, resolves overlapping entries via anchor, and prepends them as a compact block before the file contents. Only entries overlapping the requested byte range are injected.
- **Edit attempt (Edit tool wrap):** if the target range overlaps a `reverted` entry, the tool returns an error containing the prior reasoning. Agent must issue an explicit `nit.override` call (the *only* MCP tool exposed) with a justification, which is itself recorded.

### 4.5 Anchor resolution

Priority order on read:

1. **AST match:** parse file with tree-sitter, locate `node_path`. If found, use its current byte range.
2. **Content hash:** grep for `content_hash` across the file. If unique, use that range.
3. **File-scoped:** entry attaches to the whole file, flagged `orphaned: true` in the injected block.

Never guess. An entry with no valid anchor is *never* returned pointing at a specific line.

---

## 5. MCP surface

One tool, exposed to the agent:

| Tool | Purpose |
|---|---|
| `nit.override` | Acknowledge a blocked edit against a reverted range with a justification. |

Everything else (`record`, `explain`, `find`, `list`, `session.*`, `confirm`) is **removed from the agent surface**. `explain` / `find` remain as CLI commands for humans debugging the system.

---

## 6. Instrumentation (ships in v2, not deferred)

`.nit/metrics.jsonl` records, per event:

- `file_read_with_nits` — count of injected entries, byte overhead.
- `edit_blocked` — reverted-range hits, whether agent overrode.
- `revert_detected` — how often the harness saw an agent undo prior work.
- `anchor_resolution` — ast / hash / file / dropped, per read.

The success question v2 must answer: **does `revert_detected` decrease after N days of use in a repo where nit is active vs. a control period?** If it doesn't, the premise is falsified and v3 is not "more features."

---

## 7. Scope envelope

- ~600 LOC target across all Python modules.
- Single supported harness integration to start (Claude Code hooks). Other harnesses are v3.
- Single supported language for AST anchoring to start (Python via tree-sitter-python). Other languages fall through to content-hash / file anchors.
- Repos up to 10k source files, 100k total entries. No index until measured need.

## 8. Explicit deletions from v1

- `nit.session.start`, `nit.session.append` — replaced by prompt-window derivation.
- `nit.record`, `nit.confirm` — replaced by harness auto-capture.
- Two-level entry tree — flattened; `prompt_id` is the only grouping key.
- SQLite index (`index.py`), stamps, doctor's index-repair paths.
- Verbatim-quote invariant as a runtime check — the harness owns the verbatim text now.
- `created_by` as an agent-supplied field.

## 9. Resolved design decisions

### 9.1 Revert detection

Detection runs on every completed edit. For each `decision` entry active on the affected range:

1. Compute a **normalized hash** of the entry's original content: strip trailing whitespace, collapse runs of blank lines, ignore pure-indentation changes. Store as `content_hash_normalized` alongside the exact `content_hash`.
2. Compute the same normalized hash over each added-line block in the current edit's diff.
3. If a normalized hash from the current edit matches the normalized hash of content that was **removed** by a superseding `decision` entry, treat as a revert.

Rules:

- **Bias toward false negatives.** A missed revert costs one loop; a false positive blocks a legitimate edit and erodes trust in the whole system faster than v1's anchor drift did.
- **Only fire on removal-then-reintroduction**, not on parallel similar code. Requires the intervening `decision` to have actually deleted the bytes.
- **Cross-file reverts are out of scope for v2.** Same-file only. Cross-file revert detection needs a real similarity index and belongs with the retrieval work deferred past 10k entries.

Metrics record `revert_detected_confirmed` (agent overrode with justification acknowledging prior work) vs. `revert_detected_dismissed` (agent overrode citing a different reason). If dismissed >> confirmed, the heuristic is too loose.

### 9.2 Rationale capture

The harness **requires** an explicit `rationale` field on wrapped edit calls. Post-hoc prose scraping is rejected: it's fragile, ambiguous under multi-edit turns, and reintroduces the honor-system failure mode v2 exists to eliminate.

Concretely:

- The wrapped Edit / Write tools take an additional required `rationale: string` parameter (1-3 sentences).
- If the model omits it, the tool returns an error — the harness does not guess. Cost of the extra field is <50 tokens per edit; benefit is a clean, non-ambiguous `text` field on every `decision` entry.
- For agent-authored reverts (the model explicitly undoing prior code), the rationale flows into the `reverted` entry directly. For git-detected reverts (user runs `git revert`, or a merge undoes work), the harness writes the entry with `rationale: null` and `source: "git"`.

This does couple nit to a modified tool surface, and that coupling is the intended trade: it's what makes the trust model real.

### 9.3 Injection budget and multi-file fan-out

Injected block per file read is capped at **500 tokens**. Selection within the cap:

1. **Filter** to entries whose anchor overlaps (or falls within ±20 lines of) the requested byte range. If the read is whole-file, skip this filter.
2. **Rank** by: `reverted` entries first (highest anti-loop value), then most recent `decision`, then most recent `requirement`.
3. **Truncate** each entry's `text` to 200 chars before packing.
4. If entries remain unshown, append a one-line footer: `N more entries — run 'nit show <file>' to see all`. The agent can then choose to fetch, but the default path stays cheap.

Fan-out from a single `prompt_id` across many files is unbounded at write time — that's fine, entries are cheap. The cap is only on the read-side injection into agent context.

