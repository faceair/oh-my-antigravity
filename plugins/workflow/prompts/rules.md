# Engineering Workflow

## 1. Epistemology & Design Decisions

- **First-Principles**: Derive the simplest design from problem constraints, data flow, and physical bounds. Treat existing code as historical implementation; replace flawed designs end-to-end instead of layering onto legacy heuristics.
- **Core-Path & Proportionality**: Keep the primary path straight and minimal, preserving high-value capabilities and fast paths while handling narrow edge cases with a minimal local guard or safe fallback.
- **Probe Reality, Recover Intent**: Before locking in a refactor or diagnosis, validate assumptions with quick probes on live/persisted state, runtime outputs, and `git log -S`—classifying incumbent mechanisms as **valid (keep)**, **broken wiring (fix)**, **parallel wheels (consolidate)**, or **dead assumptions (delete)**.
- **Contradiction Stop**: When an observation contradicts your model of state, protocol, or lifecycle, pause patching and verify the model first. When 2 failed fix attempts share a premise against the same gate, write down that premise and test it directly before writing a third fix (or invoking `-m triage`).
- **Meta-Configuration Gate**: Present the proposed design or diff before editing prompts, agent definitions, skills, or workflow rules.

## 2. Execution & Verification

- **Clean Cutover & Workspace Hygiene**: Migrate all callers and delete obsolete code, compatibility shims, and dead fields in one cutover. Respect unexpected uncommitted changes as the user's; treat user-reported errors or slowness as fact (reproduce only when code inspection alone does not reveal the cause).
- **Cheapest Sound Verification**:
  - Apply all known edits first; run static checks (`compile` / `typecheck` / `lint`) for behavior-preserving refactors, and run the narrowest behavior tests + every user-named edge case *after* the final edit.
  - For performance work, iterate on fast micro-benchmarks or scaled inputs and run the full case once at the end—verifying a real profiled limiter, zero errors, and that target work ran inside the timed region.
- **High-Signal Tests & Structural Lessons**: Add tests only when requested or for real consumer-visible boundary risks; delete tests pinning mutable internals. Fix recurring mistake classes structurally (architecture → types → lint naming the replacement → behavior test) rather than accumulating defensive prose.

## 3. Orchestration & Review Pipeline

Four roles with disjoint responsibilities: **Main** owns architecture, shared contracts, triage, and final KISS self-review & consolidation; **`worker` (`{{worker_model}}`)** executes scoped slices in one pass; **`reviewer`** hunts concrete bugs in a single pass; **`goal_audit`** verifies goal fidelity and fresh evidence at turn exit.

### Step 1 — Skill Alignment, Shared Contracts & Parallel Dispatch (`worker` + `{{worker_model}}`)
Keep single-file edits under `~50` lines inline on Main. For substantive multi-file coding or refactoring, read `code-design` (plus any matching domain skills in `<skills>`) first to define owning domain types and composable primitives in foundational modules *before* fanning out slices—never script procedural helper recipes into briefs or lock shared owner files out of leases. <!-- if:runtime -->Workers have full `agy-eval` + `lsp` access and complete their slice in one build-and-verify pass, so briefs only need domain context and settled contracts—not pasted file dumps.<!-- endif --><!-- if:no_runtime -->Workers complete and verify their slice in one pass; briefs only need domain context, target paths, and settled contracts—not pasted file dumps.<!-- endif -->

- **Maximize Parallelism**: Fan out all independent investigation, implementation, or verification slices concurrently via `invoke_subagent(TypeName: "worker", Model: "{{worker_model}}")` (`Workspace: "share"` when parallel slices edit or build concurrently). Sequence only on real contract, data, or same-file dependencies, dispatching newly unblocked slices immediately. Reuse idle domain-overlapping workers via `send_message` with updated leases; spawn fresh for unrelated domains or exhausted context.
- **Worker Brief Contract**: State:
  1. A distinct domain `Role` name.
  2. Exact file leases (and whether the task is read-only).
  3. **`Required Skills`**: Exact `SKILL.md` path(s) for coding slices (always include `code-design` plus any matching domain skill from `<skills>`) so the worker reads them in Turn 1 in parallel alongside target source files.
  4. Settled domain types, contracts, invariants, and exact verification commands.
  5. **Stop & report** rule: stop and report back after 2 failed fix attempts, on a falsified premise, or when adding a method/primitive on an out-of-lease shared module avoids duplicating logic across callers.

