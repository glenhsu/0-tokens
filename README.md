# 0-tokens

English | [简体中文](#简体中文) | [繁體中文](#繁體中文)

![0-tokens](assets/cover.jpg)

## English

**0-tokens lets an AI agent drive any desktop application on macOS and Windows through deterministic, zero-LLM-token visual workflows.** Record a GUI sequence once (F9) — clicks, typing, and IF/ELSE/WHILE/LOOP logic built on OpenCV concentric-ROI template matching — then replay it indefinitely by overriding variables only. The agent orchestrates *which* workflow runs and *with what inputs*, but never spends a vision or browser token *looking at the screen*: local OpenCV matching replaces the eye, so a 30-step desktop task costs 0 LLM tokens instead of thousands. To be precise: the **replay** spends 0 vision tokens; orchestrating and debugging still consume ordinary tokens. Workflows are exposed over MCP (list / run / patch / rollback) with a CLI fallback, and runtime shortcut mapping (Cmd↔Ctrl, Spotlight↔Launchy) keeps one recording portable across operating systems.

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

> Related: [guiops](https://github.com/glenhsu/guiops) — the vision-LLM counterpart, where the AI operates the GUI *with its eyes*. Together they span the GUI-automation spectrum: teach-once zero-vision replay (0-tokens) vs. see-and-act (guiops).

### Current workflows (this list grows)

One worked example ships in this repo: [`examples/example_winr_notepad_type.json`](examples/example_winr_notepad_type.json) — a zero-template, keyboard-only workflow (Win+R → notepad → type a variable) that runs as-is, no F8 snipping needed. The heavier demos recorded in the author's environment (`ChatGPT 查詢`, `Gemini 查詢`, `Claude 查詢`) are **not bundled** — they embed personal screen coordinates. Author your own via the step-card studio at `http://127.0.0.1:8765`, starting from [`references/action-schema.md`](references/action-schema.md). Any desktop app can be captured the same way.

### Platform support

| OS | Engine form | Notes |
|---|---|---|
| macOS | Python engine directory (needs `python3` 3.10+) | default install `~/0-Tokens-Mac-Hermes` — the `Hermes` in the name is historical; the engine is agent-agnostic |
| Windows | `0-Tokens.exe` Portable (no Python needed) | can also run from a Python engine directory via `ZERO_TOKENS_DIR` |

> Version compatibility: skill layer **v2.1.0** ↔ engine **v2.1.0** (download from [Releases](https://github.com/glenhsu/0-tokens/releases)).

### Install

1. Copy this repository's contents into your AI agent's skills directory as `0-tokens/` (Hermes: `~/.hermes/skills/`, Claude Code: `~/.claude/skills/`, others follow their own convention), so `SKILL.md` lands at `<skills-dir>/0-tokens/SKILL.md`.
2. **This repo is the skill layer only.** The 0-tokens engine — the local app providing `vision_engine.py`, `record_actions.py`, `workflow_mcp_server.py`, and the Studio UI — ships separately: grab your platform's engine from the [Releases page](https://github.com/glenhsu/0-tokens/releases) (`0-Tokens-engine-mac.zip` for macOS, `0-Tokens-Portable-win.zip` for Windows), then `bash install_mac.sh` inside it (macOS) or unzip and run `0-Tokens.exe` (Windows).
3. Either mount the MCP server (`references/mcp-config-mac.yaml` on macOS, `references/mcp-config.yaml` on Windows) or use the CLI directly: `bash scripts/run_0tokens.sh --list`.
4. On macOS, grant **Accessibility** and **Screen Recording** to your terminal / agent. Windows needs no special permission.
5. **Verify**: run `bash scripts/run_0tokens.sh --list` (Windows: `.\scripts\run_0tokens.ps1 -List`) — expect a `{"workflows": ...}` JSON. If it errors, set `ZERO_TOKENS_DIR` (engine directory, both OSes) or `ZERO_TOKENS_EXE` (Windows engine EXE) as the script suggests.

> Engine-level troubleshooting (pynput guards, template shadowing, installer nesting, reinstall/migration): [references/troubleshooting.md](references/troubleshooting.md).

### Principles

- **Zero tokens by construction** — the replay uses local OpenCV matching, never a vision LLM.
- **Deterministic** — the same workflow plus the same variables produce the same result; no model sampling in the execution path.
- **Governed AI edits** — every workflow carries an `ai_edit_policy` (`human_only` / `ai_safe_patch` / `ai_full_edit`); each AI change auto-snapshots, is verified by a re-run, and can be rolled back in one call.
- **Human data stays human** — your recordings and saved workflows are user data, never package content.
- **Trust boundary** — workflows click and type on a real desktop. Only run workflow JSONs from trusted sources; treat them like scripts.

## 简体中文

**0-tokens 让 AI agent 通过确定性的、零 LLM token 的视觉工作流，驱动 macOS 和 Windows 上的任何桌面应用。** 录制一次 GUI 序列（F9）——点击、输入、以及基于 OpenCV 同心 ROI 模板匹配的 IF/ELSE/WHILE/LOOP 逻辑——然后只覆盖变量即可无限重放。agent 编排*运行哪个工作流*、*用什么输入*，但从不花视觉或浏览器 token 去*看屏幕*：本地 OpenCV 匹配取代了眼睛，所以一个 30 步的桌面任务花费 0 个 LLM token 而不是几千个。准确地说：**重放**本身花费 0 个视觉 token；编排和除错仍消耗普通 token。工作流通过 MCP（list / run / patch / rollback）暴露并配有 CLI 后备，运行时快捷键映射（Cmd↔Ctrl、Spotlight↔Launchy）让一份录制跨操作系统可移植。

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

> 相关项目：[guiops](https://github.com/glenhsu/guiops)——视觉 LLM 路线的对照，AI 用「眼睛」操作 GUI。两者构成 GUI 自动化光谱的两端：人教一次零视觉重播（0-tokens）与看屏即动（guiops）。

### 目前的工作流（这份清单会长大）

本仓库附带一个实测范例：[`examples/example_winr_notepad_type.json`](examples/example_winr_notepad_type.json)——纯键盘、免模板（Win+R → 记事本 → 输入变量文字），拿来就能跑。作者环境录制的重范例（`ChatGPT 查詢`、`Gemini 查詢`、`Claude 查詢`）**不随包附带**——内嵌个人屏幕坐标。用 `http://127.0.0.1:8765` 的步卡工作室录你自己的，从 [`references/action-schema.md`](references/action-schema.md) 起步。任何桌面应用都能用同样方式捕获。

### 平台支持

| 操作系统 | 引擎形态 | 说明 |
|---|---|---|
| macOS | Python 引擎目录（需 `python3` 3.10+） | 预设安装于 `~/0-Tokens-Mac-Hermes`——目录名里的 `Hermes` 是历史命名，引擎本身不绑 agent |
| Windows | `0-Tokens.exe` Portable（无需 Python） | 也可经 `ZERO_TOKENS_DIR` 用 Python 引擎目录运行 |

> 版本兼容：skill 层 **v2.1.0** ↔ 引擎 **v2.1.0**（见 [Releases](https://github.com/glenhsu/0-tokens/releases)）。

### 安装

1. 把本仓库内容拷进你的 AI agent 的 skills 目录、命名为 `0-tokens/`（Hermes：`~/.hermes/skills/`、Claude Code：`~/.claude/skills/`、其他 agent 依各自惯例），让 `SKILL.md` 落在 `<skills-dir>/0-tokens/SKILL.md`。
2. **本仓库只是 skill 层。** 0-tokens 引擎——提供 `vision_engine.py`、`record_actions.py`、`workflow_mcp_server.py` 和 Studio UI 的本地应用——单独发布：到 [Releases 页](https://github.com/glenhsu/0-tokens/releases) 下载对应平台引擎（macOS 用 `0-Tokens-engine-mac.zip`、Windows 用 `0-Tokens-Portable-win.zip`），macOS 在其中执行 `bash install_mac.sh`（Windows 解压后运行 `0-Tokens.exe`）。
3. 要么挂载 MCP server（macOS 用 `references/mcp-config-mac.yaml`、Windows 用 `references/mcp-config.yaml`），要么直接用 CLI：`bash scripts/run_0tokens.sh --list`。
4. macOS 上给终端 / agent 授予**辅助使用**和**屏幕录制**权限。Windows 无需特殊权限。
5. **自检**：运行 `bash scripts/run_0tokens.sh --list`（Windows：`.\scripts\run_0tokens.ps1 -List`）——预期输出 `{"workflows": ...}` JSON。若报错，按脚本提示设置 `ZERO_TOKENS_DIR`（引擎目录，两平台通用）或 `ZERO_TOKENS_EXE`（Windows 引擎 EXE）。

> 引擎层疑难排解（pynput 守卫、模板遮蔽、安装器嵌套、重装迁移）：[references/troubleshooting.md](references/troubleshooting.md)。

### 原则

- **天生零 token**——重放用本地 OpenCV 匹配，从不用视觉 LLM。
- **确定性**——同样的工作流加同样的变量产生同样的结果；执行路径上没有模型采样。
- **受治理的 AI 编辑**——每个工作流带 `ai_edit_policy`（`human_only` / `ai_safe_patch` / `ai_full_edit`）；每次 AI 改动自动快照、靠重跑验证、一键可回滚。
- **人的数据归人**——你的录制和存档工作流是用户数据，绝不是包内容。
- **信任边界**——工作流会在真实桌面上点击和输入。只执行可信来源的工作流 JSON；把它当脚本对待。

## 繁體中文

**0-tokens 讓 AI agent 透過確定性的、零 LLM token 的視覺工作流，驅動 macOS 和 Windows 上的任何桌面應用。** 錄製一次 GUI 序列（F9）——點選、輸入、以及基於 OpenCV 同心 ROI 模板匹配的 IF/ELSE/WHILE/LOOP 邏輯——然後只覆蓋變數即可無限重放。agent 編排*執行哪個工作流*、*用什麼輸入*，但從不花視覺或瀏覽器 token 去*看螢幕*：本地 OpenCV 匹配取代了眼睛，所以一個 30 步的桌面任務花費 0 個 LLM token 而不是幾千個。精確地說：**重播**本身花費 0 個視覺 token；編排與除錯仍消耗一般 token。工作流透過 MCP（list / run / patch / rollback）暴露並配有 CLI 後備，執行期快捷鍵對映（Cmd↔Ctrl、Spotlight↔Launchy）讓一份錄製跨作業系統可移植。

### 核心機制

視覺 LLM agent 每一步都要「看」螢幕——昂貴、緩慢、且不確定。0-tokens 把眼睛整個從迴路裡拿掉：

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

> 相關專案：[guiops](https://github.com/glenhsu/guiops)——視覺 LLM 路線的對照，AI 用「眼睛」操作 GUI。兩者構成 GUI 自動化光譜的兩端：人教一次零視覺重播（0-tokens）與看螢幕即動（guiops）。

### 目前的工作流（這份清單會長大）

本倉庫附帶一個實測範例：[`examples/example_winr_notepad_type.json`](examples/example_winr_notepad_type.json)——純鍵盤、免模板（Win+R → 記事本 → 輸入變數文字），拿來就能跑。作者環境錄製的重範例（`ChatGPT 查詢`、`Gemini 查詢`、`Claude 查詢`）**不隨包附帶**——內嵌個人螢幕座標。用 `http://127.0.0.1:8765` 的步卡工作室錄你自己的，從 [`references/action-schema.md`](references/action-schema.md) 起步。任何桌面應用都能用同樣方式擷取。

### 平台支援

| 作業系統 | 引擎形態 | 說明 |
|---|---|---|
| macOS | Python 引擎目錄（需 `python3` 3.10+） | 預設安裝於 `~/0-Tokens-Mac-Hermes`——目錄名裡的 `Hermes` 是歷史命名，引擎本身不綁 agent |
| Windows | `0-Tokens.exe` Portable（無需 Python） | 也可經 `ZERO_TOKENS_DIR` 用 Python 引擎目錄執行 |

> 版本相容：skill 層 **v2.1.0** ↔ 引擎 **v2.1.0**（見 [Releases](https://github.com/glenhsu/0-tokens/releases)）。

### 安裝

1. 把本倉庫內容拷進你的 AI agent 的 skills 目錄、命名為 `0-tokens/`（Hermes：`~/.hermes/skills/`、Claude Code：`~/.claude/skills/`、其他 agent 依各自慣例），讓 `SKILL.md` 落在 `<skills-dir>/0-tokens/SKILL.md`。
2. **本倉庫只是 skill 層。** 0-tokens 引擎——提供 `vision_engine.py`、`record_actions.py`、`workflow_mcp_server.py` 和 Studio UI 的本機應用——單獨發布：到 [Releases 頁](https://github.com/glenhsu/0-tokens/releases) 下載對應平台引擎（macOS 用 `0-Tokens-engine-mac.zip`、Windows 用 `0-Tokens-Portable-win.zip`），macOS 在其中執行 `bash install_mac.sh`（Windows 解壓後執行 `0-Tokens.exe`）。
3. 要麼掛載 MCP server（macOS 用 `references/mcp-config-mac.yaml`、Windows 用 `references/mcp-config.yaml`），要麼直接用 CLI：`bash scripts/run_0tokens.sh --list`。
4. macOS 上給終端機 / agent 授予**輔助使用**和**螢幕錄製**權限。Windows 無需特殊權限。
5. **自檢**：執行 `bash scripts/run_0tokens.sh --list`（Windows：`.\scripts\run_0tokens.ps1 -List`）——預期輸出 `{"workflows": ...}` JSON。若報錯，按腳本提示設定 `ZERO_TOKENS_DIR`（引擎目錄，兩平台通用）或 `ZERO_TOKENS_EXE`（Windows 引擎 EXE）。

> 引擎層疑難排解（pynput 守衛、模板遮蔽、安裝器嵌套、重灌遷移）：[references/troubleshooting.md](references/troubleshooting.md)。

### 原則

- **天生零 token**——重播用本地 OpenCV 匹配，從不用視覺 LLM。
- **確定性**——同樣的工作流加同樣的變數產生同樣的結果；執行路徑上沒有模型取樣。
- **受治理的 AI 編輯**——每個工作流帶 `ai_edit_policy`（`human_only` / `ai_safe_patch` / `ai_full_edit`）；每次 AI 改動自動快照、靠重跑驗證、一鍵可回滾。
- **人的資料歸人**——你的錄製和存檔工作流是使用者資料，絕不是包內容。
- **信任邊界**——工作流會在真實桌面上點擊和輸入。只執行可信來源的工作流 JSON；把它當腳本對待。

## License

[MIT](LICENSE) © glenhsu
