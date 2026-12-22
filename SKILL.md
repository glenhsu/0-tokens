---
name: 0-tokens
description: >-
  Use this skill when the user asks to run, inspect, troubleshoot, optimize, or
  author local 0-Token desktop GUI automation workflows on macOS or Windows
  (saved_workflows/*.json such as ChatGPT 查詢, Gemini 查詢, Claude 查詢, or custom
  app workflows with OpenCV visual matching, IF/ELSE/WHILE/LOOP logic, F9 recording,
  and F8 screen snipping) without spending LLM vision/browser tokens.
version: 2.1.0
platforms:
  - macos
  - windows
metadata:
  hermes:
    category: automation
    tags: [desktop-automation, rpa, 0-token, macos, windows, opencv, workflows, mcp]
    requires_toolsets:
      - terminal
---

# 0 Tokens — Cross-Platform Desktop Automation Skill (macOS & Windows)

Execute deterministic, local desktop GUI workflows on **macOS (Apple Silicon / Intel, Retina-aware)** and **Windows** with **0 vision/browser LLM tokens** using OpenCV concentric 1.5x→3x ROI matching + 2-stage full-screen fast search.

## When to Use
- User asks to run a saved desktop workflow (e.g., querying ChatGPT / Gemini / Claude or automating any desktop app) by name and variable values.
- User asks to list available saved workflows, inspect variables/steps, or open the visual step-card studio (`http://127.0.0.1:8765`).
- User asks to diagnose a failed workflow run (check `recordings/last_error.png` and logs) or author/refactor complex `IF / ELSE / WHILE / LOOP` workflow logic when permitted.
- **Do NOT use** for pure web API / curl / headless file tasks that do not require desktop GUI interaction.

## Trust Boundary
Workflow JSONs drive a real desktop — they can click anywhere and type anything. **Only execute workflows from trusted sources**: treat `saved_workflows/*.json` like scripts, and never run one whose provenance you cannot verify.

## Execution Channels (Prefer MCP When Configured)

1. **MCP Server (`0-tokens`, recommended)**: mount it in your agent's MCP config (see `references/mcp-config-mac.yaml` for macOS or `references/mcp-config.yaml` for Windows; e.g. Hermes: `~/.hermes/config.yaml`, Claude Desktop: `claude_desktop_config.json`).
   - Discovery & Execution: `list_workflows`, `get_workflow`, `run_workflow`
   - Governed Maintenance: `patch_workflow`, `update_workflow_steps`
   - Version Control: `list_workflow_versions`, `rollback_workflow`
2. **CLI Fallback (`terminal` toolset)**:
   - **macOS**:
     ```bash
     bash scripts/run_0tokens.sh --list
     bash scripts/run_0tokens.sh --workflow "Gemini 查詢" --var "query=今天台北天氣"
     ```
   - **Windows**:
     ```powershell
     .\scripts\run_0tokens.ps1 -List
     .\scripts\run_0tokens.ps1 -Workflow "Gemini 查詢" -Vars @("query=今天台北天氣")
     ```
3. **Fixed Coordinate Converter (`scripts/coord_convert.py`)**:
   - **Single Source of Truth**: all coordinates are grounded to `scripts/coord_profile.json` (generate draft via `--scan`, never guess DPI at runtime); all external measurements (OCR, `scripts/check_templates.py`, manual debugging) MUST convert through `coord_convert.py`.
   - 4-way CLI (`--json`, `--profile <path>`): `px2logical`, `logical2px`, `logical2physical`, `physical2logical`; Preflight gate: `--check-workflow <workflow.json>` (exit `0` on match, `2` + diff JSON & conversion preview on mismatch).
   - Grounding & calibration: `--verify X Y [X Y ...]` writes crosshair `verify.png`; `--calibrate X Y [--actual AX AY] --fix` persists drift to `origin_correction`.
   ```bash
   python scripts/coord_convert.py logical2physical 960 540 --json
   python scripts/coord_convert.py --check-workflow examples/example_winr_notepad_type.json
   ```

## Coordinate System & Known Coordinates (Profile Single Source of Truth)
- **單一事實源（Single Source of Truth）**：所有座標換算一律以 [`scripts/coord_profile.json`](scripts/coord_profile.json)（目前 `profile v1`，4K 3840×2160 / 邏輯 1920×1080 / `dpi_scale: 2.0`）為唯一依據；外部測量、模板體檢（`scripts/check_templates.py`）與除錯點位皆須經 `scripts/coord_convert.py` 轉換，禁止手算 DPI 或動態猜測。
- **已知參考座標清單**（座標空間皆為 `coord_space: "logical"`，對應 `profile v1`）：
  - Gemini 輸入框：`(929, 576)` — `logical` / `profile v1`
  - Gemini 複製鈕：`(760, 890)` — `logical` / `profile v1`
  - 降級鏈中心點：`(960, 540)` — `logical` / `profile v1`

## Cross-Platform Automatic Shortcut Mapping (macOS ⇄ Windows)

The engine automatically translates common shortcuts at runtime so workflows stay portable across OSes:
- **Paste text (`type_text`, `paste: true`)**: uses `pbcopy` + **`Cmd + V`** on macOS (`Ctrl + V` on Windows).
- **Editing / Browser shortcuts**: `Ctrl + A/C/V/X/Z/Y/S/F/L/T/W/N/R/P` ↔ **`Cmd + ...`** automatically.
- **App launcher**: `Alt + Space` (Windows Launchy) → **`Cmd + Space`** (macOS Spotlight / Raycast).
- **Quit app**: `Alt + F4` ↔ **`Cmd + Q`**.
- **Scroll to bottom (`smart_find_click` / `End` key)**: `End` → **`Cmd + Down`**, `Home` → **`Cmd + Up`** on macOS.
- **Window control (`window_action`)**: uses AppleScript (`System Events` + `open -a` / `open URL`) on macOS and Win32 on Windows.
- **Safe deletion**: uses Finder Trash on macOS and Recycle Bin on Windows (never permanent delete).

## Procedure

### 1. Normal Execution (Variables ONLY)
1. Call `list_workflows` (or `run_0tokens.sh --list`) to confirm the workflow name, required `variables`, and `ai_edit_policy`.
2. Execute by overriding **variables only**:
   - MCP: `run_workflow(name="Gemini 查詢", variables={"query": "..."})`
   - macOS CLI: `bash scripts/run_0tokens.sh --workflow "Gemini 查詢" --var "query=..."`
3. Parse the structured JSON result (`ok`, `duration_sec`, `steps_executed`, `output`, `error`, `error_screenshot`).
4. **Never modify `saved_workflows/*.json`** when execution succeeds (`ok: true`) and no edit was requested.

### 2. Handling Failures & Complex Logic Maintenance (Policy-Governed)
> **Philosophy**: By default, workflows are edited by the human in the visual Studio UI (`human_only`). However, complex conditional & loop workflows (`IF / ELSE IF / ELSE / WHILE / LOOP / END / if_image / set_var`) represent the highest leverage of this skill—recommend that users unlock AI edit permission on complex workflows while relying on built-in version snapshots & one-click rollback.

Before modifying any workflow, ALWAYS check its `ai_edit_policy` via `get_workflow`:
- **`human_only` (`🔒 僅限人工修改`, default)**:
  - **Do NOT edit the workflow JSON.**
  - Inspect `error`, logs, and `recordings/last_error.png`, then report the root cause and concrete suggested fix to the user. Remind them they can switch the permission dropdown in the Studio UI if they want AI to apply and verify the fix directly.
- **`ai_safe_patch` (`🛠️ 允許 AI 異常微調參數`)**:
  - Allowed ONLY on failure (`ok: false`). Call `patch_workflow(name, step_index, changes, reason)` to tune whitelisted timing/similarity/offset/ROI/`add_alt_template` fields (auto-snapshots before writing).
- **`ai_full_edit` (`🤖 全面開放 AI 編寫邏輯與維護`)**:
  - Load `references/action-schema.md` for the full JSON schema of all 19 step card types.
  - Call `update_workflow_steps(name, actions, variables, reason)` to author or refactor steps and nested `IF / ELSE / WHILE / LOOP` blocks (enforces structural validation + auto-snapshot).

### 3. Mandatory Verification & Rollback
1. **Never overwrite `saved_workflows/*.json` directly with raw file edits**—always use `patch_workflow` or `update_workflow_steps` so `.history/` snapshots stay intact.
2. Immediately re-run `run_workflow` after any AI modification to verify the fix.
3. If the fix fails or regresses, **immediately call `rollback_workflow(name, version_id="latest")`** (or `"pinned"` for the user's Golden stable version) and report the failure cleanly.

## macOS Pitfalls & First-Time Permissions
- **Required macOS Permissions**: On macOS, grant **Accessibility** (輔助使用) and **Screen Recording** (螢幕錄製) in `System Settings → Privacy & Security` to the terminal or app that runs your agent (or the engine's `.venv` Python binary). Without these, mouse clicks or screenshots will silently fail.
- **MacBook Function Keys**: On MacBooks where F8/F9/F10 trigger media controls, hold `Fn + F8/F9/F10` (or enable *"Use F1, F2, etc. keys as standard function keys"* in Keyboard Settings).
- **Retina / HiDPI Scaling**: Coordinates are grounded to `scripts/coord_profile.json` (`coord_space: "logical"`, see Coordinate System section above); convert all external measurements via `scripts/coord_convert.py`. If UI chrome/fonts differ across OSes, re-snip the icon using **`✂️ 框選截圖`** (`F8`).
- **Emergency Brake**: Press **`F10`** (or click **`⏹ 停止`** in the Studio UI) at any time to abort replay immediately.
- **Engine-level troubleshooting**: `pynput Key.insert` guards, template resolution/shadowing order, installer nesting behaviour, and reinstall/migration are engine-maintainer knowledge — see `references/troubleshooting.md`.

## Verification
- A run is verified when `run_workflow` / CLI `--json` returns `"ok": true` and expected `"output"`.
- Any AI edit via `patch_workflow` or `update_workflow_steps` is verified ONLY after a subsequent `run_workflow` returns `"ok": true`; otherwise roll back via `rollback_workflow`.
