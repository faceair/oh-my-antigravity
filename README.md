<div align="center">

# oh-my-antigravity

### **Make Antigravity Great Again.**

*Give [Antigravity](https://antigravity.google) the superpowers other top coding agents already brag about—and a few they don't have yet.*

[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=flat-square)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Linux%20%7C%20Windows-38BDF8?style=flat-square)](#quick-start)
[![Plugins](https://img.shields.io/badge/Suite-Memory%20%C2%B7%20Runtime%20%C2%B7%20Workflow-FACC15?style=flat-square)](#what-you-get)

**English** · [简体中文](./README.zh-CN.md) · [Features](#what-you-get) · [Why Not MCP / Swarm?](#why-agy-eval-beats-mcp-browser--desktop-tools) · [Quick Start](#quick-start) · [Setup](#optional-setup--automations)

</div>

<br />

Out of the box, Antigravity forgets everything the moment you open a new chat, runs one throwaway shell command at a time, can only browse in an unauthenticated sandbox, and grades its own homework.

**`oh-my-antigravity`** fixes all four in one install.

---

## What You Get

### 🧠 1. Memory That Actually Evolves (Without Turning Into a Junk Drawer)
Claude Code and Cursor remember across sessions—now Antigravity does too, completely hands-free:
- **Instant Project Recall**: Open any repo and Antigravity immediately knows its architecture, past landmines, current git state, and your personal preferences.
- **Zero-Effort Auto-Learn**: Finish a tricky debugging or deployment session and the agent automatically distills what it learned—no manual note-taking.
- **Sleep-Cycle Consolidation**: Instead of piling up stale notes forever, a nightly background job condenses raw session logs into clean project summaries and prunes deleted repos.
- **Repo-Scoped Skills**: Solved a gnarly benchmark or ops workflow? It saves right inside `<repo>/.agents/skills/` so it never clutters unrelated projects—with weekly auto-deduplication that never touches your hand-written skills.

---

### ⚡ 2. `agy-eval`: Live Brain + Your Real Chrome + Background Desktop Control
Both the main agent and every subagent get a **persistent Python & JS runtime** (`agy-eval`) that stays alive across turns:
- **Save Tool Calls, Save Tokens & Quota**: Instead of burning 5–10 separate tool-call round-trips (paying to re-process the entire conversation context every single turn), `agy-eval` collapses multi-step searches, checks, SSH ops, and data filtering into **one call**—and auto-folds noisy command output (`≤8 KB`) so logs never blow up your context window.
- **Keep Gigabytes in RAM**: Load huge logs, JSON/CSV dumps, or SQLite databases into Python once—query and slice across turns without re-reading disk.
- **Built-in Ops & Code Toolkit**: Parallel code search `rg()`, concurrent build/test runner `checks()` (with smart error folding), `sh()`, `http()`, and **multi-host parallel `ssh(["srv-1", "srv-2"], "...")`** in one line.
- **Drive Your *Real, Logged-In* Chrome**: Open background tabs directly in your everyday browser—keep all your SSO sessions, cookies, and 2FA without restarting Chrome.
- **Control Desktop Apps *in the Background* (macOS, Linux & Windows)**: Drive iOS Simulator, Flutter/Electron apps, or native desktop UI via OS Accessibility (`AX` on macOS, `AT-SPI` on Linux X11/Wayland, `UI Automation` on Windows), native menu bars, and screenshots—**without stealing your mouse cursor or window focus**.

```python
# agy-eval py — keep data in RAM, run parallel SSH & checks in 1 tool call
logs = [json.loads(line) for line in open("prod.jsonl")]     # loaded once, queried across turns
print(ssh(["web-1", "web-2"], "uptime && df -h /"))          # parallel multi-host SSH
print(checks(["go vet ./...", "go test ./internal/..."]))    # concurrent checks, folded output
```

```javascript
// agy-eval js — drive your real SSO Chrome + background desktop apps in 1 tool call
const tab = await browser.open({ name: "ops", url: "https://dash.internal/deploys" });
const status = await tab.evaluate(() => document.querySelector(".build-badge")?.textContent);

const { window: sim } = await computer.apps.open("Simulator"); // stays in background, cursor untouched
await sim.menu.select(["Device", "Shake"]);                    // native menu bar, zero pixel guessing
const axTree = await sim.ax({ maxDepth: 4 });                  // semantic [ref=eN] accessibility tree
return { status, axTree };
```

#### Why `agy-eval` Beats MCP Browser & Desktop Tools

| Approach | What Happens in Practice | How `agy-eval` Wins |
| :--- | :--- | :--- |
| **Playwright MCP / Chrome DevTools MCP / Built-in `browser`** | Either launches a **logged-out sandbox browser** (blocked by SSO/2FA) or exposes 15+ discrete MCP tools (`click`, `fill`, `snapshot`)—**burning one 6–8s LLM turn per click** and bloating every prompt with tool schemas. | Connects to your **real logged-in Chrome**, and scripts the *entire* multi-step UI flow + assertions inside **one JS block** (`tab.run()`) in seconds, with zero MCP schema overhead. |
| **Cua Driver (`cua-driver` MCP) / Anthropic Computer Use** | Step-by-step ping-pong over MCP (`get_window_state` → LLM turn → `click` → LLM turn), requires installing a separate `CuaDriver.app` daemon, and struggles on custom-drawn Electron/Qt controls. | **Code-batched desktop flows** in one cell, **native menu bar control (`win.menu.select()`)** that bypasses broken custom UI trees, direct chaining with local files/SQLite/Chrome, and zero standalone `.app` daemon. |
| **Static Batching MCPs (`agy-fast`)** | Hardcodes 5 fixed JSON tools (+3K permanent schema tokens/session) and still can't hold data in memory across turns. | Full Python/JS REPL with `rg()`, `checks()`, `ssh()`, `http()`, and persistent in-memory variables—**1 call replaces 5–10 tool calls, saving massive round-trip tokens with zero MCP schema overhead**. |

---

### 🛡️ 3. Fast Parallel Workers + Self-Review + Cross-Model Codex Gate
Stop watching a single agent edit files one by one—or trusting a model to grade its own blind spots.

#### How Our Subagent & Review Pipeline Works
1. **Disjoint-File Parallel Dispatch (`flash` by Default — Faster & Way Cheaper)**: Main focuses purely on architecture and contracts, offloading heavy codebase reads, multi-file edits, and test loops to concurrent **`flash`-tier `worker` subagents**—landing code **2–3× faster** while saving your flagship model quota (decoupling parallel execution from clean per-unit git commits).
2. **Main-Driven Self-Review**: Each worker focuses purely on building and testing first. Once done, Main sends a dedicated follow-up message forcing the worker to audit its own `git diff`—flattening single-use wrappers, co-locating state, and deleting dead code/shims before reporting back.
3. **Async Cross-Model Reviewer (`agy-reviewer`)**: Before shipping non-trivial changes, Main fires `agy-reviewer` as native background tasks—waking Main automatically on completion:
   - Runs an isolated, read-only **OpenAI Codex** session (**requires your own `codex` CLI installed & logged in**) so a *different model family* challenges Gemini/Claude's assumptions.
   - Automatically distills your raw conversation history so requirements lost in Main's summary get caught—while Main actively pushes back on nitpicky, over-defensive `P1` suggestions.

#### How This Differs from Antigravity's Built-in `/swarm` & Orchestrator

| Dimension | Antigravity `/swarm` | Default Orchestrator / `run_workflow` | `oh-my-antigravity` (`workflow`) |
| :--- | :--- | :--- | :--- |
| **Coordination Overhead** | Heavy **shared message board**: requires starting `/swarm`, spawning a monitor, and agents chatting on a public board—great for open-ended brainstorming, slow for daily coding. | Ad-hoc `self` subagents (inheriting bloated main prompts, poor cache hits) or writing custom Python orchestration scripts per task. | **Zero-ceremony daily driver**: works in any normal chat. Lean `flash` workers keep a tiny, cache-friendly prompt and still get full `agy-eval` power. |
| **Quality Control** | Peer agents debating from the **same model pool**. | Single-pass execution; same model reviews itself (shared blind spots & rubber-stamping). | **Two-stage gate**: forced post-impl **subtraction self-review** + **cross-model Codex verification** (`agy-reviewer`) with anti-over-defense triage. |
| **Execution Pacing** | Conversational board turns. | Often serialized into rigid batches/waves. | **DAG max-parallelism**: unblocked slices dispatch immediately; background reviews wake Main reactively with zero polling. |

---

### 🪶 4. Zero Idle Footprint
Everything runs locally (`memory_store` is the **only** MCP server in the entire suite). The `agy-eval` daemon starts on demand in milliseconds, isolates every chat and subagent, and **shuts itself down after 30 minutes of inactivity**.

---

## Quick Start

**macOS / Linux:**
```bash
git clone https://github.com/faceair/oh-my-antigravity.git
cd oh-my-antigravity

# Install all 3 plugins (workflow, memory, runtime)
./install.sh

# Optional: also set up Chrome Relay + daily/weekly maintenance automations
./install.sh --with-browser-relay --with-automations --tz Asia/Shanghai
```

**Windows (PowerShell):**
```powershell
git clone https://github.com/faceair/oh-my-antigravity.git
cd oh-my-antigravity

# Install all 3 plugins (workflow, memory, runtime)
.\install.ps1

# Optional: also set up Chrome Relay + daily/weekly maintenance automations
.\install.ps1 -WithBrowserRelay -WithAutomations -Tz Asia/Shanghai
```

> **Requirements:**
> - **Python 3.9+** — stdlib only; enough for `workflow` + `memory` (pass `--skip-runtime` / `-SkipRuntime` to skip `runtime`).
> - **[Bun](https://bun.sh) + [Rust](https://rustup.rs)** — required to build `runtime` (`agy-eval`, Chrome Relay, and the macOS/Linux/Windows native desktop addon).
> - **[Codex CLI](https://github.com/openai/codex)** *(optional, user-configured)* — required if you want `agy-reviewer` cross-model reviews (`npm i -g @openai/codex && codex login`).

Verify `runtime` readiness:
```bash
agy-eval status
```

> [!TIP]
> **Recommended Model Combo (Speed × Quality × Quota Sweet Spot):**
> - **Main Agent**: Select **`Gemini 4 Neon (Medium)`** in Antigravity—sharp architectural judgment without sluggish over-thinking delays.
> - **Subagents (`worker`)**: Automatically run on **`flash` (`Gemini 4 Hydrogen`)**—fast parallel implementation and self-review at a fraction of flagship quota cost.
> - **Independent Reviewer (`agy-reviewer`)**: Runs **Codex** asynchronously in the background as a cross-model safety net.

---

## How It Fits Together

```mermaid
flowchart LR
    A["Open Any Project<br/>Auto-Recall Memory & Repo State"] --> B["Main Agent"]
    B -->|1. Parallel File Leases| W["Lean Flash Workers + agy-eval"]
    W -->|2. Forced Subtraction Self-Review| B
    B -->|3. Async Cross-Model Gate| C["agy-reviewer (Codex CLI)"]
    B -->|Real Chrome & Desktop Apps| R["agy-eval Runtime"]
    B -->|Task Finished| M["Auto-Learn → Memory & Repo Skills"]
    S["Nightly / Weekly Cleanup"] -->|Distill & Deduplicate| M
```

---

## Optional Setup & Automations

<details>
<summary><b>1. Connect Your Real Chrome (for <code>browser</code> automation)</b></summary>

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
<summary><b>3. Configure Codex CLI for <code>agy-reviewer</code></b></summary>

`agy-reviewer` shells out to your local OpenAI Codex CLI (`codex exec -s read-only`). Install and authenticate it yourself first, and optionally customize the model/effort in `~/.zshrc` or `~/.bashrc`:
```bash
export REVIEWER_MODEL="gpt-6.2-sol"   # set to a model available on your Codex account
export REVIEWER_EFFORT="medium"       # low | medium | high | xhigh | max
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
