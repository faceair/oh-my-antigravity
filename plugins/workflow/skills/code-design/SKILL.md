---
name: code-design
description: >-
  Pragmatic software architecture, KISS complexity budgeting, composable primitives,
  and high-cohesion OOP guidelines for designing, implementing, and consolidating code changes.
---

# Code Design & Consolidation (`code-design`)

Apply these principles when designing shared contracts before implementation, writing production code in slices, and consolidating a unified `git diff` before final verification.

## 1. Straight Primary Path & KISS Complexity Budget

- **One Traceable Primary Path**: Derive the simplest design from problem constraints and data flow, keeping one clear semantic path from entrypoint to result. Replace flawed designs end-to-end rather than layering workarounds onto legacy heuristics.
- **Composable Primitives for High-Value Paths**: Preserve and build capabilities or fast paths that deliver genuine product or scale value—factoring them into **orthogonal, reusable primitives** composed by higher-level callers rather than duplicating bespoke logic per variant. Never silently drop an intentional fast path without stating affected workloads and trade-offs.
- **Strict Budget for Rare Edge Cases**: Keep core logic focused on common inputs; handle rare or degenerate corner cases via a **1–2 line boundary validation, early reject, or safe fallback** to the reference path rather than dozens of lines of special-case branching or distorted core data structures.
- **Zero Fake Abstractions**: Collapse duplicate mechanisms answering the same question, delete hollow pass-through wrappers, and never introduce interfaces solely for `"1 production implementation + 1 test fake"`.

## 2. Pragmatic High-Cohesion OOP

- **Cohesive Domain & Value Types**: Co-locate state, cross-field invariants, and mutations on owning types. Give recurring value concepts (ranges, masks, policies, budgets, identifiers) named types with methods rather than clusters of bare-primitive helpers or free functions threading the same fields.
- **Tell, Don't Ask**: Push predicates and state transitions inside the data owner via intent-revealing methods instead of peeking at fields across modules or scattering `if flag/mode` branches through callers.
- **Concrete Composition Over Ceremony**: Default to concrete types and explicit composition over inheritance. Avoid stateless `Helper` / `Manager` / `*Impl` shell classes; keep genuinely stateless math, formatting, codecs, and pure data transforms as plain functions.
- **Ownership & State Separation**: Organize modules and files by **invariant owner** (not procedural steps like `parse/validate/process`), and separate immutable configuration or definitions from per-operation mutable state.

## 3. Whole-Diff Consolidation Checklist

Before final verification on multi-file or multi-worker changes, audit the unified `git diff` across all touched modules:

1. **Cross-Slice DRY**: Factor parallel parsers, state machines, or repeated helpers built across slices into shared composable primitives in the owning foundational module.
2. **Cohesion & Triage Integration**: Fold scattered field checks, mode flags, and accepted bug-fix guards directly into owning domain or value type methods rather than tacking procedural `if` patches onto callers.
3. **Dead-Weight Trim**: Delete unused fields, compatibility shims, and speculative scaffolding with no real production caller, keeping each file compact and focused on a single domain owner.
