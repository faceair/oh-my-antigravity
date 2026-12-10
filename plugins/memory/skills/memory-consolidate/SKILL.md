---
name: memory-consolidate
description: >-
  Distill recorded Antigravity sessions into current-state project MEMORY.md and
  memory_summary.md, reconciling and pruning superseded entries in learned.md.
---

# Memory Consolidate

Two-phase offline memory consolidation over `~/.gemini/memory/` so project memory stays accurate, concise, and free of stale or contradictory history.

## Core Principles

1. **Current-State Truth, Not Changelog History**:
   - Capture what is true **today**: current architecture, key file paths, build/test/deploy conventions, hard invariants, recurring pitfalls, and durable user preferences.
   - **Never** record commit SHAs, one-off debugging narratives, temporary worktrees/paths, benchmark scratch numbers, or obsolete designs that were later replaced.
2. **Replace, Never Coexist**:
   - When a newer session or `learned.md` entry supersedes an older architecture, tool, or convention, **delete the old statement completely** instead of keeping both versions.
   - When a workspace still exists on disk and two memories conflict, verify against the current files on disk before writing.
3. **Never Invent, Preserve Exact Literals**:
   - **Never** invent, infer, or extrapolate facts absent from the sessions, `learned.md`, or current workspace files.
   - Preserve exact names, file paths, ports, versions, flags, and commands verbatim.
4. **Redact Secrets**:
   - Strip API keys, tokens, passwords, cookies, and private credentials before writing any memory file.
5. **No Unbounded Logs**:
   - Do not append to `raw_memories.md` (delete legacy `raw_memories.md` if present).

## Steps

### 1. Collect Pending Sessions & Prune Missing Projects
```bash
python3 ~/.gemini/config/plugins/memory/skills/memory-consolidate/scripts/prepare_consolidation.py --prune-missing
```
- Automatically removes memories for `/tmp` or deleted workspaces (`prunedProjects`).
- If `projects` is empty, report any `prunedProjects` (or `"No pending sessions to consolidate"`) and stop.

### 2. Phase 1 — Per-Session Signal Extraction
For each session in `projects[name]`, extract only durable technical signal:
- Architectural decisions, settled contracts, and module boundaries
- Build, test, install, or deployment commands and gotchas
- Durable user preferences and recurring pitfalls
- Skip transient chatter, failed intermediate attempts, and one-off tasks.

### 3. Phase 2 — Per-Project Consolidation
For each affected project `<name>` under `~/.gemini/memory/projects/<name>/`:

1. **Read Current State**: Read existing `MEMORY.md` and `learned.md` (if present), plus Phase 1 extractions for `<name>`.
2. **Rewrite `MEMORY.md` (≤ ~8 KB)** as clean, current-state reference documentation using clear sections:
   - `## Architecture & Key Paths`
   - `## Build, Test & Release Conventions`
   - `## Invariants & Pitfalls`
   - `## User Preferences`
3. **Rewrite `memory_summary.md` (≤ ~1.5 KB, 1–2 concise paragraphs)**:
   - High-signal startup overview injected on session start and after `/compact`. Focus only on what an agent must know immediately upon opening the repo.
4. **Reconcile & Prune `learned.md`**:
   - Absorb durable lessons from `learned.md` into `MEMORY.md`.
   - Remove entries in `learned.md` that are **superseded, contradictory, already enforced by code/lint/`AGENTS.md`, or cleanly captured in `MEMORY.md`**, keeping only recent, still-valid, high-signal lessons that aren't redundant (never blindly wipe active user preferences or unabsorbed recent lessons).
   - When the same mistake class recurs across **2+ distinct sessions** (count distinct sessions from transcripts, using `learned.md` as leads—multiple records of the same incident across a transcript and `learned.md` count as 1), flag it under `## Invariants & Pitfalls` as a candidate to **sink into architecture, types, lint, or tests** instead of adding more prose.
   - If `raw_memories.md` exists, delete it so stale raw dumps do not accumulate.

### 4. Advance Watermark
```bash
python3 ~/.gemini/config/plugins/memory/skills/memory-consolidate/scripts/prepare_consolidation.py --mark-done <maxMtime>
```
