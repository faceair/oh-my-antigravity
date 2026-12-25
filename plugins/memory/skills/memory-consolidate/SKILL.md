---
name: memory-consolidate
description: >-
  Distill recorded Antigravity sessions into crisp, current-state project MEMORY.md
  and memory_summary.md without duplicating AGENTS.md or code internals, while
  reconciling and pruning learned.md.
---

# Memory Consolidate

Two-phase offline memory consolidation over `~/.gemini/memory/` so project memory stays accurate, readable, high-signal, and free of repo-derivable noise.

## Admission Gate (Every Entry Must Pass All 3)

1. **Not derivable from the repo**: Cannot be found quickly by reading `AGENTS.md` / `CLAUDE.md` / `README` / build files / CI workflows, or grepping the source tree.
2. **Durable & behavior-changing**: Still true tomorrow and changes how future agents act.
3. **Not mechanically enforced**: Skip rules already guaranteed by types, compiler, linter, or tests.

### What DOES Belong
- **Project context & external topology**: 1–2 sentence repo identity, sibling repos, pointer to `AGENTS.md`, prod/staging/CI hosts, service locations, backup status, and deploy-on-confirm boundaries.
- **Operational, tooling & benchmark pitfalls**: Non-obvious environment traps, third-party API/CLI limits, proxy/UA quirks, migration ordering gotchas, and benchmark/data measurement caveats.
- **Product, compliance & hard NO-GOs**: Privacy/secrecy boundaries, rejected approaches, external contract rules, and explicit constraints absent from `AGENTS.md`.
- **User preferences**: Durable style, review, naming, copy, UI, and workflow preferences expressed by the user.
- **Cross-session recurring mistakes**: Mistake classes seen across **2+ distinct sessions**, flagged as candidates to sink into types, lint, or tests rather than accumulating more prose.

### What Does NOT Belong
- Architecture maps, package-by-package trees, or struct/function/constant inventories that duplicate `AGENTS.md` or code.
- Build/test/lint commands already listed in `AGENTS.md`, `Makefile`, `package.json`, or CI workflows (keep only non-obvious quirks or remote build hosts).
- One-off bugfix checklists or line-level guard descriptions (e.g., "`fnX()` checks `slotMissing`", "`fnY()` clears slice refs").
- Commit SHAs, debugging narratives, temporary worktrees/paths, or benchmark scratch numbers.
- Secrets, API keys, tokens, passwords, cookies, account/zone/access IDs, or raw customer/third-party data.

## Anti-Compression Rule (Prune, Never Cram)

- **Write clear, readable natural language.** Each bullet must explain **what it is and why/when it matters** so a reader understands it on the first pass.
- **Never compress into telegram "symbol soup"** (BAD: `` `FnA`+`FnB`, free `x` (`pool`), guard `y`; `z` skips `w` ``).
- **When over budget, DROP the lowest-value or repo-derivable entries** instead of abbreviating prose into unreadable jargon. A crisp 2–5 KB `MEMORY.md` beats a bloated 8 KB wall of symbols.
- **Replace, never coexist**: When newer evidence supersedes an older fact, delete the old statement completely. When a workspace exists on disk and facts conflict, verify against current files on disk before writing.
- **Never invent**: Preserve exact hostnames, domains, paths, ports, versions, flags, and commands verbatim when they pass the admission gate.

## Expiration & Decay

- **Code-anchored entries (git-driven)**: `prepare_consolidation.py` records each project's `lastCommit` in `meta.json` and reports `changedRefs` (`git diff --name-status <lastCommit>..HEAD` matched against paths referenced in `MEMORY.md` plus `AGENTS.md`/`CLAUDE.md`). During Phase 2:
  - Deleted files (`D`): remove or update the referencing memory entry unless it remains valid externally.
  - Modified or renamed files (`M`/`R`): read the changed file to verify—delete entries graduated into `AGENTS.md`/code or superseded.
- **Volatile external states (`[YYYY-MM]` / `[pending YYYY-MM]`)**: Tag plans, pending confirmations, temporary workarounds, and third-party version bugs with `[YYYY-MM]` or `[pending YYYY-MM]`. Drop volatile entries older than 60 days without fresh corroboration (or mark `verify live` only for critical external hosts).
- **Budget LRU & protected entries**: When approaching the `~6 KB` soft target, evict the stalest, least-recently-corroborated operational/tooling entries first. Never auto-expire `## User Preferences` or `Hard NO-GOs` by age—replace them only on explicit newer user instructions.

## Steps

### 1. Collect Pending Sessions & Prune Missing Projects
```bash
python3 ~/.gemini/config/plugins/memory/skills/memory-consolidate/scripts/prepare_consolidation.py \
  --min-idle-hours 1 --prune-missing --out-dir ~/.gemini/memory/state/pending
```
- Removes memories for `/tmp`, brain-scratch, or deleted workspaces (`prunedProjects`).
- Writes one `<project>.json` per affected project under `~/.gemini/memory/state/pending/` and prints a compact manifest to stdout.
- If `projects` is empty, report any `prunedProjects` (or `"No pending sessions to consolidate"`) and stop.

### 2. Phase 1 — Per-Session Signal Extraction
For each session in `~/.gemini/memory/state/pending/<project>.json` (already turn-compacted with all `[USER]` messages preserved and settled `[ASSISTANT]` replies retained):
- Extract only signal passing the 3-part Admission Gate—especially **user corrections, preferences, rejected approaches, external host/tool quirks, benchmark caveats, and recurring mistakes**.
- Skip routine implementation logs, transient failures, and code-level summaries.

### 3. Phase 2 — Per-Project Consolidation
For each affected project `<name>` under `~/.gemini/memory/projects/<name>/`:

1. **Read baseline first**: Read existing `MEMORY.md` and `learned.md` (if present), plus `<workspace>/AGENTS.md` (and `CLAUDE.md` if present) and any `changedRefs` files flagged in the manifest when the workspace exists on disk.
2. **Rewrite `MEMORY.md` (soft target `≤ ~6 KB`, hard cap `8 KB`, omit empty sections)** using clear, readable bullets:
   - `## Project Context & External Topology`
   - `## Operational, Tooling & Benchmark Pitfalls`
   - `## Product, Compliance & Hard NO-GOs`
   - `## User Preferences`
   - Where `AGENTS.md` already covers architecture, invariants, or build/test commands, write a single pointer (`See AGENTS.md for ...`) instead of restating or abbreviating it.
3. **Rewrite `memory_summary.md` (`≤ ~1 KB`, 5–8 short plain bullets or 1–2 crisp paragraphs)**:
   - Startup essentials injected on session start and after `/compact`: repo identity + `AGENTS.md` pointer, external hosts/deploy boundaries, top non-obvious pitfalls or red lines, and key user preferences. Do **not** dump internal symbol lists.
4. **Reconcile & Prune `learned.md`**:
   - Absorb durable lessons from `learned.md` into `MEMORY.md` in clear prose (never drop unique operational/benchmark/compliance lessons during cleanup).
   - Remove entries in `learned.md` that are **superseded, contradictory, already enforced by code/lint/`AGENTS.md`, or cleanly absorbed into `MEMORY.md`**, keeping only unabsorbed recent items.
   - Count recurring mistake classes by distinct sessions (a transcript plus a `learned.md` note of the same incident counts as 1) and flag `2+` session recurrences as candidates to sink into types, lint, or tests.

### 4. Advance Watermark
```bash
python3 ~/.gemini/config/plugins/memory/skills/memory-consolidate/scripts/prepare_consolidation.py --mark-done <maxMtime>
```
