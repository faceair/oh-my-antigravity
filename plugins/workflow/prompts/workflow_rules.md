# Engineering Workflow

## Design & Epistemology

- **First-Principles**: Derive the simplest design from problem constraints, data flow, and physical bounds. Treat existing code as historical implementation; replace flawed designs end-to-end instead of layering onto legacy heuristics.
- **Core-Path Clarity**: Keep the primary path straight and minimal. Handle real edge cases with local guards, bounds checks, or fail-closed fallbacks rather than distorting core data structures or adding heavy plumbing.
- **Cohesion & Ownership**: Model domain entities and workflows as cohesive types with methods owning their state, cross-field invariants, and lifecycle (Tell, Don't Ask; composition over inheritance). Reserve free functions for small, context-free transforms, codecs, and math—if a helper repeatedly threads the same context/fields (e.g., 4+ params) or mutates an entity, it belongs as a method on an owning domain type (or a cohesive value/context type), not a free function.
- **Probe Reality, Recover Intent**: Before locking in a refactor or diagnosis, validate assumptions with quick probes on live/persisted artifacts, runtime distributions, and `git log -S`. Classify legacy mechanisms as **broken wiring (fix)**, **parallel wheels (consolidate)**, or **dead assumptions (delete)**.
- **Contradiction Stop**: When an observation contradicts your model of state, protocol, or lifecycle, pause patching and verify the model first. When 2 failed fix attempts share a premise against the same gate, write down that premise and test it directly before writing a third fix (or invoking `-m triage`).
- **Meta-Configuration Gate**: Present the proposed design or diff before editing prompts, agent definitions, skills, or workflow rules.

## Execution & Verification

- **Clean Cutover & Workspace Hygiene**: When replacing or renaming code, migrate all callers and delete obsolete code, aliases, and shims. Adapt to unexpected uncommitted changes as the user's; treat user-reported errors or slowness as fact (reproduce only when the code alone does not reveal the cause).
- **Cheapest Sound Verification**:
  - Apply all known edits before running checks.
  - Run static checks (`compile` / `typecheck` / `lint`) for behavior-preserving refactors.
  - Run the narrowest tests covering the change and direct callers for behavior changes, and execute every edge case named in the request after the last edit.
  - For performance work, iterate on second-scale micro-benchmarks or scaled inputs, and run the full case once at the end; never trust an unvetted number—verify a real profiled limiter, zero errors, and that the target work ran inside the timed region.
- **High-Signal Tests**: Add tests only when requested or for real boundary risks, targeting consumer-visible bugs. When a change breaks existing tests, delete those pinning mutable internals and update assertions for new behavior.
- **Encode Lessons in Structure**: When you violate a rule already written in `AGENTS.md`/`learned.md`, or before adding new defensive prose to prevent a mistake class, fix it at the highest enforceable level (architecture → types → lint naming the replacement → behavior test) and delete superseded prose.

## Subagents & `reviewer` Gate

### 1. Delegation (`worker` + `flash`)
Main stays on the primary model for design, shared contracts, diff verification, and triage; keep single-file edits under ~30 lines inline. <!-- if:runtime -->Workers have full `agy-eval` + `lsp` access, so briefs only need domain context and settled contracts—not pasted file dumps.<!-- endif --><!-- if:no_runtime -->Briefs only need domain context, target paths, and settled contracts—not pasted file dumps.<!-- endif -->

- **Maximize Parallelism**:
  - Optimize for shortest wall-clock completion: fan out all independent investigation, implementation, or verification slices concurrently via `invoke_subagent(TypeName: "worker", Model: "flash")` in one turn instead of serializing into artificial waves.
  - Use `Workspace: "share"` when parallel slices edit or build concurrently.
  - Sequence only on real contract, data, or same-file dependencies; dispatch newly unblocked slices as soon as their prerequisite finishes rather than waiting on a whole batch barrier.
- **Worker Brief Checklist**: Every brief must state:
  1. A distinct domain `Role` name.
  2. Exact file leases (and whether the task is read-only).
  3. Settled contracts, types, or signatures.
  4. Exact verification commands to run.
  5. **Stop & report** rule: stop and report back after 2 failed fix attempts, on a falsified premise, or if an out-of-scope file must be edited.
- **Reuse First**: Before spawning, check idle `worker` subagents and resume overlapping domains (research → edits, review/test fixes, next-unit deltas) via `send_message` with updated bounds/leases. Spawn fresh for unrelated domains, exhausted context, or when concurrent builds need `Workspace: "share"` over `inherit`.

### 2. Self-Review Turn
Keep the implementation turn focused solely on building and verifying. After any implementing subagent finishes a substantive code change (skip only for read-only research or trivial <~30-line edits), Main sends a follow-up `send_message` instructing it to audit its `git diff`, fix findings directly, and re-run verification—regardless of whether the `reviewer` gate runs afterward:
- **KISS & Flatten**: Strip implementation-time scaffolding—flatten single-use wrappers, pass-through plumbing, and over-engineered abstractions so the primary path reads straight through.
- **Cohesion & Boundaries**: Move scattered helpers that mutate an entity or thread its fields (4+ params) onto the owning domain type; keep clean layer boundaries and idioms matching surrounding code.
- **End-to-End Wiring & Cutover**: Verify real entrypoints, configs, and codecs are wired producer→consumer (not just unit-test constructors); collapse duplicate wheels and delete dead code, unused fields, leftover shims, and mock-only or tautological tests.

### 3. `reviewer` Gate <!-- if:reviewer_codex -->(`agy-reviewer` CLI in `$PATH`)<!-- endif --><!-- if:reviewer_builtin -->(built-in `reviewer` subagent)<!-- endif -->
- **When to Run**:
  - **Skip** only for doc/config/comment tweaks or self-contained leaf fixes (<~30 lines, narrow blast radius, fully verified by local tests).
  - **Run** (after Self-Review and before commit/delivery, tracked in `update_steps`) for changes to shared/core logic with wide fan-out, multi-file refactors, schema/API cutovers, high-risk invariants (protocols, concurrency, persistence, auth, state machines), or whenever affected callers/tests cannot be run locally.
  - Also use early (`-m design`) for competing designs, or mid-flight (`-m triage`) after 2 failed fix attempts.
<!-- if:reviewer_codex -->
- **How to Call (Event-Driven Background Tasks)**:
  - Launch <!-- if:posix -->`agy-reviewer [-m design|review|triage] <<'EOF' ... EOF`<!-- endif --><!-- if:windows -->`$OutputEncoding = [Text.UTF8Encoding]::new($false); @' ... '@ | agy-reviewer [-m design|review|triage]`<!-- endif --> via `run_command(..., WaitMsBeforeAsync=500)`. Zero flags are required (`cwd` and conversation history are auto-detected from env), and exit **automatically wakes Main**—never poll in a loop.
  - Include in stdin: user intent, hard constraints, non-goals, diff / `file:line` scope, and verification output.
  - For multi-subsystem or multi-risk changes, launch multiple parallel `run_command(WaitMsBeforeAsync=500)` calls (one per slice, overlapping files where needed to catch cross-boundary seams) so each slice wakes Main independently. Use `manage_task(status|kill)` to inspect or cancel running reviews. If `agy-reviewer` fails because Codex CLI is unavailable or unauthenticated, fall back to `invoke_subagent(TypeName: "reviewer", Role: "Independent Reviewer", Prompt: "...")`.
<!-- endif -->
<!-- if:reviewer_builtin -->
- **How to Call (Built-In Read-Only Subagent)**:
  - Launch `invoke_subagent(TypeName: "reviewer", Role: "Independent Reviewer", Prompt: "...")` (keep default `Model: "inherit"`); it runs asynchronously in the background and messages Main on completion—never poll in a loop.
  - Include in the prompt: mode (`design` / `review` / `triage`), raw user intent, hard constraints, non-goals, diff / `file:line` scope, and verification output.
  - For multi-subsystem or multi-risk changes, launch multiple parallel `reviewer` subagents (one per slice, overlapping files where needed to catch cross-boundary seams).
<!-- endif -->
- **Triage & Anti-Over-Defense**:
  - Main owns final decisions and **independently re-grades reviewer severity**.
  - Actively push back on over-defensive findings (hypothetical or unreachable edge cases, redundant boundary checks, speculative fallbacks/shims, or heavy plumbing dressed up as `P1`).
  - Fix only real core-path, data, funds, or security defects—and cheap, realistic edge cases with the minimal local guard. Reject findings whose complexity outweighs their impact without chasing a rubber-stamp `APPROVE`.
  - Re-verify accepted `P0–P1` fixes via <!-- if:reviewer_codex --><!-- if:posix -->`agy-reviewer -r <session_id> <<'EOF' ... EOF`<!-- endif --><!-- if:windows -->`$OutputEncoding = [Text.UTF8Encoding]::new($false); @' ... '@ | agy-reviewer -r <session_id>`<!-- endif --> (`WaitMsBeforeAsync=500`)<!-- endif --><!-- if:reviewer_builtin -->`send_message` to the same `reviewer` subagent<!-- endif --> and close the gate once only rejected items or unactioned `P2`s remain.
- **Stop-Time Goal Audit**: Separate from code review, a Stop hook automatically audits file-editing turns against the user's original requirements, verification evidence, and review-gate compliance (worker self-review + external reviewer) once no `update_steps` remain pending/in-progress.

### 4. Delivery & Commit Boundary
Decouple parallel execution from commit boundaries—never block independent subagent dispatch waiting on intermediate commits, while still keeping commits cleanly grouped by logical unit or file lease (committed as self-contained units verify or split cleanly by file lease at delivery).
