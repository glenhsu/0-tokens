# 0-tokens

English | [简体中文](#简体中文) | [繁體中文](#繁體中文)

![0-tokens](assets/cover.jpg)

## English

**0-tokens lets an AI agent drive any desktop application on macOS and Windows through deterministic, zero-LLM-token visual workflows.** Record a GUI sequence once (F9) — clicks, typing, and IF/ELSE/WHILE/LOOP logic built on OpenCV concentric-ROI template matching — then replay it indefinitely by overriding variables only. The agent orchestrates *which* workflow runs and *with what inputs*, but never spends a vision or browser token *looking at the screen*: local OpenCV matching replaces the eye, so a 30-step desktop task costs 0 LLM tokens instead of thousands. Workflows are exposed over MCP (list / run / patch / rollback) with a CLI fallback, and runtime shortcut mapping (Cmd↔Ctrl, Spotlight↔Launchy) keeps one recording portable across operating systems.

### The core mechanism

A vision-LLM agent "sees" the screen at every step — expensive, slow, and non-deterministic. 0-tokens takes the eye out of the loop entirely:

```
   RECORD ONCE (human, F9)              REPLAY ANYTIME (AI, 0 LLM tokens)
  ┌──────────────────────────┐        ┌─────────────────────────────────────┐
  │ GUI steps captured as     │        │ AI: run_workflow(name, variables)   │
  │ visual step cards —       │ ─────▶ │ Local OpenCV concentric-ROI match   │
  │ OpenCV templates + logic  │        │ locates the UI → clicks / types →   │
  │ (IF/ELSE/WHILE/LOOP)      │        │ done. No screenshot ever reaches an │
  └──────────────────────────┘        │ LLM.                                │
                                       └─────────────────────────────────────┘
```

The replay never calls a model. Matching is local (OpenCV), the control flow is declarative (step cards), and the only thing the AI decides is *which* workflow to run and *with which variables* — so cost and latency stay flat no matter how long the workflow is.

| Mechanism | What it does |
|---|---|
| OpenCV concentric ROI matching (1.5x→3x) | Locates UI elements locally — no vision LLM |
| Two-stage full-screen fast search | Fast, Retina-aware template location |
| F9 record → JSON step cards | A GUI sequence becomes a replayable artifact |
| Variables-only override | One workflow serves many inputs (dynamic queries) |
| IF / ELSE / WHILE / LOOP | Conditional and loop logic inside a workflow |
| MCP: list / run / patch / rollback | AI orchestration + governed maintenance + safety net |
| Runtime shortcut mapping | Cmd↔Ctrl, Spotlight↔Launchy — one recording, two OSes |

### Current workflows (this list grows)

Shipped as worked examples: `ChatGPT 查詢`, `Gemini 查詢`, `Claude 查詢` — query an AI site by name plus a variable — and a visual step-card studio at `http://127.0.0.1:8765` for recording and editing. Any desktop app can be captured the same way; the examples are just where the library happens to be today.

### Install

1. Copy this repository's contents into your Hermes skills directory as `0-tokens/`, so `SKILL.md` lands at `~/.hermes/skills/0-tokens/SKILL.md`.
2. Install the 0-tokens engine (the application that provides `vision_engine`, `record_actions`, and the MCP server) per its own instructions.
3. Either mount the MCP server (`references/mcp-config-mac.yaml` on macOS, `references/mcp-config.yaml` on Windows) or use the CLI directly: `bash scripts/run_0tokens.sh --list`.
4. On macOS, grant **Accessibility** and **Screen Recording** to your terminal / agent. Windows needs no special permission.

### Principles

- **Zero tokens by construction** — the replay uses local OpenCV matching, never a vision LLM.
- **Deterministic** — the same workflow plus the same variables produce the same result; no model sampling in the execution path.
- **Governed AI edits** — every workflow carries an `ai_edit_policy` (`human_only` / `ai_safe_patch` / `ai_full_edit`); each AI change auto-snapshots, is verified by a re-run, and can be rolled back in one call.
- **Human data stays human** — your recordings and saved workflows are user data, never package content.

## 简体中文

**0-tokens 让 AI agent 通过确定性的、零 LLM token 的视觉工作流，驱动 macOS 和 Windows 上的任何桌面应用。** 录制一次 GUI 序列（F9）——点击、输入、以及基于 OpenCV 同心 ROI 模板匹配的 IF/ELSE/WHILE/LOOP 逻辑——然后只覆盖变量即可无限重放。agent 编排*运行哪个工作流*、*用什么输入*，但从不花视觉或浏览器 token 去*看屏幕*：本地 OpenCV 匹配取代了眼睛，所以一个 30 步的桌面任务花费 0 个 LLM token 而不是几千个。工作流通过 MCP（list / run / patch / rollback）暴露并配有 CLI 后备，运行时快捷键映射（Cmd↔Ctrl、Spotlight↔Launchy）让一份录制跨操作系统可移植。

### 核心机制

视觉 LLM agent 每一步都要「看」屏幕——昂贵、慢、且不确定。0-tokens 把眼睛整个从回路里拿掉：

```
   录制一次（人工，F9）                随时重放（AI，0 LLM token）
  ┌──────────────────────────┐        ┌─────────────────────────────────────┐
  │ GUI 步骤被录成视觉步卡 —   │        │ AI：run_workflow(name, variables)   │
  │ OpenCV 模板 + 逻辑        │ ─────▶ │ 本地 OpenCV 同心 ROI 匹配定位 UI →   │
  │ （IF/ELSE/WHILE/LOOP）    │        │ 点击 / 输入 → 完成。截图从不进 LLM。 │
  └──────────────────────────┘        └─────────────────────────────────────┘
```

重放从不调用模型。匹配在本机（OpenCV）、控制流是声明式的（步卡），AI 唯一决定的是*跑哪个工作流*、*用哪些变量*——所以无论工作流多长，成本和延迟都持平。

机制详见上表（OpenCV 同心 ROI 匹配、两段式全屏快搜、F9 录制→JSON 步卡、仅变量覆盖、IF/ELSE/WHILE/LOOP、MCP 治理＋回滚、跨平台快捷键映射）。

### 目前的工作流（这份清单会长大）

作为实例附上的：`ChatGPT 查詢`、`Gemini 查詢`、`Claude 查詢`——按名字加一个变量查询 AI 网站——以及 `http://127.0.0.1:8765` 的可视步卡工作室用于录制和编辑。任何桌面应用都能用同样方式捕获；这些例子只是库今天碰巧长到的地方。

### 安装

1. 把本仓库内容拷进你的 Hermes skills 目录、命名为 `0-tokens/`，让 `SKILL.md` 落在 `~/.hermes/skills/0-tokens/SKILL.md`。
2. 按引擎自身说明安装 0-tokens 引擎（提供 `vision_engine`、`record_actions` 和 MCP server 的应用）。
3. 要么挂载 MCP server（macOS 用 `references/mcp-config-mac.yaml`、Windows 用 `references/mcp-config.yaml`），要么直接用 CLI：`bash scripts/run_0tokens.sh --list`。
4. macOS 上给终端 / agent 授予**辅助使用**和**屏幕录制**权限。Windows 无需特殊权限。

### 原则

- **天生零 token**——重放用本地 OpenCV 匹配，从不用视觉 LLM。
- **确定性**——同样的工作流加同样的变量产生同样的结果；执行路径上没有模型采样。
- **受治理的 AI 编辑**——每个工作流带 `ai_edit_policy`（`human_only` / `ai_safe_patch` / `ai_full_edit`）；每次 AI 改动自动快照、靠重跑验证、一键可回滚。
- **人的数据归人**——你的录制和存档工作流是用户数据，绝不是包内容。

## 繁體中文

**0-tokens 讓 AI agent 透過確定性的、零 LLM token 的視覺工作流，驅動 macOS 和 Windows 上的任何桌面應用。** 錄製一次 GUI 序列（F9）——點選、輸入、以及基於 OpenCV 同心 ROI 模板匹配的 IF/ELSE/WHILE/LOOP 邏輯——然後只覆蓋變數即可無限重放。agent 編排*執行哪個工作流*、*用什麼輸入*，但從不花視覺或瀏覽器 token 去*看螢幕*：本地 OpenCV 匹配取代了眼睛，所以一個 30 步的桌面任務花費 0 個 LLM token 而不是幾千個。工作流透過 MCP（list / run / patch / rollback）暴露並配有 CLI 後備，執行期快捷鍵對映（Cmd↔Ctrl、Spotlight↔Launchy）讓一份錄製跨作業系統可移植。

### 核心機制

視覺 LLM agent 每一步都要「看」螢幕——昂貴、慢、且不定。0-tokens 把眼睛整個從迴路裡拿掉：

```
   錄製一次（人工，F9）                隨時重播（AI，0 LLM token）
  ┌──────────────────────────┐        ┌─────────────────────────────────────┐
  │ GUI 步驟被錄成視覺步卡 —   │        │ AI：run_workflow(name, variables)   │
  │ OpenCV 模板 + 邏輯        │ ─────▶ │ 本地 OpenCV 同心 ROI 匹配定位 UI →   │
  │ （IF/ELSE/WHILE/LOOP）    │        │ 點選 / 輸入 → 完成。截圖從不進 LLM。 │
  └──────────────────────────┘        └─────────────────────────────────────┘
```

重播從不呼叫模型。匹配在本機（OpenCV）、控制流是宣告式的（步卡），AI 唯一決定的是*跑哪個工作流*、*用哪些變數*——所以無論工作流多長，成本和延遲都持平。

機制詳見上表（OpenCV 同心 ROI 匹配、兩段式全螢幕快搜、F9 錄製→JSON 步卡、僅變數覆蓋、IF/ELSE/WHILE/LOOP、MCP 治理＋回滾、跨平台快捷鍵對映）。

### 目前的工作流（這份清單會長大）

作為例項附上的：`ChatGPT 查詢`、`Gemini 查詢`、`Claude 查詢`——按名字加一個變數查詢 AI 網站——以及 `http://127.0.0.1:8765` 的視覺步卡工作室用於錄製和編輯。任何桌面應用都能用同樣方式 capturing；這些例子只是庫今天碰巧長到的地方。

### 安裝

1. 把本倉庫內容拷進你的 Hermes skills 目錄、命名為 `0-tokens/`，讓 `SKILL.md` 落在 `~/.hermes/skills/0-tokens/SKILL.md`。
2. 按引擎自身說明安裝 0-tokens 引擎（提供 `vision_engine`、`record_actions` 和 MCP server 的應用）。
3. 要麼掛載 MCP server（macOS 用 `references/mcp-config-mac.yaml`、Windows 用 `references/mcp-config.yaml`），要麼直接用 CLI：`bash scripts/run_0tokens.sh --list`。
4. macOS 上給終端機 / agent 授予**輔助使用**和**螢幕錄製**許可權。Windows 無需特殊許可權。

### 原則

- **天生零 token**——重播用本地 OpenCV 匹配，從不用視覺 LLM。
- **確定性**——同樣的工作流加同樣的變數產生同樣的結果；執行路徑上沒有模型取樣。
- **受治理的 AI 編輯**——每個工作流帶 `ai_edit_policy`（`human_only` / `ai_safe_patch` / `ai_full_edit`）；每次 AI 改動自動快照、靠重跑驗證、一鍵可回滾。
- **人的資料歸人**——你的錄製和存檔工作流是使用者資料，絕不是包內容。

## License

[MIT](LICENSE) © glenhsu
