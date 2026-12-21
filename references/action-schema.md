# 0 Tokens Workflow Action Schema & Governance Reference

Load this Level-2 reference when authoring or refactoring workflows via `update_workflow_steps` (requires `ai_edit_policy == "ai_full_edit"`), or when tuning step fields via `patch_workflow`.

## 1. Workflow Top-Level JSON Schema

```json
{
  "version": 2,
  "name": "My Workflow",
  "description": "What this workflow does",
  "ai_edit_policy": "human_only",
  "coord_space": "logical",
  "dpi_scale": 2.0,
  "variables": [
    {
      "name": "query",
      "label": "詢問內容",
      "description": "Question to send",
      "default": "Hello",
      "value": "Hello"
    }
  ],
  "actions": []
}
```

- `ai_edit_policy`: `"human_only"` (default) | `"ai_safe_patch"` | `"ai_full_edit"`.
- Variable syntax: `{{var_name}}`. Built-in runtime variables: `{{_clipboard}}` (current Windows clipboard text), `{{_loop_index}}` (1-based counter inside `while_block` / `repeat_block`).

### 1.1 Minimal Runnable Example (zero-template — real, tested)

[`../examples/example_winr_notepad_type.json`](../examples/example_winr_notepad_type.json) is a complete, runnable workflow that needs **no image templates** (no F8 snipping) — pure keyboard + window focus, so it works on any machine as-is:

```json
{
  "version": 2,
  "name": "Example - Win+R Notepad Type",
  "description": "鍵盤流程範例：Win+R 開啟「執行」對話框 → 貼上 notepad → Enter 啟動記事本 → 聚焦視窗 → 輸入變數文字。免模板（不需 F8 剪圖），示範 key_combo／type_text(paste)／window_action focus／變數插值 {{text}}。",
  "ai_edit_policy": "ai_full_edit",
  "coord_space": "logical",
  "dpi_scale": 2,
  "variables": [
    { "name": "text", "label": "輸入文字", "description": "要輸入到記事本的文字", "default": "hello world", "value": "hello world" }
  ],
  "actions": [
    { "type": "key_combo", "key": "r", "modifiers": ["win"] },
    { "type": "wait", "duration_ms": 600 },
    { "type": "type_text", "text": "notepad", "paste": true },
    { "type": "key_combo", "key": "enter" },
    { "type": "wait", "duration_ms": 2000 },
    { "type": "window_action", "mode": "focus", "title_contains": "記事本", "fail_if_missing": false },
    { "type": "type_text", "text": "{{text}}", "paste": true }
  ]
}
```

- `type_text` + `paste: true` reliably enters Unicode/CJK text via clipboard; `{{text}}` inside `type_text.text` is variable interpolation (syntax in Section 1).
- Run it: MCP `run_workflow(name="Example - Win+R Notepad Type", variables={"text": "hello"})`, or CLI `.\scripts\run_0tokens.ps1 -Workflow "Example - Win+R Notepad Type" -Vars @("text=hello")` (Windows) / `bash scripts/run_0tokens.sh --workflow "Example - Win+R Notepad Type" --var "text=hello"` (macOS).

#### Conditional logic (IF/ELSE) in a nutshell

Visual-condition branching uses flat block markers, validated by the engine's control-flow map (full field reference in Section 2):

```json
[
  { "type": "if_block", "cond_type": "image_found", "thumb": "my_button.png", "timeout_sec": 3, "similarity": 0.8 },
    { "type": "type_text", "text": "found {{user_name}}", "paste": true },
  { "type": "else_block" },
    { "type": "set_var", "var_name": "status", "mode": "set", "value": "not found" },
  { "type": "end_block" }
]
```

`thumb` templates are cut from your own screen with **F8**.

## 2. All Supported Step Card Types (19 Types)

### Basic Input & Window Control
| `type` | Key Fields | Notes |
| :--- | :--- | :--- |
| `click` | `button` (`left`/`right`/`double`), `match_mode` (`visual`/`coord`), `x`, `y`, `thumb`, `offset_x`, `offset_y`, `similarity` | Visual-first concentric 1.5x→3x ROI search, falls back to coord. Target offset `(dx, dy)` clicks relative to matched center. |
| `hover` | `match_mode`, `x`, `y`, `thumb`, `offset_x`, `offset_y`, `hold_ms` | Moves cursor onto target without clicking (opens hover menus). |
| `drag_drop` | `button`, `match_mode`, `x`, `y`, `thumb`, `to_x`, `to_y`, `relative` (bool), `dx`, `dy`, `duration_ms` | Smoothly drags from start point/image to absolute `(to_x, to_y)` or relative `(dx, dy)`. |
| `window_action` | `mode` (`focus`/`open_url`/`launch_app`), `title_contains`, `maximize`, `fail_if_missing`, `target` | Focuses visible window by title keyword, opens URL in browser, or launches local app/file. Supports `{{var}}`. |
| `type_text` | `text`, `paste` (bool, default `true`) | Supports `{{var}}` interpolation; `paste: true` reliably pastes Unicode/CJK via clipboard `Ctrl+V`. |
| `key_combo` | `key` (e.g. `enter`, `v`, `space`, `end`, `f5`), `modifiers` (`["ctrl","alt","shift","win"]`) | Keyboard shortcut. |
| `scroll` | `direction` (`down`/`up`), `steps`, `x`, `y` | Mouse wheel scroll at `(x, y)`. |
| `wait` | `duration_ms` | Interruptible fixed sleep (aborts immediately on `F10`). |
| `wait_stable` | `region` (`{x,y,width,height}`), `settle_window_ms`, `timeout_ms` | Waits until screen region stops changing. |

