<div align="center">

# oh-my-antigravity

### **Make Antigravity Great Again.**

*把其他顶尖 Coding Agent 引以为傲的能力——以及它们还没有的杀手锏——一次性装进 [Antigravity](https://antigravity.google)。*

[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=flat-square)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Linux%20%7C%20Windows-38BDF8?style=flat-square)](#快速开始)
[![Plugins](https://img.shields.io/badge/Suite-Memory%20%C2%B7%20Runtime%20%C2%B7%20Workflow-FACC15?style=flat-square)](#四大核心能力)

[English](./README.md) · **简体中文** · [四大能力](#四大核心能力) · [方案对比](#为什么-agy-eval-比基于-mcp-的浏览器与桌面方案更强) · [快速开始](#快速开始) · [可选配置](#可选配置与自动维护)

</div>

<br />

原生 Antigravity 每次新开对话都在“失忆”，跑脚本只能靠一次性临时命令，看网页只能开没登录的无痕沙箱，写完代码还自己给自己判卷。

装上 **`oh-my-antigravity`**，这四块短板一次补齐。

---

## 四大核心能力

### 🧠 1. 真正会进化、还会自己做家务的 Memory
Claude Code、Cursor 都有记忆了，我们的记忆系统不仅全自动，而且**越用越干净，绝不会堆成垃圾场**：
- **开局即懂你**：打开任意项目，自动唤醒这个仓库的架构脉络、历史踩坑记录、当前分支脏文件以及你的个人偏好，不用每次重讲背景。
- **无感自动吸收（Auto-Learn）**：刚排完一个隐蔽 Bug 或踩通一套部署流程？对话结束时自动提炼关键经验落盘，零手动维护成本。
- **夜间自动蒸馏**：别的记忆插件只会无限往里塞流水账；我们的后台定时任务每天凌晨自动把零散对话浓缩成精炼的项目知识库，并顺手清掉已删除的项目。
- **技能按项目生长**：沉淀下来的操作手册自动收进对应项目的 `.agents/skills/`（全局只留真正跨项目通用的能力），每周自动合并碎片技能，且绝不触碰你手写或安装的第三方技能。

---

### ⚡ 2. `agy-eval`：不断电的代码大脑 + 已登录的真实 Chrome + 隐身桌面双手
告别一轮轮跑临时脚本、重读大文件。主 Agent 和所有子 Agent 都能直接调用**跨轮次常驻的 Python & JS 运行时**：
- **大幅省 Tool Call、省 Token 额度**：普通 Agent 查几个关键字、跑几项检查要连发 5–10 轮工具调用（每一轮都要把整场长对话历史重新算一遍 Token，又慢又烧额度）；`agy-eval` 把多步搜索、并发检查、多机命令和数据过滤合并进 **1 次调用**，并自动头尾折叠长日志（`≤8 KB`），不让废话撑爆上下文。
- **数据常驻内存，随问随算**：几百 MB 的日志、JSON/CSV、SQLite 数据库读进内存一次，后续对话直接接着过滤、算指标，秒级响应。
- **自带运维与研发瑞士军刀**：开箱内置多机并发 `ssh(["ser", "airlab"], "...")`、并发代码搜索 `rg()`、并发构建测试 `checks()`（自动折叠长报错）、`sh()` 与 `http()`，一行代码同时巡检多台服务器或跑完全套检查。
- **直接操控你「已登录」的真实 Chrome**：不用重启浏览器、不用重新扫码过 2FA，直接在日常 Chrome 后台静默开标签页操作内网后台或云控制台。
- **后台「不抢鼠标」操控原生桌面应用（支持 macOS / Linux / Windows）**：你在前台正常写代码、聊微信，Agent 在后台通过系统无障碍树（macOS `AXUIElement` / Linux X11·Wayland `AT-SPI` / Windows `UI Automation`）、原生菜单栏和截图自动点测模拟器、Flutter/Electron 桌面端或系统软件——**不抢光标、不切焦点**。

```python
# agy-eval py：变量跨轮次常驻内存，多机并发 SSH 与检查 1 次调用搞定
rows = [json.loads(line) for line in open("trace.jsonl")]     # 留在内存，下轮直接接着查
print(ssh(["prod-1", "prod-2"], "uptime && df -h /"))         # 多机并发 SSH
print(checks(["go vet ./...", "go test ./internal/..."]))     # 并发跑检查，自动折叠噪音
```

```javascript
// agy-eval js：同一段代码里操控已登录真实 Chrome + 后台原生桌面应用（1 次调用顶 8 轮 MCP）
const tab = await browser.open({ name: "ops", url: "https://dash.internal/deploys" });
const status = await tab.evaluate(() => document.querySelector(".build-badge")?.textContent);

const { window: sim } = await computer.apps.open("Simulator"); // 全程后台执行，不抢鼠标和焦点
await sim.menu.select(["Device", "Shake"]);                    // 直调系统原生菜单栏，告别盲猜像素
const axTree = await sim.ax({ maxDepth: 4 });                  // 读取带 [ref=eN] 的无障碍语义树
return { status, axTree };
```

#### 为什么 `agy-eval` 比基于 MCP 的浏览器与桌面方案更强？

| 对比方案 | 实际使用体验痛点 | `agy-eval` 赢在哪里 |
| :--- | :--- | :--- |
| **Playwright MCP / Chrome DevTools MCP / 内置无痕 `browser`** | 要么拉起**未登录的空白隔离浏览器**（碰到公司 SSO/2FA 直接卡死），要么拆成 `click`、`fill`、`snapshot` 十几个 MCP 工具——**每点一下按钮就要等一轮模型思考（6–8s）**，填个表跑一分钟，工具定义还常驻挤占上下文。 | 直接连你**已登录的真实 Chrome**，在**一段 JS 代码里（`tab.run()`）把打开后台页、等待、填表、点击、抓数据一气呵成**，几秒跑完，且零 MCP 工具 Schema 占用。 |
| **Cua Driver（`cua-driver` MCP，Google AI Studio 推荐方案）/ Anthropic Computer Use** | 同样是“截张图 → 等一轮模型 → 点一下 → 再等一轮”的慢速回合制；需额外安装常驻 `CuaDriver.app` 守护应用，遇到 Electron/Qt 自绘界面无障碍树残缺时只能盲猜坐标。 | **代码级连续编排多步桌面动作**；独有**原生菜单栏直调（`win.menu.select()`）**绕过残缺自绘 UI；还能在同一代码块里直接跟本地文件、SQLite、真实 Chrome 联动，无需额外装独立 `.app`。 |
| **静态批处理 MCP（如 `agy-fast`）** | 写死 5 个固定 JSON 工具（每会话固定多吃 ~3K schema tokens），无法跨轮次保留内存数据。 | 图灵完备的常驻 Python/JS REPL，自带 `rg()`/`checks()`/`ssh()`/`http()` 与内存变量保留——**1 次调用顶 5–10 次工具往返，既省轮次又省 Token，且零新增 MCP 工具**。 |

---

### 🛡️ 3. 极速并行子代理调度 + 减法自检 + 异构 Codex 独立审查

#### 我们的调度与双重把关是怎么运作的？
1. **按文件租约全并发（默认 `flash` 档位——落地更快、极省额度）**：主模型只负责顶层设计与边界裁决，把大量读代码、改文件、跑测试的体力活全部并发卸给 **`flash` 档位的轻量 `worker`**——落地速度翻倍，同时省下宝贵的主模型高阶额度（执行并行度与 git 提交解耦，绝不互相等）。
2. **主控驱动的「减法自检」（Post-Impl Self-Review）**：`worker` 第一回合只专注写完代码跑通测试；汇报后，主模型会单独发一条复审消息，强制 `worker` 对照自己的 `git diff` 做减法自检——拍平单次包装函数、收拢散落状态、删掉死代码与假测试。
3. **跨模型异步独立裁判（`agy-reviewer`）**：在交付关键改动前，主模型通过原生后台任务并行拉起 `agy-reviewer`（跑完自动事件唤醒主线程，零轮询等待）：
   - 底层调用只读沙箱模式的 **OpenAI Codex**（⚠️ **需要你自己额外安装并登录 `codex` CLI**），用**完全不同的模型家族**打破同模型自审的思维盲区；
   - 自动读取并脱水你们的真实聊天记录（防止主模型转述需求时“报喜不报忧”），同时由主模型把关最终裁决，主动挡掉吹毛求疵的“过度防御”建议。

#### 跟 Antigravity 自带的 `/swarm` 和默认 Orchestrator 有什么区别？

| 维度 | Antigravity 自带 `/swarm` | 默认子代理 / `run_workflow` | `oh-my-antigravity` (`workflow`) |
| :--- | :--- | :--- | :--- |
| **启动与沟通成本** | **重型公共留言板模式**：需专门进 `/swarm`、配 Coordinator 和 Monitor，多个 Agent 围着留言板发帖盖楼——适合大型开放式探索，日常写代码太重太慢。 | 临时派 `self` 子代理（背着主模型全套臃肿规则，缓存命中差），或每次手写一次性编排脚本。 | **日常对话零门槛直出**：任何普通会话直接并发派发精简 `flash` `worker`（高缓存命中率，且照样能调 `agy-eval`）。 |
| **质量与审查机制** | 同一模型池里的 Agent 互相讨论。 | 写完即交差，同一个模型自己审自己（同源盲区，容易互相放水或堆砌防御代码）。 | **两道独立关卡**：先强制子代理做**减法自检**，再拉起外部异构 **Codex 交叉审查** + 主模型反过度防御分诊。 |
| **推进速度** | 留言板回合制往返。 | 常被拆成串行批次互相等。 | **依赖图（DAG）最大化并发**：无依赖切片全开，后台审查完自动事件唤醒主线程。 |

---

### 🪶 4. 装上就忘掉它的存在
全本地运行（整套插件只用 `memory_store` 1 个轻量 MCP）。`agy-eval` 守护进程在首次调用时毫秒级按需拉起，空闲 30 分钟后**自动释放内存并彻底退出**，不用时后台零残留。

---

## 快速开始

**macOS / Linux：**
```bash
git clone https://github.com/faceair/oh-my-antigravity.git
cd oh-my-antigravity

# 一键安装全部插件（workflow / memory / runtime）
./install.sh

# 可选：同时部署真实 Chrome 扩展与每日/每周自动整理任务
./install.sh --with-browser-relay --with-automations --tz Asia/Shanghai
```

**Windows（PowerShell）：**
```powershell
git clone https://github.com/faceair/oh-my-antigravity.git
cd oh-my-antigravity

# 一键安装全部插件（workflow / memory / runtime）
.\install.ps1

# 可选：同时部署真实 Chrome 扩展与每日/每周自动整理任务
.\install.ps1 -WithBrowserRelay -WithAutomations -Tz Asia/Shanghai
```

> **前置要求：**
> - **Python 3.9+** — 仅用标准库即可运行 `workflow` 与 `memory`（不装运行时可传 `--skip-runtime` / `-SkipRuntime`）。
> - **[Bun](https://bun.sh) + [Rust](https://rustup.rs)** — 用于编译安装 `runtime`（`agy-eval`、Chrome Relay 与 macOS/Linux/Windows 原生桌面扩展）。
> - **[Codex CLI](https://github.com/openai/codex)** *(可选，需用户自行配置)* — 如需使用 `agy-reviewer` 跨模型审查，需自行安装并完成登录（`npm i -g @openai/codex && codex login`）。

一行命令检查就绪状态：
```bash
agy-eval status
```

> [!TIP]
> **推荐模型搭配（速度 × 质量 × 额度最优解）：**
> - **主模型（Main）**：在 Antigravity 中直接选 **`Gemini 4 Neon (Medium)`**——架构判断稳、响应干脆，不会每轮过度思考干等半天；
> - **编码子代理（`worker`）**：自动走 **`flash`（`Gemini 4 Hydrogen`）**——极速并发落地与自检，不消耗昂贵的主模型额度；
> - **独立审查（`agy-reviewer`）**：后台异步跑 **Codex** 做跨模型家族交叉兜底。

---

## 整体协同流程

```mermaid
flowchart LR
    A["打开任意项目<br/>自动唤醒项目记忆与仓库状态"] --> B["主 Agent"]
    B -->|1. 按文件租约全并发派发| W["轻量 Flash Worker + agy-eval"]
    W -->|2. 主控强制减法自检| B
    B -->|3. 后台异步异构把关| C["agy-reviewer (需自配 Codex CLI)"]
    B -->|操作真实 Chrome 与后台桌面应用| R["agy-eval 常驻运行时"]
    B -->|任务收工| M["自动沉淀经验与项目专属技能"]
    S["夜间蒸馏 / 每周瘦身"] -->|越用越精炼| M
```

---

## 可选配置与自动维护

<details>
<summary><b>1. 连接你的真实 Chrome（使用 <code>browser</code> 自动化时）</b></summary>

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
<summary><b>3. 配置 Codex CLI（使用 <code>agy-reviewer</code> 异构审查时必需）</b></summary>

`agy-reviewer` 依赖你本机自行安装并认证的 OpenAI Codex CLI（以 `codex exec -s read-only` 只读隔离运行）。如需修改默认模型或推理档位，可在 `~/.zshrc` / `~/.bashrc` 中配置：
```bash
export REVIEWER_MODEL="gpt-6.2-sol"   # 改为你本地 Codex 账号支持的模型名
export REVIEWER_EFFORT="medium"       # low | medium | high | xhigh | max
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
