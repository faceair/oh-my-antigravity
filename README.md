<div align="center">

# oh-my-antigravity

### **Make Antigravity Great Again.**

*Give [Antigravity](https://antigravity.google) persistent memory, a unified Bun JS + LSP + Hashline runtime that cuts token burn in half, real logged-in Chrome & background desktop control, and cross-model Codex review—in one install.*

[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=flat-square)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Linux%20%7C%20Windows-38BDF8?style=flat-square)](#quick-start)
[![Suite](https://img.shields.io/badge/Suite-Memory%20%C2%B7%20Runtime%20%C2%B7%20Workflow-FACC15?style=flat-square)](#what-you-get)

**English** · [简体中文](./README.zh-CN.md) · [Features](#what-you-get) · [Benchmarks](#real-world-token--quota-savings) · [Comparisons](#why-agy-eval-beats-mcp-browser--desktop-tools) · [Quick Start](#quick-start) · [Setup](#optional-setup--automations)

</div>

<br />

Out of the box, Antigravity forgets everything the moment you open a new chat, burns dozens of turns reading and rewriting files one by one, can only browse in a logged-out sandbox, and grades its own homework.

**`oh-my-antigravity`** fixes all four in one install—with **zero extra MCP bloat** and **full macOS, Linux, and Windows support**.

---

## What You Get

### 🧠 1. Memory That Actually Evolves (Without Turning Into a Junk Drawer)
Claude Code and Cursor remember across sessions—now Antigravity does too, completely hands-free:
- **Instant Project Recall**: Open any repo and Antigravity immediately knows its architecture, past landmines, current git snapshot, and your personal preferences.
- **Zero-Effort Auto-Learn**: Finish a tricky debugging or deployment session and the agent automatically distills durable lessons—no manual note-taking.
- **Sleep-Cycle Consolidation**: Instead of piling up stale notes forever, a nightly background job condenses raw session logs into clean project summaries and prunes deleted repos.
- **Repo-Scoped Skills**: Solved a gnarly benchmark or ops workflow? It saves right inside `<repo>/.agents/skills/` so it never clutters unrelated projects—with weekly auto-deduplication that never touches your hand-written skills.

---

### ⚡ 2. `agy-eval`: Unified Bun JS Runtime + Hashline Edits + Pooled LSP + Real Chrome + Desktop Control
Both the main agent and every subagent share one **persistent Bun JS runtime** (`agy-eval`, isolated per conversation in its own workspace subprocess where `process.cwd()` matches your repo) backed by a single on-demand local daemon:

- **Compiler-Exact LSP Navigation with Direct Edit Anchors (`lsp`)**: Pooled, auto-discovered language servers (`gopls`, `rust-analyzer`, `typescript-language-server`, `basedpyright`/`pyright`, `clangd`, `sourcekit-lsp`, and 15+ more) with `lsp.symbols` (full symbol outlines), `lsp.refs`, `lsp.calls` (call hierarchy tree), `lsp.def`, `lsp.hover`, `lsp.diag`, `lsp.actions`, and safe cross-file `lsp.rename(..., { apply: true })`. Every symbol span and location includes **`line#hh` hashline anchors** that plug straight into `editMany`—enabling zero-read symbol deletions and call-site updates.
- **Hashline Batch Reading & Editing (`readMany` / `editMany`)**: Slice multiple files in one call (`readMany(["a.go:45-76", "b.go:1-60"])`) with `45#a3|` content-hash anchors, then batch multi-file edits with `editMany` (`start`/`end`/`after`, `""` to delete)—**never repeating old code in model output**, with per-file atomicity and instant `[LSP errors]` feedback whenever a language server is warm.
- **Built-in Dev & Ops Toolkit**: Parallel multi-directory `rg()`, `glob()`, `sh()`, **multi-host parallel `ssh(["srv-1", "srv-2"], "...")`**, and **`fetchPage(url)`** (extracts clean Markdown from pages in your real logged-in Chrome tab and auto-closes it).
- **Keep Data in RAM Across Turns**: Load large logs, JSON/CSV dumps, or SQLite (`bun:sqlite`) databases once—filter and aggregate in JS memory before returning concise output.
- **Drive Your *Real, Logged-In* Chrome (`browser`)**: Open background tabs directly in your everyday browser—keep all your SSO sessions, cookies, and 2FA without restarting Chrome.
- **Control Desktop Apps *in the Background* (`computer` — macOS, Linux & Windows)**: Drive iOS Simulator, Flutter/Electron apps, or native desktop UI via OS Accessibility (`AXUIElement` on macOS, `AT-SPI` on Linux X11/Wayland, `UI Automation` on Windows), native menu bars, and screenshots—**without stealing your mouse cursor or window focus**.

```javascript
// agy-eval — LSP outline + call hierarchy + hashline editMany + test in 1 tool call
const syms = await lsp.symbols(["src/daemon.ts", "src/lsp/manager.ts"]);
const calls = await lsp.calls("src/daemon.ts", "RuntimeDaemon", { direction: "in", depth: 2 });
await editMany([
  { path: "src/daemon.ts", start: "112#a3", end: "118#f1", replacement: "return this.reapIdle();" },
  { path: "src/lsp/manager.ts", after: "450#9c", replacement: "// warm check complete" },
]);
const testOut = await sh("bun test");
return { syms, calls, testOut };
```

```javascript
// agy-eval — real SSO Chrome + clean page Markdown + parallel SSH + background desktop apps
const doc = await fetchPage("https://wiki.internal/runbook/deploy");
const hosts = await ssh(["web-1", "web-2"], "uptime && df -h /");

const { window: sim } = await computer.apps.open("Simulator"); // stays in background, cursor untouched
await sim.menu.select(["Device", "Shake"]);                    // native menu bar, zero pixel guessing
const axTree = await sim.ax({ maxDepth: 4 });                  // semantic [ref=eN] accessibility tree
return { doc, hosts, axTree };
```

#### Real-World Token & Quota Savings
Measured directly on real multi-file Go/TypeScript refactoring sessions in Antigravity (unified `agy-eval` + hashline `editMany` + `lsp` vs. standard `read_file`/`edit_file` sessions, normalized per logical file/search/edit operation):

| Metric (per logical op) | Standard File Tools | Unified `agy-eval` | Impact |
| :--- | :---: | :---: | :---: |
| **Throughput (`ops / turn`)** | `1.73` | **`2.37`** | **+37%** (~27% fewer LLM turns) |
| **Uncached Input Tokens** | `3,801` | **`1,965`** | **-48.3%** |
| **Cache Read Tokens** | `130,470` | **`83,025`** | **-36.4%** |
| **Output Tokens *(most expensive)*** | `782` | **`346`** | **-55.8%** (zero old-code repetition) |
| **Overall Unit Cost / Quota** | baseline | **~0.50–0.55×** | **~45%–50% savings** *(before `worker` model savings)* |

#### Why `agy-eval` Beats MCP Browser & Desktop Tools

| Approach | What Happens in Practice | How `agy-eval` Wins |
| :--- | :--- | :--- |
| **Playwright MCP / Chrome DevTools MCP / Built-in `browser`** | Either launches a **logged-out sandbox browser** (blocked by SSO/2FA) or exposes 15+ discrete MCP tools (`click`, `fill`, `snapshot`)—**burning one 6–8s LLM turn per click** and bloating every prompt with tool schemas. | Connects to your **real logged-in Chrome**, and scripts the *entire* multi-step UI flow + assertions inside **one JS block** (`tab.run()`) in seconds, with zero MCP schema overhead. |
| **Cua Driver (`cua-driver` MCP) / Anthropic Computer Use** | Step-by-step ping-pong over MCP (`get_window_state` → LLM turn → `click` → LLM turn), requires installing a separate `CuaDriver.app` daemon, and struggles on custom-drawn Electron/Qt controls. | **Code-batched desktop flows** in one cell, **native menu bar control (`win.menu.select()`)** that bypasses broken custom UI trees, direct chaining with local files/SQLite/Chrome, and zero standalone `.app` daemon. |
| **Static Batching MCPs (`agy-fast`)** | Hardcodes 5 fixed JSON tools (+3K permanent schema tokens/session), relies on heuristic text outlining, and can't hold data in memory across turns. | Unified Bun JS subprocess with hashline `readMany`/`editMany`, `rg`/`glob`/`sh`/`ssh`/`fetchPage`, and compiler-exact `lsp` with `#hh` anchors—**zero MCP schema overhead and ~45%–50% lower token cost**. |

---

### 🛡️ 3. Lean Workflow Orchestration + `code-design` Skill + Cross-Model Codex Gate
Always-on rules stay lean and focused purely on workflow orchestration, while code-style and domain skills load on demand—with zero extra turns—across Main and parallel `worker` subagents.

#### How Our 4-Role Pipeline Works
1. **Skill Alignment & Parallel Worker Dispatch (`Gemini Helium (XHigh)` by Default)**:
   - On coding tasks, Main loads the bundled **`code-design`** skill (plus any matching local or repo skills) to establish shared domain types and reusable primitives up front—keeping KISS complexity budgets (composable primitives for high-value paths, 1–2 line guards/fallbacks for rare edge cases, zero fake interfaces) and high-cohesion OOP (`Tell, Don't Ask`, concrete types & composition) out of non-coding sessions.
   - Main fans out disjoint file leases to concurrent **`Gemini Helium (XHigh)` `worker` subagents** (configurable via `workflow.json` or `WORKFLOW_WORKER_MODEL`), passing `Required Skills` in each brief so workers read the relevant `SKILL.md` **in Turn 1 in parallel alongside target source files** (`+0` extra LLM round-trips) and complete their slice in one build-and-verify pass.
2. **Parallel Window — Single-Pass Bug Gate (`agy-reviewer`) ‖ Main Whole-Diff Audit**:
   - **External Bug Hunter (`agy-reviewer`)**: For cross-module (`>~150` lines) or high-risk core changes, Main fires one background pass of read-only **OpenAI Codex** (**requires your own `codex` CLI installed & logged in**) dedicated strictly to concrete correctness, security/auth, contract, and performance bugs, applying proportional triage.
   - **Main Whole-Diff Consolidation**: Overlapping in parallel while `agy-reviewer` runs, Main audits the unified `git diff` against `code-design` (and active project skills)—factoring cross-slice duplicates into shared primitives, folding scattered flags and field checks onto owning types, absorbing accepted bug fixes into domain methods, and running final QA once on the settled tree.
3. **Stop-Time Goal & Delivery Audit (`goal_audit`)**: Automatically runs a lightweight final check when a file-editing turn finishes (with no pending/in-progress `update_steps`) to verify explicit user-goal completeness, fresh verification evidence *after* the final edit, and claim–evidence alignment:
   - Inspects your opening & recent user requests, tool activity, final reply, and subagent / `agy-reviewer` calls and replies.
   - `VERDICT: pass` exits silently (and persists any optional durable `CAPTURE:` memories/skills via `memory_store`); `VERDICT: gaps` bounces Main to close material gaps via `codex exec resume` (capped at `2` rounds per user turn, resetting on the next user message).
   - When Codex CLI is unavailable or `--reviewer builtin` is selected, degrades cleanly to nudging the built-in `reviewer` subagent once with the same activity snapshot.

#### How This Differs from Antigravity's Built-in `/swarm` & Orchestrator

| Dimension | Antigravity `/swarm` | Default Orchestrator / `run_workflow` | `oh-my-antigravity` (`workflow`) |
| :--- | :--- | :--- | :--- |
| **Coordination Overhead** | Heavy **shared message board**: requires starting `/swarm`, spawning a monitor, and agents chatting on a public board—great for open-ended brainstorming, slow for daily coding. | Ad-hoc `self` subagents (inheriting bloated main prompts, poor cache hits) or writing custom Python orchestration scripts per task. | **Zero-ceremony daily driver**: works in any normal chat. Lean `worker` subagents (`Gemini Helium (XHigh)`) keep a tiny, cache-friendly prompt and still get full `agy-eval` + `lsp` power. |
| **Quality Control** | Peer agents debating from the **same model pool**. | Single-pass execution; same model reviews itself (shared blind spots & rubber-stamping). | **Specialized division of labor**: **single-pass Codex bug hunt** (`agy-reviewer`) overlapped with **Main whole-diff KISS/OOP consolidation** + **Stop-time Goal & Delivery Audit** (`goal_audit`). |
| **Execution Pacing** | Conversational board turns. | Often serialized into rigid batches/waves. | **DAG max-parallelism**: unblocked slices dispatch immediately; background reviews wake Main reactively with zero polling. |

---

### 🪶 4. Zero Idle Footprint & Compaction-Resilient
- **Minimal Surface Area**: `memory_store` is the **only** MCP server in the entire suite. Everything else runs through lightweight local CLIs (`agy-eval`, `agy-reviewer`) so tool schemas never bloat your context window.
- **Zero Idle Residue**: The `agy-eval` daemon starts on demand in milliseconds, isolates every chat and subagent, pools warm LSP servers, and **shuts itself down after 30 minutes of inactivity**.
- **Survives Long Sessions (`/compact`)**: Automatically detects Antigravity compaction checkpoints and seamlessly re-injects memory, workflow, and runtime guidance—so long sessions never lose their rules mid-flight.

---

## Quick Start

**macOS / Linux:**
```bash
git clone https://github.com/faceair/oh-my-antigravity.git
cd oh-my-antigravity

# Install all 3 plugins (workflow, memory, runtime)
./install.sh

# Optional: disable Chrome Relay browser use or native desktop computer use independently
./install.sh --no-browser --no-computer

# Optional: also set up Chrome Relay + daily/weekly maintenance automations
./install.sh --with-browser-relay --with-automations --tz Asia/Shanghai
```

**Windows (PowerShell):**
```powershell
git clone https://github.com/faceair/oh-my-antigravity.git
cd oh-my-antigravity

# Install all 3 plugins (workflow, memory, runtime)
.\install.ps1

# Optional: disable Chrome Relay browser use or native desktop computer use independently
.\install.ps1 -NoBrowser -NoComputer

# Optional: also set up Chrome Relay + daily/weekly maintenance automations
.\install.ps1 -WithBrowserRelay -WithAutomations -Tz Asia/Shanghai
```

> **Requirements & Compatibility:**
> - **Python 3.9+** — stdlib only; enough for `workflow` + `memory` (pass `--skip-runtime` / `-SkipRuntime` to skip `runtime`).
> - **[Bun](https://bun.sh)** — required for `runtime` (`agy-eval`, hashline `readMany`/`editMany`, `lsp`, `rg`, `sh`/`ssh`, `fetchPage`).
> - **[Rust](https://rustup.rs)** *(optional)* — only needed to build the native desktop `computer` addon. If `cargo` is missing (or `--no-computer` / `-NoComputer` is passed), `runtime` still installs normally with `computer` disabled.
> - **Chrome Relay & Plugin Coexistence** — Chrome Relay is **not** registered unless you pass `--with-browser-relay` / `-WithBrowserRelay`, and `browser` / `fetchPage` rules are injected only when the extension is installed or a live relay is detected. If you already use a dedicated browser like `ego lite`, both can coexist: `runtime` covers your everyday Chrome and scripted `agy-eval` flows. Pass `--no-browser` / `-NoBrowser` (or set `OMP_RUNTIME_DISABLE_BROWSER=1`) to turn it off. If you use overlapping file-batching plugins like `agy-fast`, disable one of them to avoid conflicting rules.
> - **[Codex CLI](https://github.com/openai/codex)** *(optional)* — enables cross-model reviews via `agy-reviewer` (`npm i -g @openai/codex && codex login`; auto-detects `PATH`, npm global, and Windows Codex Desktop). If Codex CLI is not installed, `workflow` automatically falls back to the built-in read-only `reviewer` subagent (override anytime with `--reviewer auto|codex|builtin` / `-Reviewer auto|codex|builtin`).

Verify `runtime` readiness:
```bash
agy-eval status
```

> [!TIP]
> **Recommended Model Combo (Speed × Quality × Quota Sweet Spot):**
> - **Main Agent**: Select **`Gemini 4 Neon (Medium)`** in Antigravity—sharp architectural judgment without sluggish over-thinking delays.
> - **Subagents (`worker`)**: Automatically run on **`Gemini Helium (XHigh)`**—fast single-pass parallel implementation at low cost. Override anytime with `--worker-model <name>` / `-WorkerModel <name>`, `worker_model` in `workflow.json`, or `WORKFLOW_WORKER_MODEL`.
> - **Independent Reviewer (`agy-reviewer`)**: Runs **Codex** asynchronously in the background as a cross-model safety net.

---

## How It Fits Together

```mermaid
flowchart LR
    A["Open Any Project<br/>Auto-Recall Memory & Repo State"] --> B["Main Agent<br/>Shared Primitives & KISS/OOP Consolidation"]
    B <-->|1. Parallel File Leases| W["Lean Workers (Helium XHigh) + agy-eval"]
    B <-->|2. Single-Pass Bug Gate| C["agy-reviewer (Codex CLI)"]
    B -->|Real Chrome & Desktop Apps| R["agy-eval Runtime"]
    B -->|3. Stop-Time Delivery Audit| G["goal_audit (Pass / Bounce & Capture)"]
    G -->|Durable Lessons| M["Memory & Repo Skills"]
    S["Nightly / Weekly Cleanup"] -->|Distill & Deduplicate| M
```

---

## Optional Setup & Automations

<details>
<summary><b>1. Connect Your Real Chrome (for <code>browser</code> &amp; <code>fetchPage</code>)</b></summary>

1. Run `./install.sh --with-browser-relay` (macOS/Linux) or `.\install.ps1 -WithBrowserRelay` (Windows).
2. Open `chrome://extensions` in Chrome and enable **Developer mode**.
3. Click **Load unpacked** and select `~/.gemini/omp-runtime/browser-relay/extension` (`%USERPROFILE%\.gemini\omp-runtime\browser-relay\extension` on Windows).

</details>

<details>
<summary><b>2. Grant macOS Background Control Permissions (for <code>computer</code> automation)</b></summary>

1. Open **System Settings → Privacy & Security**.
2. Enable **Antigravity** under **Screen & System Audio Recording** and **Accessibility** (click `+` to add `/Applications/Antigravity.app` if not listed).
3. **Quit and restart Antigravity (`Cmd + Q`)** once so macOS refreshes permissions.

</details>

<details>
<summary><b>3. Configure Codex CLI for <code>agy-reviewer</code> &amp; Goal Audit</b></summary>

`agy-reviewer` and the Stop-time Goal & Delivery Audit (`goal_audit`) shell out to your local OpenAI Codex CLI (`codex exec -s read-only`). Install and authenticate it yourself first, and optionally customize settings in `~/.zshrc` or `~/.bashrc`:
```bash
export REVIEWER_MODEL="gpt-6.2-sol"         # model available on your Codex account
export REVIEWER_EFFORT="medium"             # low | medium | high | xhigh | max
export REVIEWER_WAIT_SECONDS="240"          # seconds to wait before returning running job_id (default: 240)

# Optional: Stop-time Goal & Delivery Audit controls
export WORKFLOW_GOAL_AUDIT="true"           # set to false/0 to disable
export WORKFLOW_GOAL_AUDIT_MAX_ROUNDS="2"   # max bounce rounds per user turn (resets on next user message)
export WORKFLOW_GOAL_AUDIT_EFFORT="medium"  # defaults to REVIEWER_EFFORT
export WORKFLOW_GOAL_AUDIT_TIMEOUT="210"    # seconds per audit round
```

</details>

<details>
<summary><b>4. Enable Nightly Memory & Skill Maintenance</b></summary>

Run `./install.sh --with-automations --tz Asia/Shanghai` (or `.\install.ps1 -WithAutomations -Tz Asia/Shanghai` on Windows), then toggle both schedules on in Antigravity's **Automations** panel:
- **Memory Consolidate** (Daily `03:00`): Condenses recent sessions into clean project `MEMORY.md` summaries and removes deleted workspaces.
- **Skills Maintain** (Sundays `04:00`): Audits and merges fragmented auto-learned skills across global and project workspaces without touching your own skills.

</details>

---

## License & Credits

- Released under the **[MIT License](./LICENSE)**. Ships code and templates only—your memory (`~/.gemini/memory`) and skills stay 100% local on your machine.
- `plugins/runtime` builds upon **[oh-my-pi](https://github.com/can1357/oh-my-pi)** (MIT License). See [THIRD-PARTY-NOTICES.md](./THIRD-PARTY-NOTICES.md) for upstream attribution.