### Smart Visual & Conditional Image Cards
| `type` | Key Fields | Notes |
| :--- | :--- | :--- |
| `if_image` | `thumb`, `condition` (`found`/`not_found`), `timeout_sec`, `similarity`, `scope` (`full`/`region`), `min_x..max_y`, `x`, `y`, `on_match` (`click`/`continue`/`skip_next`/`goto`/`stop_ok`/`stop_error`), `button`, `offset_x`, `offset_y`, `goto_step`, `on_else`, `else_goto_step` | Single-card visual condition or click-if-present with branching. Uses 1.5x→3x fast concentric search when `(x, y)` is present. |
| `smart_find_click` | `thumb`, `alt_templates`, `scroll_mode` (`end_key`/`wheel`), `wait_before_sec`, `check_interval_sec`, `max_end_presses`, `scroll_steps`, `max_down_scrolls`, `max_up_scrolls`, `min_x`, `max_x`, `focus_x`, `focus_y`, `scroll_x`, `scroll_y`, `similarity`, `offset_x`, `offset_y`, `verify_clipboard` | Tracks long streaming pages (`End` key every N sec up to 50x, or bidirectional wheel) within a vertical ROI strip and optionally verifies clipboard changed. |

### Structured Logic & Loops (Nestable; Enforced by `_build_control_flow_map`)
| `type` | Key Fields | Notes |
| :--- | :--- | :--- |
| `if_block` | `cond_type` (`image_found`/`image_not_found`/`clipboard`/`var_compare`), plus condition fields below | Must close with a matching `end_block`. |
| `elif_block` | Same as `if_block` | Optional; must appear inside `if_block` before `else_block`. |
| `else_block` | *(marker)* | Optional; must appear inside `if_block` once before `end_block`. |
| `while_block` | Same condition fields as `if_block`, plus `max_iterations` (default `50`) | Loops while condition is True; sets `{{_loop_index}}`. Must close with `end_block`. |
| `repeat_block` | `times` (int or `{{var}}`), `counter_var` (e.g. `"i"`) | Fixed-count loop; sets `{{counter_var}}` and `{{_loop_index}}`. Must close with `end_block`. |
| `end_block` | *(marker)* | Closes the nearest open `if_block`, `while_block`, or `repeat_block`. |
| `loop_control` | `action` (`break`/`continue`) | Must be placed inside `while_block` or `repeat_block`. |
| `set_var` | `var_name`, `mode` (`set`/`add`/`from_clipboard`), `value` | Sets variable, increments/decrements number, or captures Windows clipboard into variable. |

#### Condition Fields for `if_block` / `elif_block` / `while_block`
- When `cond_type` is `"image_found"` or `"image_not_found"`:
  `thumb`, `timeout_sec`, `similarity`, `scope` (`"full"` | `"region"`), `min_x..max_y`, optional `x`/`y` (enables 1.5x concentric fast search), optional `click_if_found` (bool), `button`, `offset_x`, `offset_y`.
- When `cond_type` is `"clipboard"`:
  `op` (`contains`/`not_contains`/`==`/`!=`/`is_empty`/`not_empty`), `right` (supports `{{var}}`).
- When `cond_type` is `"var_compare"`:
  `left` (supports `{{var}}` and `{{_clipboard}}`), `op` (`==`/`!=`/`contains`/`not_contains`/`>`/`>=`/`<`/`<=`/`is_empty`/`not_empty`), `right`.

## 3. `patch_workflow` Whitelisted Fields (`ai_safe_patch`)
Allowed numeric keys (with server-enforced safe bounds):
`delay_ms`, `duration_ms`, `wait_before_sec`, `timeout_sec`, `timeout_ms`, `settle_window_ms`, `check_interval_sec`, `max_end_presses`, `max_down_scrolls`, `max_up_scrolls`, `scroll_steps`, `scroll_pause_sec`, `similarity` (`0.62..0.95`), `x`, `y`, `min_x`, `max_x`, `min_y`, `max_y`, `focus_x`, `focus_y`, `scroll_x`, `scroll_y`, `offset_x`, `offset_y`, `hold_ms`, `to_x`, `to_y`, `dx`, `dy`, plus `add_alt_template` (appends backup template filename without removing primary `thumb`).

## 4. MCP Tools Summary
- `list_workflows()`: returns all saved workflows, variable schemas, and `ai_edit_policy`.
- `get_workflow(name)`: returns workflow metadata, `ai_edit_policy`, `version_count`, variables, and step list.
- `run_workflow(name, variables)`: runs workflow 0-Token locally; returns `{ok, duration_sec, steps_executed, output, error, error_screenshot}`.
- `patch_workflow(name, step_index, changes, reason)`: whitelisted parameter tuning (`ai_safe_patch` or `ai_full_edit`).
- `update_workflow_steps(name, actions, variables?, reason)`: full logic/step update with structural validation (`ai_full_edit` only).
- `list_workflow_versions(name)`: lists `.history/` snapshots and pinned Golden version.
- `rollback_workflow(name, version_id)`: restores `"latest"`, `"pinned"`, or a specific snapshot ID.
