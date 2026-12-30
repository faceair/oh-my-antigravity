<div align="center">

# oh-my-antigravity

### **Make Antigravity Great Again.**

*一次安装，给 [Antigravity](https://antigravity.google) 装上自进化记忆、实测省一半 Token 的统一 Bun JS + LSP + Hashline 运行时、已登录真实 Chrome 与后台桌面操控，以及跨模型 Codex 独立审查。*

[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=flat-square)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Linux%20%7C%20Windows-38BDF8?style=flat-square)](#快速开始)
[![Suite](https://img.shields.io/badge/Suite-Memory%20%C2%B7%20Runtime%20%C2%B7%20Workflow-FACC15?style=flat-square)](#四大核心能力)

[English](./README.md) · **简体中文** · [四大能力](#四大核心能力) · [实测省 Token](#实测-token-与额度节省) · [方案对比](#为什么-agy-eval-比基于-mcp-的浏览器与桌面方案更强) · [快速开始](#快速开始) · [可选配置](#可选配置与自动维护)

</div>

<br />

原生 Antigravity 每次新开对话都在“失忆”，改代码要一轮一轮零敲碎打读文件、复述旧代码，看网页只能开没登录的无痕沙箱，写完代码还自己给自己判卷。

装上 **`oh-my-antigravity`**，这四块短板一次补齐——**零多余 MCP 负担**，且**原生支持 macOS / Linux / Windows**。

---

## 四大核心能力

### 🧠 1. 真正会进化、还会自己做家务的 Memory
Claude Code、Cursor 都有记忆了，我们的记忆系统不仅全自动，而且**越用越干净，绝不会堆成垃圾场**：
- **开局即懂你**：打开任意项目，自动唤醒这个仓库的架构脉络、历史踩坑记录、当前分支快照以及你的个人偏好，不用每次重讲背景。
- **无感自动吸收（Auto-Learn）**：刚排完一个隐蔽 Bug 或踩通一套部署流程？对话结束时自动提炼关键经验落盘，零手动维护成本。
- **夜间自动蒸馏**：别的记忆插件只会无限往里塞流水账；我们的后台定时任务每天凌晨自动把零散对话浓缩成精炼的项目知识库，并顺手清掉已删除的项目。
- **技能按项目生长**：沉淀下来的操作手册自动收进对应项目的 `.agents/skills/`（全局只留真正跨项目通用的能力），每周自动合并碎片技能，且绝不触碰你手写或安装的第三方技能。

---

### ⚡ 2. `agy-eval`：统一 Bun 运行时 + Hashline 批改 + 语义 LSP + 真实 Chrome + 隐身桌面双手
主 Agent 和所有子 Agent 共用一套**按会话隔离、跨轮次常驻的 Bun JS 运行时**（`agy-eval`，独立子进程原生对齐工作区 `cwd`），由单个按需拉起的本地守护进程托管：

- **自带锚点的编译器级 LSP（`lsp`）**：自动发现并池化 21+ 种主流语言服务器（`gopls`、`rust-analyzer`、`typescript-language-server`、`basedpyright`/`pyright`、`clangd`、`sourcekit-lsp` 等），提供 `lsp.symbols`（文件大纲）、`lsp.refs`、`lsp.calls`（调用链树）、`lsp.def`、`lsp.hover`、`lsp.diag`、`lsp.actions` 与安全跨文件 `lsp.rename(..., { apply: true })`。每个符号范围和引用位置**自带 `line#hh` 锚点**，可直接送进 `editMany` 实现**零读盘删函数、改调用点**。
- **Hashline 批量切片读与原子批改（`readMany` / `editMany`）**：一次切片读取多文件指定行段（`readMany(["a.go:45-76", "b.go:1-60"])`）并附带 `45#a3|` 内容哈希锚点；`editMany` 按 `start`/`end`/`after` 精准替换、插入或删除（`""`），**告别在输出里大段复述旧代码**，支持单文件原子落盘，并在 LSP 已热启时自动附带 `[LSP errors]` 实时编译报错。
- **自带研发与运维全套原语**：多目录并发 `rg()`、`glob()`、`sh()`、**多机并发 `ssh(["prod-1", "prod-2"], "...")`**，以及 **`fetchPage(url)`**（通过你已登录的真实 Chrome 后台标签页提取干净 Markdown 正文并自动关标签）。
- **数据常驻内存，随问随算**：大日志、JSON/CSV、`bun:sqlite` 数据库读进内存一次，先在 JS 里过滤聚合再返回精炼结果，不让长输出撑爆上下文。
- **直接操控你「已登录」的真实 Chrome（`browser`）**：不用重启浏览器、不用重新扫码过 2FA，直接在日常 Chrome 后台静默开标签页操作内网后台或云控制台。
- **后台「不抢鼠标」操控原生桌面应用（`computer` — macOS / Linux / Windows）**：你在前台正常写代码、聊微信，Agent 在后台通过系统无障碍树（macOS `AXUIElement` / Linux X11·Wayland `AT-SPI` / Windows `UI Automation`）、原生菜单栏和截图自动点测模拟器、Flutter/Electron 桌面端或系统软件——**不抢光标、不切焦点**。

```javascript
// agy-eval：1 次调用串起 LSP 大纲 + 调用树 + Hashline 跨文件批改 + 跑测试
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
// agy-eval：同一运行时里抓取内网文档 + 多机并发 SSH + 后台操控原生桌面应用
const doc = await fetchPage("https://wiki.internal/runbook/deploy");
const hosts = await ssh(["prod-1", "prod-2"], "uptime && df -h /");

const { window: sim } = await computer.apps.open("Simulator"); // 全程后台执行，不抢鼠标和焦点
await sim.menu.select(["Device", "Shake"]);                    // 直调系统原生菜单栏，告别盲猜像素
const axTree = await sim.ax({ maxDepth: 4 });                  // 读取带 [ref=eN] 的无障碍语义树
return { doc, hosts, axTree };
```

#### 实测 Token 与额度节省
基于真实多文件 Go / TypeScript 重构会话的 transcript 统计（统一 `agy-eval` + Hashline `editMany` + `lsp` 对比传统 `read_file`/`edit_file` 会话，按单个逻辑读/搜/改操作归一化）：

| 指标（每逻辑操作） | 传统文件工具 | 统一 `agy-eval` | 变化幅度 |
| :--- | :---: | :---: | :---: |
| **吞吐量（`ops / turn`）** | `1.73` | **`2.37`** | **+37%**（少跑 ~27% 模型轮次） |
| **非缓存输入 Token** | `3,801` | **`1,965`** | **-48.3%** |
| **缓存读取 Token** | `130,470` | **`83,025`** | **-36.4%** |
| **输出 Token *(单价最贵)*** | `782` | **`346`** | **-55.8%**（零复述旧代码） |
| **综合单位成本 / 额度** | 基准 | **~0.50–0.55×** | **直省 ~45%–50%** *(不含 `worker` 模型节省的额度)* |

#### 为什么 `agy-eval` 比基于 MCP 的浏览器与桌面方案更强？

| 对比方案 | 实际使用体验痛点 | `agy-eval` 赢在哪里 |
| :--- | :--- | :--- |
| **Playwright MCP / Chrome DevTools MCP / 内置无痕 `browser`** | 要么拉起**未登录的空白隔离浏览器**（碰到公司 SSO/2FA 直接卡死），要么拆成 `click`、`fill`、`snapshot` 十几个 MCP 工具——**每点一下按钮就要等一轮模型思考（6–8s）**，填个表跑一分钟，工具定义还常驻挤占上下文。 | 直接连你**已登录的真实 Chrome**，在**一段 JS 代码里（`tab.run()`）把打开后台页、等待、填表、点击、抓数据一气呵成**，几秒跑完，且零 MCP 工具 Schema 占用。 |
| **Cua Driver（`cua-driver` MCP，Google AI Studio 推荐方案）/ Anthropic Computer Use** | 同样是“截张图 → 等一轮模型 → 点一下 → 再等一轮”的慢速回合制；需额外安装常驻 `CuaDriver.app` 守护应用，遇到 Electron/Qt 自绘界面无障碍树残缺时只能盲猜坐标。 | **代码级连续编排多步桌面动作**；独有**原生菜单栏直调（`win.menu.select()`）**绕过残缺自绘 UI；还能在同一代码块里直接跟本地文件、SQLite、真实 Chrome 联动，无需额外装独立 `.app`。 |
| **静态批处理 MCP（如 `agy-fast`）** | 写死 5 个固定 JSON 工具（每会话固定多吃 ~3K schema tokens），靠粗略文本解析出大纲，无法跨轮次保留内存数据。 | 统一常驻 Bun JS 子进程，内置 hashline `readMany`/`editMany`、多目录 `rg`/`glob`/`sh`/`ssh`/`fetchPage` + 带 `#hh` 锚点的真编译器 `lsp`——**零 MCP Schema 占用，综合省 ~45%–50% Token**。 |

---

### 🛡️ 3. 轻量流程编排 + 按需加载 `code-design` 设计技能 + 异构 Codex 把关
常驻规则只管纯粹的工程流程编排（问答、排障、运维零多余负担），通用架构与代码风格拆为独立的 `code-design` 技能，并自动兼容你本地的领域技能——在派单首轮零额外轮次同步给每个并发 Worker，合流后再由主模型全局收口。

#### 四角色正交协作流程
1. **按需对齐设计技能与单轮全并发施工（默认 `Gemini Helium (XHigh)`）**：
   - 进入多文件编码或重构时，主模型按需加载内置的 **`code-design`** 技能（及任何匹配的本地/项目技能），先在底层模块定好共享领域类型与可复用原语——把复杂度花在有长期正收益的核心能力与可组合原语上，低频边缘情况仅用 1～2 行校验或安全回退处理，并以高内聚具体类型（`Tell, Don't Ask`、组合优于继承、拒绝空壳类与单实现伪接口）组织代码。
   - 主模型按互不冲突的文件租约并发派发 **`Gemini Helium (XHigh)` 的轻量 `worker`**（支持通过 `workflow.json` 或 `WORKFLOW_WORKER_MODEL` 覆盖），在 Brief 中附上 `Required Skills` 路径；Worker 在**第 1 轮并行读取目标源码的同一批次里顺手读入对应 `SKILL.md`**（`+0` 额外往返轮次），单轮完成构建与验证。
2. **并行审视窗口：外部单轮抓 Bug（`agy-reviewer`）‖ 主模型全局架构收敛**：
   - **异构单轮抓 Bug（`agy-reviewer`）**：针对跨模块（`>~150` 行）或核心高风险不变量改动，后台拉起 1 轮只读沙箱 **OpenAI Codex**（⚠️ **需要你自己额外安装并登录 `codex` CLI**），专抓硬核正确性、安全鉴权、跨边界契约与性能缺陷，按问题频率与影响做成比例裁决。
   - **主模型全量 Diff 结构收敛**：在后台等待窗口内，主模型对照 `code-design`（及项目技能）同步通读全量合流 `git diff`——将跨切片重复逻辑抽成共享可组合原语、把裸基础类型辅助函数与散落 `if flag` 分支收进领域类型方法，并将确认要修的 Bug 一并收入领域模型后，在定稿工作树上跑一次最终全量 QA。
3. **回合结束轻量交付审计（Stop Hook：`goal_audit`）**：每次**修改了文件**且 `update_steps` 中无未完成步骤的回合结束时自动触发，聚焦核对用户显式诉求无遗漏、最后一次改代码后验证证据新鲜、结论措辞与实测证据一致：
   - 自动汇总首轮与近期用户需求、工具活动、最终答复，以及完整的 subagent / `agy-reviewer` 调用与回信；
   - `VERDICT: pass` 静默放行，并顺带把本轮沉淀的长期经验/可复用流程静默写入 `memory_store`；`VERDICT: gaps` 自动打回补齐缺口并通过 `codex exec resume` 续审（单轮最多 `2` 轮，发新消息自动清零）；
   - 未安装 Codex CLI 或选用 `--reviewer builtin` 时，自动优雅降级为携带同一份活动快照引导内置 `reviewer` 子代理核验。

#### 跟 Antigravity 自带的 `/swarm` 和默认 Orchestrator 有什么区别？

| 维度 | Antigravity 自带 `/swarm` | 默认子代理 / `run_workflow` | `oh-my-antigravity` (`workflow`) |
| :--- | :--- | :--- | :--- |
| **启动与沟通成本** | **重型公共留言板模式**：需专门进 `/swarm`、配 Coordinator 和 Monitor，多个 Agent 围着留言板发帖盖楼——适合大型开放式探索，日常写代码太重太慢。 | 临时派 `self` 子代理（背着主模型全套臃肿规则，缓存命中差），或每次手写一次性编排脚本。 | **日常对话零门槛直出**：任何普通会话直接并发派发精简 `worker`（默认 `Gemini Helium (XHigh)`，高缓存命中率，且完整享有 `agy-eval` + `lsp`）。 |
| **质量与审查机制** | 同一模型池里的 Agent 互相讨论。 | 写完即交差，同一个模型自己审自己（同源盲区，容易互相放水或堆砌防御代码）。 | **按专长正交分工**：外部 **Codex 单轮抓 Bug**（`agy-reviewer`）与**主模型全局 KISS/OOP 结构收敛**并行重叠，退出时轻量 **Goal & Delivery 交付审计**（`goal_audit`）。 |
| **推进速度** | 留言板回合制往返。 | 常被拆成串行批次互相等。 | **依赖图（DAG）最大化并发**：无依赖切片全开，后台审查完自动事件唤醒主线程。 |

---

### 🪶 4. 零后台残留 + 自动扛过 `/compact`
- **极简工具面**：整套插件只有 `memory_store` **1 个轻量 MCP**，其余全部通过轻量本地 CLI（`agy-eval`、`agy-reviewer`）提供，不往上下文里塞臃肿的工具 Schema。
- **装上就忘掉它的存在**：`agy-eval` 守护进程在首次调用时毫秒级按需拉起，空闲 30 分钟后**自动释放内存与 LSP 进程并彻底退出**，不用时后台零残留。
- **长会话不失忆**：自动感知 Antigravity 压缩检查点（`/compact`），压缩后自动无感重注记忆、工作流与运行时规则，超长会话后半段依然稳定在线。

---

## 快速开始

**macOS / Linux：**
```bash
git clone https://github.com/faceair/oh-my-antigravity.git
cd oh-my-antigravity

# 一键安装全部插件（workflow / memory / runtime）
./install.sh

# 可选：按需分别禁用真实 Chrome（browser）或原生桌面控制（computer）
./install.sh --no-browser --no-computer

# 可选：同时部署真实 Chrome 扩展与每日/每周自动整理任务
./install.sh --with-browser-relay --with-automations --tz Asia/Shanghai
```

**Windows（PowerShell）：**
```powershell
git clone https://github.com/faceair/oh-my-antigravity.git
cd oh-my-antigravity

# 一键安装全部插件（workflow / memory / runtime）
.\install.ps1

# 可选：按需分别禁用真实 Chrome（browser）或原生桌面控制（computer）
.\install.ps1 -NoBrowser -NoComputer

# 可选：同时部署真实 Chrome 扩展与每日/每周自动整理任务
.\install.ps1 -WithBrowserRelay -WithAutomations -Tz Asia/Shanghai
```

> **前置要求与共存说明：**
> - **Python 3.9+** — 仅用标准库即可运行 `workflow` 与 `memory`（不装运行时可传 `--skip-runtime` / `-SkipRuntime`）。
> - **[Bun](https://bun.sh)** — 安装 `runtime` 的唯一必需依赖（提供 `agy-eval`、Hashline `readMany`/`editMany`、`lsp`、`rg`、`sh`/`ssh`、`fetchPage`）。
> - **[Rust](https://rustup.rs)** *(可选)* — 仅用于编译原生桌面 `computer` 扩展。若本机未装 `cargo`（或传了 `--no-computer` / `-NoComputer`），安装脚本会自动禁用 `computer` 并正常安装其余 `runtime` 能力。
> - **浏览器扩展与同类插件共存** — Chrome Relay 默认不注册，仅在显式传 `--with-browser-relay` / `-WithBrowserRelay` 时启用；`browser` / `fetchPage` 规则也只在检测到已安装扩展或在线 relay 时才注入。如果你已在用 `ego lite` 等独立浏览器，两者可以共存：这里只负责主 Chrome 和 `agy-eval` 脚本里的网页操作；传 `--no-browser` / `-NoBrowser`（或设 `OMP_RUNTIME_DISABLE_BROWSER=1`）可彻底关闭。若本机已装同类批量读写插件（如 `agy-fast`），建议停用其一避免规则冲突。
> - **[Codex CLI](https://github.com/openai/codex)** *(可选)* — 启用 `agy-reviewer` 跨模型审查（`npm i -g @openai/codex && codex login`；自动探测 `PATH`、npm 全局路径及 Windows 版 Codex Desktop）。若未安装 Codex CLI，`workflow` 会自动降级使用内置只读 `reviewer` 子代理（也可用 `--reviewer auto|codex|builtin` / `-Reviewer auto|codex|builtin` 显式指定）。

一行命令检查就绪状态：
```bash
agy-eval status
```

> [!TIP]
> **推荐模型搭配（速度 × 质量 × 额度最优解）：**
> - **主模型（Main）**：在 Antigravity 中直接选 **`Gemini 4 Neon (Medium)`**——架构判断稳、响应干脆，不会每轮过度思考干等半天；
> - **编码子代理（`worker`）**：默认走 **`Gemini Helium (XHigh)`**——单轮极速并发落地，成本低且质量稳定。可通过 `--worker-model <name>` / `-WorkerModel <name>`、`workflow.json` 的 `worker_model` 字段或环境变量 `WORKFLOW_WORKER_MODEL` 覆盖；
> - **独立审查（`agy-reviewer`）**：后台异步跑 **Codex** 做跨模型家族交叉兜底。

---

## 整体协同流程

```mermaid
flowchart LR
    A["打开任意项目<br/>自动唤醒项目记忆与仓库状态"] --> B["主 Agent<br/>共享原语建模 & 全局 KISS/OOP 收敛"]
    B <-->|1. 按文件租约单轮并发| W["轻量 Worker (Helium XHigh) + agy-eval"]
    B <-->|2. 单轮异步抓 Bug| C["agy-reviewer (需自配 Codex CLI)"]
    B -->|操作真实 Chrome 与后台桌面应用| R["agy-eval 常驻运行时"]
    B -->|3. 回合结束轻量交付审计| G["goal_audit (放行/打回 & 静默沉淀)"]
    G -->|长期经验与项目技能| M["Memory & Repo Skills"]
    S["夜间蒸馏 / 每周瘦身"] -->|越用越精炼| M
```

---

## 可选配置与自动维护

<details>
<summary><b>1. 连接你的真实 Chrome（使用 <code>browser</code> 与 <code>fetchPage</code> 时）</b></summary>

1. 运行 `./install.sh --with-browser-relay`（macOS/Linux）或 `.\install.ps1 -WithBrowserRelay`（Windows）。
2. 在 Chrome 打开 `chrome://extensions`，开启右上角**开发者模式**。
3. 点击**加载已解压的扩展程序**，选择 `~/.gemini/omp-runtime/browser-relay/extension`（Windows 下为 `%USERPROFILE%\.gemini\omp-runtime\browser-relay\extension`）。

</details>

<details>
<summary><b>2. 开启 macOS 后台桌面控制权限（使用 <code>computer</code> 自动化时）</b></summary>

1. 打开 **系统设置 → 隐私与安全性**。
2. 在 **录屏与系统录音** 和 **辅助功能** 中开启 **Antigravity**（若列表中没有，点左下角 `+` 添加 `/Applications/Antigravity.app`）。
3. **彻底退出并重启一次 Antigravity（`Cmd + Q`）** 让权限生效。

</details>

<details>
<summary><b>3. 配置 Codex CLI（用于 <code>agy-reviewer</code> 异构审查与 Goal Audit）</b></summary>

`agy-reviewer` 与回合结束的目标交付审计（`goal_audit`）依赖你本机自行安装并认证的 OpenAI Codex CLI（以 `codex exec -s read-only` 只读隔离运行）。如需自定义模型、推理档位或审计行为，可在 `~/.zshrc` / `~/.bashrc` 中配置：
```bash
export REVIEWER_MODEL="gpt-6.2-sol"         # 改为你本地 Codex 账号支持的模型名
export REVIEWER_EFFORT="medium"             # low | medium | high | xhigh | max
export REVIEWER_WAIT_SECONDS="240"          # 单次等待上限秒数，超时返回 job_id 可继续 wait（默认 240）

# 可选：Stop-Time Goal & Delivery Audit 开关与参数
export WORKFLOW_GOAL_AUDIT="true"           # 设为 false/0 可关闭
export WORKFLOW_GOAL_AUDIT_MAX_ROUNDS="2"   # 单轮用户请求最大打回轮数（新用户消息自动重置）
export WORKFLOW_GOAL_AUDIT_EFFORT="medium"  # 默认复用 REVIEWER_EFFORT
export WORKFLOW_GOAL_AUDIT_TIMEOUT="210"    # 单轮审计超时秒数
```

</details>

<details>
<summary><b>4. 开启夜间记忆蒸馏与技能自动维护</b></summary>

运行 `./install.sh --with-automations --tz Asia/Shanghai`（Windows 下运行 `.\install.ps1 -WithAutomations -Tz Asia/Shanghai`），然后在 Antigravity 侧边栏的 **Automations** 面板开启这两个定时任务：
- **Memory Consolidate**（每天 `03:00`）：把白天的零散对话浓缩成干净的项目 `MEMORY.md`，自动清理已删仓库。
- **Skills Maintain**（每周日 `04:00`）：自动巡检全局与各项目的自动生成技能，合并重复碎片，绝不碰你自己的手写技能。

</details>

---

## 开源协议与致谢

- 基于 **[MIT License](./LICENSE)** 开源。仓库仅包含代码与模板，你的所有记忆（`~/.gemini/memory`）与技能均 100% 留在本地。
- `plugins/runtime` 基于 **[oh-my-pi](https://github.com/can1357/oh-my-pi)**（MIT 协议）适配构建，详见 [THIRD-PARTY-NOTICES.md](./THIRD-PARTY-NOTICES.md)。