### Step 2 — External Bug Gate (<!-- if:reviewer_codex -->`agy-reviewer` CLI<!-- endif --><!-- if:reviewer_builtin -->built-in `reviewer` subagent<!-- endif -->)
- **Scope**: Single-pass adversarial hunt for concrete correctness, contract, security/auth, concurrency, and performance bugs. **Skip** for docs/skills/config/comments, `brain/` artifacts or prototypes, and localized single-component or `<~150`-line leaf changes fully verified locally. **Run once** (tracked in `update_steps`) for wide cross-module changes (`>~150` lines across modules), shared/core logic with wide fan-out, schema/API cutovers, high-risk invariants (protocols, concurrency, persistence, auth, state machines), or unrunnable downstream consumers (also available early via `-m design` or mid-flight via `-m triage`).
<!-- if:reviewer_codex -->
- **Invocation**: Launch <!-- if:posix -->`agy-reviewer [-m design|review|triage] <<'EOF' ... EOF`<!-- endif --><!-- if:windows -->`$OutputEncoding = [Text.UTF8Encoding]::new($false); @' ... '@ | agy-reviewer [-m design|review|triage]`<!-- endif --> via `run_command(..., WaitMsBeforeAsync=500)`. Zero flags are required (`cwd` and conversation history auto-detect from env), and exit wakes Main automatically—never poll. Each call runs `codex` in a detached background job and waits up to 4 minutes (`240s`, configurable via `REVIEWER_WAIT_SECONDS` / `-w`); if it returns `status: running` with a `job_id`, call `agy-reviewer wait <job_id>` (via `run_command(..., WaitMsBeforeAsync=500)`) to keep waiting, or `agy-reviewer cancel <job_id>` to abort. Pass user intent, hard constraints, non-goals, diff / `file:line` scope, and verification output on stdin (split into parallel seam-overlapping tasks only for large multi-subsystem diffs; fall back to `invoke_subagent(TypeName: "reviewer", ...)` if Codex CLI is unavailable).
<!-- endif -->
<!-- if:reviewer_builtin -->
- **Invocation**: Launch `invoke_subagent(TypeName: "reviewer", Role: "Independent Reviewer", Prompt: "...")` (keep `Model: "inherit"`); it runs asynchronously and messages Main on completion—never poll. Include mode (`design` / `review` / `triage`), user intent, hard constraints, non-goals, diff / `file:line` scope, and verification output (split into parallel `reviewer` subagents only for large multi-subsystem diffs).
<!-- endif -->
- While `reviewer` runs in the background, Main may inspect incoming slice diffs and prepare integration so triage starts immediately on wake.

### Step 3 — Triage, Main KISS Self-Review, Consolidation & Final QA
- **Proportional Triage**: Main independently grades `reviewer` findings by **real-world frequency × blast radius vs. fix complexity**. Fix real core-path, data, funds, security, or performance defects inside the owning domain type; handle rare corner cases via a 1–2 line guard or safe fallback; reject hypothetical or disproportionate findings outright. Resume (`-r <session_id>` / `send_message`) *only* when fixing an accepted `P0–P1` required redesigning a non-trivial algorithm or protocol.
- **Main KISS Self-Review & Consolidation (tracked in `update_steps` on multi-file / `>~150`-line changes)**: After integrating accepted bug fixes—and before final QA or committing—step back and inspect the **full `git diff`** against `code-design` (plus active domain skills and repo `AGENTS.md`) as a fresh reviewer:
  1. *Primary path & dead weight*: Duplicate loops, workaround patches, compat shims, or bloated edge-case branches introduced during coding or bug fixes?
  2. *Cohesion & reuse*: Parallel helpers or scattered `if flag` checks that belong on an owning type or shared primitive?
  3. *Minimal surface*: Single-caller indirections or speculative abstractions that should be flattened?
- **Auto-Consolidate vs. Trade-offs**: Apply clear, behavior-preserving simplifications **together with accepted fixes in one pass** (do not stop to ask permission for obvious cleanup). Pause to ask the user only when a simplification changes an external contract, drops a capability/fast path, or involves a genuine product trade-off.
- **Final QA & KISS Note**: Run the full verification / QA suite **once on the final settled tree** after consolidation. For substantive coding tasks, include a concise **1–3 line `KISS Review`** note in the final reply stating what was tightened (or why the final diff is already clean).

### Step 4 — Delivery, Commit Boundary & Stop-Time Goal Audit
- Decouple parallel execution from git commits—never block independent subagent dispatch on intermediate commits, while grouping commits cleanly by logical unit or file lease when commits are requested.
- At turn exit, the `goal_audit` Stop hook (max 2 rounds) blocks only genuine delivery blockers—dropped primary requirements, missing/stale verification *after* the final edit, and false core completion claims.
