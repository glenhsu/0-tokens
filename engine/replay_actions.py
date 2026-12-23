"""Pure-Python 0-Token desktop workflow replayer (zero Java dependency).

Supports:
- Visual-first concentric ROI matching (1.5x -> 3x -> full screen)
- Vertical-strip smart_find_click (End-key every N seconds or bidirectional wheel)
- Workflow variables {{var}} interpolation + CLI --var KEY=VALUE
- Structured JSON output (--json) for AI Agents and scripts
- Direct lookup by workflow name in saved_workflows/ or explicit JSON path
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from pynput import keyboard as pynput_keyboard

BASE_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
RECORDINGS_DIR = BASE_DIR / "recordings"
SAVED_WORKFLOWS_DIR = BASE_DIR / "saved_workflows"
TEMPLATES_DIR = BASE_DIR / "templates"

sys.path.insert(0, str(BASE_DIR))
from vision_engine import (  # noqa: E402
    IS_MAC,
    IS_WIN,
    PurePythonVisionEngine,
    get_clipboard_text,
    get_paste_modifier,
    set_clipboard_text,
    template_has_features,
    translate_shortcut_for_os,
)

VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_\u4e00-\u9fff]+)\s*\}\}")


def _interruptible_sleep(seconds: float, abort_event: threading.Event | None) -> bool:
    """Sleep up to `seconds`, waking early if abort_event is set. Returns True if aborted."""
    if seconds <= 0:
        return bool(abort_event and abort_event.is_set())
    if abort_event is None:
        time.sleep(seconds)
        return False
    return bool(abort_event.wait(timeout=seconds))


def _make_drift_click(
    _orig_click: Callable[..., Any],
    guard: Any,
    drift_mode: str,
    log: Callable[[str], None],
    retry_policy: Any = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> Callable[..., Any]:
    def _drift_click(x, y, button="left", screen=0):
        x = int(x)
        y = int(y)
        anchor = guard._armed[2] if guard._armed is not None else None
        stable, detail = guard.verify(x, y)
        if not stable:
            if drift_mode == "block":
                log(f"[DRIFT] ⛔ 已擋下（block 模式）：{detail}")
                import drift_check

                policy = retry_policy if retry_policy is not None else drift_check.DriftRetryPolicy()
                sleep = time.sleep if sleep_fn is None else sleep_fn
                attempt = 0
                while policy.should_retry(attempt):
                    sleep(policy.next_wait(attempt))
                    current = drift_check.region_signature(x, y, guard.radius)
                    if not drift_check.signatures_differ(anchor, current):
                        stable = True
                        break
                    attempt += 1
                if not stable:
                    log(f"[DRIFT] ⛔ 自癒失敗（{policy.max_retries} 輪），跳過該 click")
            else:
                log(f"  [DRIFT] ⚠️ {detail}（觀察模式，照常執行）")

        guard.arm(x, y)
        if not stable and drift_mode == "block":
            return None
        return _orig_click(x, y, button=button, screen=screen)

    return _drift_click


class _ReplayHUD:
    """Lightweight click-through top-center pill banner showing replay progress & F10 abort hint."""

    def __init__(self, wf_name: str, total_steps: int, mon: dict[str, Any]) -> None:
        self.wf_name = wf_name
        self.total_steps = total_steps
        self.mon = mon
        self._lock = threading.Lock()
        self._step_text = f"執行中 [{wf_name}] — 按 F10 緊急停止"
        self._bg = "#15803d"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def set_step(self, idx: int, label: str = "") -> None:
        short = (label[:16] + "…") if len(label) > 16 else label
        suffix = f" {short}" if short else ""
        with self._lock:
            self._step_text = f"執行中 [{self.wf_name}] #{idx}/{self.total_steps}{suffix} — 按 F10 緊急停止"

    def set_aborted(self) -> None:
        with self._lock:
            self._bg = "#dc2626"
            self._step_text = "已按 F10 緊急中止！"

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        try:
            import tkinter as tk

            scale = float(self.mon.get("dpi_scale", 1.0) or 1.0)
            ui_scale = 1.0 if IS_MAC else scale
            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            try:
                root.attributes("-alpha", 0.72)
            except Exception:
                pass

            font_sz = max(9, int(round(9.5 * ui_scale)))
            pad_x = max(10, int(round(12 * ui_scale)))
            pad_y = max(4, int(round(5 * ui_scale)))

            frame = tk.Frame(root, bg=self._bg, highlightthickness=0)
            frame.pack(fill="both", expand=True)
            dot = tk.Label(frame, text="▶", font=("Helvetica" if IS_MAC else "Segoe UI", font_sz, "bold"), fg="#bbf7d0", bg=self._bg)
            dot.pack(side="left", padx=(pad_x, int(round(5 * ui_scale))), pady=pad_y)
            lbl = tk.Label(frame, text=self._step_text, font=("PingFang TC" if IS_MAC else "Microsoft JhengHei UI", font_sz, "bold"), fg="#ffffff", bg=self._bg)
            lbl.pack(side="left", padx=(0, pad_x), pady=pad_y)
            root.update_idletasks()

            hwnd = 0
            if IS_WIN:
                try:
                    hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
                    style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
                    ctypes.windll.user32.SetWindowLongW(hwnd, -20, style | 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080)
                except Exception:
                    pass

            last_txt = [""]

            def _recenter() -> None:
                root.update_idletasks()
                w = root.winfo_reqwidth()
                h = root.winfo_reqheight()
                scr_w = self.mon.get("logical_width", root.winfo_screenwidth()) if IS_MAC else self.mon.get("physical_width", root.winfo_screenwidth())
                px = int(self.mon.get("left", 0) + (scr_w - w) // 2)
                py = int(self.mon.get("top", 0) + (32 if IS_MAC else round(8 * ui_scale)))
                root.geometry(f"{w}x{h}+{px}+{py}")
                root.update()
                if IS_WIN and hwnd:
                    try:
                        ctypes.windll.user32.SetWindowPos(hwnd, -1, px, py, w, h, 0x0010 | 0x0040)
                        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, h, h)
                        if rgn:
                            ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True)
                    except Exception:
                        pass

            _recenter()

            def _poll() -> None:
                if self._stop.is_set():
                    try:
                        root.destroy()
                    except Exception:
                        pass
                    return
                with self._lock:
                    txt, bg = self._step_text, self._bg
                frame.configure(bg=bg)
                dot.configure(bg=bg)
                lbl.configure(bg=bg, text=txt)
                if txt != last_txt[0]:
                    last_txt[0] = txt
                    _recenter()
                root.after(120, _poll)

            root.after(120, _poll)
            root.mainloop()
        except Exception:
            pass


def interpolate_text(template: str, variables: dict[str, str]) -> str:
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return variables.get(key, match.group(0))

    return VAR_PATTERN.sub(_replace, template)


def build_variable_map(
    payload: dict[str, Any],
    overrides: dict[str, str] | None = None,
    interactive: bool = False,
) -> dict[str, str]:
    resolved: dict[str, str] = {}
    overrides = overrides or {}
    for var_def in payload.get("variables") or []:
        name = str(var_def.get("name", "")).strip()
        if not name:
            continue
        default_val = str(var_def.get("value", var_def.get("default", "")))
        if name in overrides:
            resolved[name] = overrides[name]
        elif interactive and sys.stdin.isatty():
            label = var_def.get("label") or name
            prompt = f"請輸入變數 [{label}] (預設: {default_val}): "
            entered = input(prompt).strip()
            resolved[name] = entered if entered else default_val
        else:
            resolved[name] = default_val
    for k, v in overrides.items():
        resolved[k] = v
    return resolved


def resolve_workflow_path(target: str | Path | None) -> Path:
    """Resolve a workflow by explicit path, saved_workflows filename/name, or latest.json."""
    if target is None:
        latest = RECORDINGS_DIR / "latest.json"
        if not latest.exists():
            raise FileNotFoundError("找不到最新錄製檔 latest.json")
        return Path(json.loads(latest.read_text(encoding="utf-8"))["actions_file"])

    p = Path(target)
    if p.is_file():
        return p

    raw = str(target).strip()
    if SAVED_WORKFLOWS_DIR.exists():
        # Exact filename match
        for cand_name in (raw, f"{raw}.json", raw.replace(" ", "_") + ".json"):
            cand = SAVED_WORKFLOWS_DIR / cand_name
            if cand.is_file():
                return cand
        # Match by JSON "name" field (case-insensitive)
        raw_lower = raw.lower()
        for f in sorted(SAVED_WORKFLOWS_DIR.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if str(data.get("name", "")).strip().lower() == raw_lower or f.stem.lower() == raw_lower:
                    return f
            except Exception:
                continue

    raise FileNotFoundError(f"找不到工作流檔案或名稱：{target}")


def resolve_single_template(ref: str | None, source_session: str = "") -> Path | None:
    if not ref:
        return None
    p = Path(ref)
    if p.is_file():
        return p
    name = p.name
    # 1. Portable top-level templates/ folder
    top_cand = TEMPLATES_DIR / name
    if top_cand.is_file():
        return top_cand
    # 2. Specific recording session templates/
    if source_session:
        cand = RECORDINGS_DIR / source_session / "templates" / name
        if cand.is_file():
            return cand
    # 3. Any recording session templates/
    if RECORDINGS_DIR.exists():
        for d in sorted(RECORDINGS_DIR.glob("session_*"), reverse=True):
            cand = d / "templates" / name
            if cand.is_file():
                return cand
    return None


def resolve_action_templates(act: dict[str, Any], source_session: str = "") -> list[Path]:
    refs: list[str] = []
    if act.get("template_path"):
        refs.append(str(act["template_path"]))
    if act.get("thumb"):
        refs.append(str(act["thumb"]))
    for alt in act.get("alt_templates") or []:
        if alt:
            refs.append(str(alt))

    seen: set[Path] = set()
    resolved: list[Path] = []
    for r in refs:
        p = resolve_single_template(r, source_session=source_session)
        if p and p not in seen:
            seen.add(p)
            resolved.append(p)
    return resolved


def _execute_smart_find_click(
    engine: PurePythonVisionEngine,
    act: dict[str, Any],
    idx: int,
    scale_x: float,
    scale_y: float,
    default_similarity: float,
    source_session: str,
    log: Callable[[str], None],
) -> bool:
    wait_before = float(act.get("wait_before_sec", 0) or 0)
    if wait_before > 0:
        log(f"  [#{idx}] 捲動找圖前先等待 {wait_before:.1f} 秒...")
        time.sleep(wait_before)

    raw_templates = resolve_action_templates(act, source_session=source_session)
    valid_templates = [tp for tp in raw_templates if template_has_features(tp)]

    if not valid_templates:
        log(f"  [#{idx}] ⚠️ 找不到有效範本圖，改用座標點擊")
        lx = int(round(act.get("x", 716) / scale_x))
        ly = int(round(act.get("y", 800) / scale_y))
        engine.click(lx, ly, button=act.get("button", "left"), screen=int(act.get("screen", 0)))
        return True

    sim = float(act.get("similarity", max(default_similarity, 0.78)))
    min_x = int(act.get("min_x", 420))
    max_x = int(act.get("max_x", 1880))
    min_y = int(act.get("min_y", 110))
    max_y = int(act.get("max_y", 960))
    scroll_mode = str(act.get("scroll_mode", "end_key"))
    check_interval_sec = float(act.get("check_interval_sec", 5.0))
    max_end_presses = max(1, int(act.get("max_end_presses", 50)))
    focus_x = int(round(act.get("focus_x", 540) / scale_x))
    focus_y = int(round(act.get("focus_y", 420) / scale_y))
    scroll_x = int(round(act.get("scroll_x", 920) / scale_x))
    scroll_y = int(round(act.get("scroll_y", 540) / scale_y))
    scroll_steps = max(1, int(act.get("scroll_steps", 10)))
    max_down = max(0, int(act.get("max_down_scrolls", 12)))
    max_up = max(0, int(act.get("max_up_scrolls", 15)))
    scroll_pause = float(act.get("scroll_pause_sec", 0.35))
    btn = act.get("button", "left")
    screen_idx = int(act.get("screen", 0))
    verify_clip = bool(act.get("verify_clipboard", False))

    # Vertical-strip ROI: fast (~10ms) and physically excludes sidebar & code-block copy buttons!
    search_strip = {
        "x": max(0, min_x),
        "y": max(0, min_y),
        "width": max(40, max_x - min_x),
        "height": max(40, max_y - min_y),
    }

    def try_find() -> tuple[int, int, float, str] | None:
        for tp in valid_templates:
            hit = engine.find_image(
                template_path=tp,
                similarity=sim,
                region=search_strip,
                screen=screen_idx,
                scale_x=scale_x,
                scale_y=scale_y,
            )
            if hit.get("found"):
                return int(hit["cx"]), int(hit["cy"]), float(hit["score"]), tp.name
        return None

    # 1. Check current viewport first
    found = try_find()
    if found:
        log(f"  [#{idx}] 目前畫面直接找到 {found[3]} @ ({found[0]}, {found[1]}) score={found[2]:.2f}")

    # 2A. End-key tracking mode
    if not found and scroll_mode == "end_key":
        log(
            f"  [#{idx}] 啟動 End 鍵追蹤模式：每 {check_interval_sec:.1f} 秒按一次 End"
            f"（最多 {max_end_presses} 次，ROI X={min_x}..{max_x}）..."
        )
        engine.click(focus_x, focus_y, button="left", screen=screen_idx)
        time.sleep(0.2)
        for attempt in range(1, max_end_presses + 1):
            engine.key_combo("end")
            engine.scroll("down", steps=scroll_steps, lx=scroll_x, ly=scroll_y, screen=screen_idx)
            time.sleep(0.35)
            found = try_find()
            if found:
                log(
                    f"  [#{idx}] 第 {attempt} 次按 End 找到 {found[3]} "
                    f"@ ({found[0]}, {found[1]}) score={found[2]:.2f}"
                )
                break
            if attempt < max_end_presses:
                log(
                    f"  [#{idx}] 第 {attempt}/{max_end_presses} 次按 End 尚未看到目標，"
                    f"等待 {check_interval_sec:.1f} 秒..."
                )
                time.sleep(check_interval_sec)

    # 2B. Wheel down mode
    elif not found and max_down > 0:
        prev_digest = engine.region_digest(search_strip, screen=screen_idx)
        unchanged = 0
        for round_idx in range(1, max_down + 1):
            engine.scroll("down", steps=scroll_steps, lx=scroll_x, ly=scroll_y, screen=screen_idx)
            time.sleep(scroll_pause)
            found = try_find()
            if found:
                log(
                    f"  [#{idx}] 往下第 {round_idx} 次捲動({scroll_steps}格)找到 {found[3]} "
                    f"@ ({found[0]}, {found[1]}) score={found[2]:.2f}"
                )
                break
            cur_digest = engine.region_digest(search_strip, screen=screen_idx)
            if cur_digest == prev_digest:
                unchanged += 1
                if unchanged >= 2:
                    log(f"  [#{idx}] 往下捲動第 {round_idx} 次已觸底")
                    break
            else:
                unchanged = 0
                prev_digest = cur_digest

    # 3. Fallback: scroll UP
    if not found and max_up > 0:
        log(f"  [#{idx}] 往下找不到圖，自動反轉改為往上捲動搜尋...")
        prev_digest = engine.region_digest(search_strip, screen=screen_idx)
        unchanged = 0
        for round_idx in range(1, max_up + 1):
            engine.scroll("up", steps=scroll_steps, lx=scroll_x, ly=scroll_y, screen=screen_idx)
            time.sleep(scroll_pause)
            found = try_find()
            if found:
                log(
                    f"  [#{idx}] 往上第 {round_idx} 次捲動({scroll_steps}格)找到 {found[3]} "
                    f"@ ({found[0]}, {found[1]}) score={found[2]:.2f}"
                )
                break
            cur_digest = engine.region_digest(search_strip, screen=screen_idx)
            if cur_digest == prev_digest:
                unchanged += 1
                if unchanged >= 2:
                    log(f"  [#{idx}] 往上捲動第 {round_idx} 次已觸頂")
                    break
            else:
                unchanged = 0
                prev_digest = cur_digest

    if not found:
        if act.get("fallback_coord") and "x" in act and "y" in act:
            lx = int(round(act["x"] / scale_x))
            ly = int(round(act["y"] / scale_y))
            log(f"  [#{idx}] ⚠️ 雙向皆未找到圖，退回座標 ({lx}, {ly})")
            found = (lx, ly, 0.0, "coord_fallback")
        else:
            log(f"  [#{idx}] ❌ 未找到目標圖，安全跳過點擊")
            return False

    cx, cy, _, _ = found
    off_x = int(act.get("offset_x", 0) or 0)
    off_y = int(act.get("offset_y", 0) or 0)
    tx, ty = cx + off_x, cy + off_y
    before_clip = get_clipboard_text() if verify_clip else ""
    engine.click(tx, ty, button=btn, screen=screen_idx)

    if verify_clip:
        time.sleep(0.5)
        after_clip = get_clipboard_text()
        if after_clip and after_clip != before_clip:
            preview = after_clip.replace("\n", " ").replace("\r", "")[:70]
            log(f"  [#{idx}] ✅ 剪貼簿驗證成功！已複製 {len(after_clip)} 字：{preview!r}")
            return True
        time.sleep(0.35)
        engine.click(tx, ty, button=btn, screen=screen_idx)
        time.sleep(0.5)
        after_clip = get_clipboard_text()
        if after_clip and after_clip != before_clip:
            preview = after_clip.replace("\n", " ").replace("\r", "")[:70]
            log(f"  [#{idx}] ✅ 重試後剪貼簿驗證成功！已複製 {len(after_clip)} 字：{preview!r}")
            return True
        log(f"  [#{idx}] ⚠️ 已點擊 ({tx}, {ty})，但剪貼簿內容未變動（長度 {len(after_clip)}）")
        return False
    return True


def _execute_if_image(
    engine: PurePythonVisionEngine,
    act: dict[str, Any],
    idx: int,
    pc: int,
    total_steps: int,
    scale_x: float,
    scale_y: float,
    dpi_scale: float,
    default_similarity: float,
    source_session: str,
    log: Callable[[str], None],
) -> tuple[int, bool, bool]:
    """Check whether a template image is present/absent and execute the chosen branch.

    Returns (next_pc, stop_workflow, step_ok).
    """
    raw_templates = resolve_action_templates(act, source_session=source_session)
    valid_templates = [tp for tp in raw_templates if template_has_features(tp)] or raw_templates

    condition = str(act.get("condition", "found"))
    timeout_sec = max(0.0, float(act.get("timeout_sec", 3.0) or 0.0))
    sim = float(act.get("similarity", max(default_similarity, 0.78)))
    screen_idx = int(act.get("screen", 0))
    btn = str(act.get("button", "left"))
    on_match = str(act.get("on_match", "click"))
    on_else = str(act.get("on_else", "continue"))

    region: dict[str, int] | None = None
    if str(act.get("scope", "full")) == "region":
        min_x = int(act.get("min_x", 0) or 0)
        max_x = int(act.get("max_x", 1920) or 1920)
        min_y = int(act.get("min_y", 0) or 0)
        max_y = int(act.get("max_y", 1080) or 1080)
        region = {
            "x": max(0, min_x),
            "y": max(0, min_y),
            "width": max(20, max_x - min_x),
            "height": max(20, max_y - min_y),
        }

    if not valid_templates:
        log(f"  [#{idx}] ⚠️ 圖片判斷尚未設定有效的範本圖片，判定為找不到")
        best_hit: dict[str, Any] = {"found": False, "score": 0.0, "tpl_name": ""}
        matched = condition == "not_found"
    else:
        scale_candidates: list[tuple[float, float]] = [(scale_x, scale_y)]
        if abs(dpi_scale - 1.0) >= 0.05 and abs(scale_x - 1.0) < 0.05:
            scale_candidates.append((scale_x * dpi_scale, scale_y * dpi_scale))

        has_expected = region is None and act.get("x") is not None and act.get("y") is not None
        exp_x = int(round(float(act["x"]) / scale_x)) if has_expected else 0
        exp_y = int(round(float(act["y"]) / scale_y)) if has_expected else 0

        def check_once() -> dict[str, Any]:
            best: dict[str, Any] = {"found": False, "score": -1.0, "tpl_name": valid_templates[0].name}
            for tp in valid_templates:
                for sx, sy in scale_candidates:
                    if has_expected:
                        hit = engine.find_image_concentric(
                            template_path=tp,
                            expected_x=exp_x,
                            expected_y=exp_y,
                            similarity=sim,
                            screen=screen_idx,
                            scale_x=sx,
                            scale_y=sy,
                            max_drift=0,
                        )
                    else:
                        hit = engine.find_image(
                            template_path=tp,
                            similarity=sim,
                            region=region,
                            screen=screen_idx,
                            scale_x=sx,
                            scale_y=sy,
                        )
                    if float(hit.get("score", 0.0)) > float(best.get("score", -1.0)):
                        best = {**hit, "tpl_name": tp.name}
                    if hit.get("found"):
                        return {**hit, "tpl_name": tp.name}
            return best

        deadline = time.monotonic() + timeout_sec
        matched = False
        best_hit = {"found": False, "score": 0.0, "tpl_name": valid_templates[0].name}
        while True:
            best_hit = check_once()
            is_found = bool(best_hit.get("found"))
            if (condition == "found" and is_found) or (condition == "not_found" and not is_found):
                matched = True
                break
            if time.monotonic() >= deadline:
                matched = False
                break
            time.sleep(0.25)

    cond_text = "看到圖片" if condition == "found" else "沒看到圖片"
    tpl_label = best_hit.get("tpl_name") or str(act.get("thumb") or "未指定")
    score_val = float(best_hit.get("score", 0.0))
    status_icon = "✅ 符合" if matched else "↪️ 不符合"
    pos_info = (
        f" @ ({best_hit['cx']}, {best_hit['cy']})"
        if best_hit.get("found") and "cx" in best_hit
        else ""
    )
    log(
        f"  [#{idx}] 圖片判斷 [{cond_text}: {tpl_label}] -> {status_icon}"
        f"{pos_info} (score={score_val:.2f}, 門檻={sim:.2f})"
    )

    branch = on_match if matched else on_else
    if branch == "click":
        if best_hit.get("found") and "cx" in best_hit and "cy" in best_hit:
            off_x = int(act.get("offset_x", 0) or 0)
            off_y = int(act.get("offset_y", 0) or 0)
            cx, cy = int(best_hit["cx"]) + off_x, int(best_hit["cy"]) + off_y
            engine.click(cx, cy, button=btn, screen=screen_idx)
            off_txt = f" (偏移 {off_x:+d},{off_y:+d})" if (off_x or off_y) else ""
            log(f"  [#{idx}]   └─ 點擊目標圖片 ({btn}) @ ({cx}, {cy}){off_txt} 並繼續下一步")
        else:
            log(f"  [#{idx}]   └─ 未取得圖片座標，跳過點擊直接繼續下一步")
        return pc + 1, False, True

    if branch == "continue":
        log(f"  [#{idx}]   └─ 條件判定完成，不點擊繼續下一步")
        return pc + 1, False, True

    if branch == "skip_next":
        log(f"  [#{idx}]   └─ 略過下一步 (#{idx + 1})")
        return pc + 2, False, True

    if branch == "goto":
        step_key = "goto_step" if matched else "else_goto_step"
        raw_target = int(act.get(step_key, idx + 1) or (idx + 1))
        next_pc = max(0, min(total_steps, raw_target - 1))
        log(f"  [#{idx}]   └─ 跳至步驟 #{raw_target}")
        return next_pc, False, True

    if branch == "stop_ok":
        log(f"  [#{idx}]   └─ 達成條件，提前正常結束流程")
        return total_steps, True, True

    if branch == "stop_error":
        log(f"  [#{idx}]   └─ ❌ 未達必要條件，中止流程")
        return total_steps, True, False

    return pc + 1, False, True


def _build_control_flow_map(actions: list[dict[str, Any]]) -> dict[str, Any]:
    """Build jump table for nested IF / ELIF / ELSE / WHILE / LOOP / END / BREAK / CONTINUE."""
    end_of: dict[int, int] = {}
    open_of: dict[int, int] = {}
    kind_of_end: dict[int, str] = {}
    next_branch: dict[int, int] = {}
    if_root: dict[int, int] = {}
    enclosing_loop: dict[int, int] = {}
    errors: list[str] = []

    stack: list[dict[str, Any]] = []
    for i, act in enumerate(actions):
        kind = str(act.get("type", ""))
        step_no = i + 1
        if kind == "if_block":
            stack.append({"kind": "if", "start": i, "branches": [i], "else_idx": None})
            if_root[i] = i
        elif kind == "elif_block":
            if not stack or stack[-1]["kind"] != "if" or stack[-1]["else_idx"] is not None:
                errors.append(f"步驟 #{step_no} ELSE IF 缺少對應的 IF 或出現在 ELSE 之後")
            else:
                stack[-1]["branches"].append(i)
                if_root[i] = stack[-1]["start"]
        elif kind == "else_block":
            if not stack or stack[-1]["kind"] != "if" or stack[-1]["else_idx"] is not None:
                errors.append(f"步驟 #{step_no} ELSE 缺少對應的 IF 或重複使用")
            else:
                stack[-1]["else_idx"] = i
                stack[-1]["branches"].append(i)
                if_root[i] = stack[-1]["start"]
        elif kind == "while_block":
            stack.append({"kind": "while", "start": i})
        elif kind == "repeat_block":
            stack.append({"kind": "repeat", "start": i})
        elif kind == "end_block":
            if not stack:
                errors.append(f"步驟 #{step_no} END 沒有對應的 IF / WHILE / LOOP 開始卡片")
            else:
                top = stack.pop()
                start_idx = top["start"]
                end_of[start_idx] = i
                open_of[i] = start_idx
                kind_of_end[i] = top["kind"]
                if top["kind"] == "if":
                    branches = top["branches"]
                    for b_pos, b_idx in enumerate(branches):
                        next_branch[b_idx] = branches[b_pos + 1] if b_pos + 1 < len(branches) else i
                        end_of[b_idx] = i
        elif kind == "loop_control":
            loop_entry = None
            for frame in reversed(stack):
                if frame["kind"] in ("while", "repeat"):
                    loop_entry = frame
                    break
            if loop_entry is None:
                errors.append(f"步驟 #{step_no} BREAK / CONTINUE 必須放在 WHILE 或 LOOP 迴圈內")
            else:
                enclosing_loop[i] = loop_entry["start"]

    for frame in reversed(stack):
        label_map = {"if": "IF", "while": "WHILE", "repeat": "LOOP"}
        errors.append(f"步驟 #{frame['start'] + 1} {label_map.get(frame['kind'], frame['kind'])} 缺少對應的 END 結束卡片")

    return {
        "end_of": end_of,
        "open_of": open_of,
        "kind_of_end": kind_of_end,
        "next_branch": next_branch,
        "if_root": if_root,
        "enclosing_loop": enclosing_loop,
        "errors": errors,
    }


def _compare_values(left: str, op: str, right: str) -> bool:
    if op == "is_empty":
        return left.strip() == ""
    if op == "not_empty":
        return left.strip() != ""
    if op == "==":
        try:
            return float(left) == float(right)
        except ValueError:
            return left == right
    if op == "!=":
        try:
            return float(left) != float(right)
        except ValueError:
            return left != right
    if op == "contains":
        return right in left
    if op == "not_contains":
        return right not in left
    if op in (">", ">=", "<", "<="):
        try:
            lf, rf = float(left), float(right)
        except ValueError:
            lf, rf = left, right  # type: ignore[assignment]
        if op == ">":
            return lf > rf  # type: ignore[operator]
        if op == ">=":
            return lf >= rf  # type: ignore[operator]
        if op == "<":
            return lf < rf  # type: ignore[operator]
        return lf <= rf  # type: ignore[operator]
    return False


def _evaluate_condition(
    engine: PurePythonVisionEngine,
    act: dict[str, Any],
    idx: int,
    scale_x: float,
    scale_y: float,
    dpi_scale: float,
    default_similarity: float,
    source_session: str,
    var_map: dict[str, str],
    log: Callable[[str], None],
    prefix: str = "IF",
) -> tuple[bool, dict[str, Any]]:
    """Evaluate a condition for if_block / elif_block / while_block."""
    cond_type = str(act.get("cond_type", "image_found"))

    if cond_type in ("image_found", "image_not_found"):
        raw_templates = resolve_action_templates(act, source_session=source_session)
        valid_templates = [tp for tp in raw_templates if template_has_features(tp)] or raw_templates
        timeout_sec = max(0.0, float(act.get("timeout_sec", 2.0) or 0.0))
        sim = float(act.get("similarity", max(default_similarity, 0.78)))
        screen_idx = int(act.get("screen", 0))

        region: dict[str, int] | None = None
        if str(act.get("scope", "full")) == "region":
            min_x = int(act.get("min_x", 0) or 0)
            max_x = int(act.get("max_x", 1920) or 1920)
            min_y = int(act.get("min_y", 0) or 0)
            max_y = int(act.get("max_y", 1080) or 1080)
            region = {
                "x": max(0, min_x),
                "y": max(0, min_y),
                "width": max(20, max_x - min_x),
                "height": max(20, max_y - min_y),
            }

        best_hit: dict[str, Any] = {"found": False, "score": 0.0, "tpl_name": str(act.get("thumb") or "")}
        if not valid_templates:
            matched = cond_type == "image_not_found"
        else:
            scale_candidates: list[tuple[float, float]] = [(scale_x, scale_y)]
            if abs(dpi_scale - 1.0) >= 0.05 and abs(scale_x - 1.0) < 0.05:
                scale_candidates.append((scale_x * dpi_scale, scale_y * dpi_scale))

            has_expected = region is None and act.get("x") is not None and act.get("y") is not None
            exp_x = int(round(float(act["x"]) / scale_x)) if has_expected else 0
            exp_y = int(round(float(act["y"]) / scale_y)) if has_expected else 0

            def check_once() -> dict[str, Any]:
                best: dict[str, Any] = {"found": False, "score": -1.0, "tpl_name": valid_templates[0].name}
                for tp in valid_templates:
                    for sx, sy in scale_candidates:
                        if has_expected:
                            hit = engine.find_image_concentric(
                                template_path=tp,
                                expected_x=exp_x,
                                expected_y=exp_y,
                                similarity=sim,
                                screen=screen_idx,
                                scale_x=sx,
                                scale_y=sy,
                                max_drift=0,
                            )
                        else:
                            hit = engine.find_image(
                                template_path=tp,
                                similarity=sim,
                                region=region,
                                screen=screen_idx,
                                scale_x=sx,
                                scale_y=sy,
                            )
                        if float(hit.get("score", 0.0)) > float(best.get("score", -1.0)):
                            best = {**hit, "tpl_name": tp.name}
                        if hit.get("found"):
                            return {**hit, "tpl_name": tp.name}
                return best

            deadline = time.monotonic() + timeout_sec
            matched = False
            while True:
                best_hit = check_once()
                is_found = bool(best_hit.get("found"))
                if (cond_type == "image_found" and is_found) or (cond_type == "image_not_found" and not is_found):
                    matched = True
                    break
                if time.monotonic() >= deadline:
                    matched = False
                    break
                time.sleep(0.25)

        cond_label = "看到圖片" if cond_type == "image_found" else "沒看到圖片"
        log(
            f"  [#{idx}] {prefix} [{cond_label}: {best_hit.get('tpl_name') or '未指定'}] -> "
            f"{'✅ True' if matched else '❌ False'} (score={float(best_hit.get('score', 0.0)):.2f})"
        )
        if matched and cond_type == "image_found" and act.get("click_if_found") and best_hit.get("found"):
            btn = str(act.get("button", "left"))
            off_x = int(act.get("offset_x", 0) or 0)
            off_y = int(act.get("offset_y", 0) or 0)
            cx, cy = int(best_hit["cx"]) + off_x, int(best_hit["cy"]) + off_y
            engine.click(cx, cy, button=btn, screen=screen_idx)
            off_txt = f" (偏移 {off_x:+d},{off_y:+d})" if (off_x or off_y) else ""
            log(f"  [#{idx}]   └─ 順便點擊目標圖片 ({btn}) @ ({cx}, {cy}){off_txt}")
        return matched, best_hit

    if cond_type == "clipboard":
        clip = get_clipboard_text()
        op = str(act.get("op", "contains"))
        right = interpolate_text(str(act.get("right", "")), var_map)
        matched = _compare_values(clip, op, right)
        clip_preview = clip.replace("\n", " ")[:40]
        log(
            f"  [#{idx}] {prefix} [剪貼簿 {op} {right!r}] (目前={clip_preview!r}) -> "
            f"{'✅ True' if matched else '❌ False'}"
        )
        return matched, {}

    # Default: var_compare
    env = dict(var_map)
    if "_clipboard" not in env:
        env["_clipboard"] = get_clipboard_text()
    left = interpolate_text(str(act.get("left", "")), env)
    op = str(act.get("op", "=="))
    right = interpolate_text(str(act.get("right", "")), env)
    matched = _compare_values(left, op, right)
    log(
        f"  [#{idx}] {prefix} [{left!r} {op} {right!r}] -> {'✅ True' if matched else '❌ False'}"
    )
    return matched, {}


def replay_recording(
    actions_file: Path | str,
    similarity: float = 0.72,
    visual_timeout: float = 4.0,
    max_delay_sec: float = 1.5,
    paste_text: bool = True,
    max_drift: int = 280,
    variables: dict[str, str] | None = None,
    interactive_vars: bool = False,
    quiet: bool = False,
    on_log: Callable[[str], None] | None = None,
    abort_event: threading.Event | None = None,
    show_hud: bool = True,
) -> dict[str, Any]:
    logs: list[str] = []

    def log(msg: str) -> None:
        logs.append(msg)
        if not quiet:
            print(msg, flush=True)
        if on_log:
            on_log(msg)

    t0 = time.monotonic()
    wf_path = resolve_workflow_path(actions_file)
    payload = json.loads(wf_path.read_text(encoding="utf-8"))
    wf_name = str(payload.get("name") or wf_path.stem)

    source_session = str(payload.get("source_session") or "")
    if not source_session and wf_path.parent.name.startswith("session_"):
        source_session = wf_path.parent.name

    var_map = build_variable_map(payload, overrides=variables, interactive=interactive_vars)
    if var_map:
        log(f"[REPLAY] 使用變數：{json.dumps(var_map, ensure_ascii=False)}")

    actions: list[dict[str, Any]] = payload["actions"]
    coord_space = payload.get("coord_space", "physical")
    rec_monitors = payload.get("monitors") or []
    if rec_monitors:
        m0 = rec_monitors[0]
        # 相容兩種 monitor 格式：錄製格式 logical_width/height 與
        # preflight 格式 logical_size:[w,h]（coord_profile v1 定案格式）
        _size = m0.get("logical_size") or [None, None]
        if coord_space == "logical":
            rec_w = int(
                m0.get("logical_width") or _size[0] or m0.get("width") or 1920
            )
            rec_h = int(
                m0.get("logical_height") or _size[1] or m0.get("height") or 1080
            )
        else:
            rec_w = int(m0.get("physical_width", m0.get("width", 1920)))
            rec_h = int(m0.get("physical_height", m0.get("height", 1080)))
    else:
        rec_w, rec_h = 1920, 1080
        # Skydive 教訓（2026-12-14）：模型以為的圖尺寸與實際不符時，座標系統性偏移
        # （1568/2048≈0.77，偏 23%）。手寫工作流常缺 monitors，預設 1920×1080 會把
        # logical 座標（≤1470×956）錯誤縮放 → 點擊位置漂移。依座標 max 自癒座標系。
        xs = [a.get("x") for a in actions if isinstance(a.get("x"), (int, float))]
        ys = [a.get("y") for a in actions if isinstance(a.get("y"), (int, float))]
        if xs and ys and max(xs) <= 1470 and max(ys) <= 956 and max(xs) > 0:
            coord_space = "logical"
            rec_w, rec_h = 1470, 956
            log(
                "[COORD] 無 monitors 且全部座標 ≤1470×956 → 座標系自癒為 logical "
                "(rec=1470×956，避免 1920×1080 預設釀成 scale 漂移)"
            )

    steps_executed = 0
    ok = True

    cf = _build_control_flow_map(actions)
    if cf["errors"]:
        for err in cf["errors"]:
            log(f"[ERROR] 流程結構錯誤：{err}")
        return {
            "ok": False,
            "workflow": wf_name,
            "workflow_file": str(wf_path),
            "variables": var_map,
            "duration_sec": round(time.monotonic() - t0, 2),
            "steps_executed": 0,
            "output": get_clipboard_text(),
            "logs": logs,
            "error": "；".join(cf["errors"]),
        }

    if_taken: dict[int, bool] = {}
    loop_iters: dict[int, int] = {}
    stop_signal = abort_event or threading.Event()
    aborted = False
    error_screenshot_path: str | None = None
    error_detail: str | None = None

    def _on_abort_key(key: Any) -> None:
        if key == pynput_keyboard.Key.f10:
            stop_signal.set()

    hotkey_listener: Any = None
    if show_hud:
        try:
            hotkey_listener = pynput_keyboard.Listener(on_press=_on_abort_key)
            hotkey_listener.start()
        except Exception:
            hotkey_listener = None

    hud: _ReplayHUD | None = None
    with PurePythonVisionEngine() as engine:
        mon = engine.get_monitor(0)
        cur_w, cur_h = mon["logical_width"], mon["logical_height"]
        scale_x = rec_w / cur_w
        scale_y = rec_h / cur_h
        dpi_scale = float(mon.get("dpi_scale", 1.0))
        log(
            f"[REPLAY] Pure-Python Engine | screen={cur_w}x{cur_h}@{mon['dpi_scale']}x, "
            f"recorded={rec_w}x{rec_h} ({coord_space}), scale=({scale_x:.2f}, {scale_y:.2f})"
        )
        if payload.get("drift_check"):
            # DeskDive ERR_DRIFT_CANCELLED 概念移植：
            # 每個 click 前比對「上一動作後」的區域簽章，偵測彈窗/廣告插隊（TOCTOU）。
            # DRIFT_MODE 預設 observe；block 模式下漂移時跳過 click。
            try:
                from drift_check import DriftGuard

                _drift_guard: DriftGuard | None = DriftGuard(enabled=True)
                _orig_click = engine.click
                drift_mode = os.environ.get("DRIFT_MODE", "observe")
                engine.click = _make_drift_click(
                    _orig_click=_orig_click,
                    guard=_drift_guard,
                    drift_mode=drift_mode,
                    log=log,
                )
                if drift_mode == "block":
                    log("[DRIFT] block 模式啟用：click 前比對區域簽章，漂移時擋下")
                else:
                    log("[DRIFT] 觀察模式啟用：click 前比對上一動作後的區域簽章")
            except Exception as exc:
                _drift_guard = None
                log(f"[DRIFT] 初始化失敗，停用：{exc}")
        else:
            _drift_guard = None
        if show_hud:
            hud = _ReplayHUD(wf_name=wf_name, total_steps=len(actions), mon=mon)
            hud.start()

        try:
            pc = 0
            max_step_executions = 2000
            while 0 <= pc < len(actions):
                if stop_signal.is_set():
                    aborted = True
                    ok = False
                    error_detail = "使用者按 F10／緊急停止鈕中止執行"
                    log(f"[ABORT] 🚨 {error_detail}")
                    if hud:
                        hud.set_aborted()
                    break

                idx = pc + 1
                act = actions[pc]
                kind = act["type"]

                if act.get("enabled", True) is False:
                    if kind in ("if_block", "while_block", "repeat_block") and pc in cf["end_of"]:
                        end_idx = cf["end_of"][pc]
                        log(f"  [#{idx}] SKIPPED disabled block -> jump past #{end_idx + 1} END")
                        pc = end_idx + 1
                    else:
                        log(f"  [#{idx}] SKIPPED (disabled)")
                        pc += 1
                    continue

                if steps_executed >= max_step_executions:
                    error_detail = f"已達最大步驟執行上限 ({max_step_executions})，自動中止以防止無窮迴圈"
                    log(f"  [ERROR] {error_detail}")
                    ok = False
                    break

                if hud:
                    hud.set_step(idx, str(act.get("label") or kind))

                delay_ms = int(act.get("delay_ms", 0) or 0)
                if delay_ms > 0:
                    if _interruptible_sleep(min(delay_ms / 1000.0, max_delay_sec), stop_signal):
                        continue

                steps_executed += 1

                if kind == "if_block":
                    if_taken[pc] = False
                    cond_ok, _ = _evaluate_condition(
                        engine=engine, act=act, idx=idx, scale_x=scale_x, scale_y=scale_y,
                        dpi_scale=dpi_scale, default_similarity=similarity,
                        source_session=source_session, var_map=var_map, log=log, prefix="IF",
                    )
                    if cond_ok:
                        if_taken[pc] = True
                        pc += 1
                    else:
                        pc = cf["next_branch"][pc]
                    continue

                if kind == "elif_block":
                    root = cf["if_root"][pc]
                    if if_taken.get(root):
                        pc = cf["end_of"][pc] + 1
                        continue
                    cond_ok, _ = _evaluate_condition(
                        engine=engine, act=act, idx=idx, scale_x=scale_x, scale_y=scale_y,
                        dpi_scale=dpi_scale, default_similarity=similarity,
                        source_session=source_session, var_map=var_map, log=log, prefix="ELSE IF",
                    )
                    if cond_ok:
                        if_taken[root] = True
                        pc += 1
                    else:
                        pc = cf["next_branch"][pc]
                    continue

                if kind == "else_block":
                    root = cf["if_root"][pc]
                    if if_taken.get(root):
                        pc = cf["end_of"][pc] + 1
                    else:
                        log(f"  [#{idx}] ELSE -> 進入否則分支")
                        if_taken[root] = True
                        pc += 1
                    continue

                if kind == "while_block":
                    max_iter = max(1, int(act.get("max_iterations", 50) or 50))
                    cur_iter = loop_iters.get(pc, 0)
                    if cur_iter >= max_iter:
                        log(f"  [#{idx}] WHILE 已達最大次數上限 ({max_iter})，結束迴圈")
                        loop_iters.pop(pc, None)
                        pc = cf["end_of"][pc] + 1
                        continue
                    cond_ok, _ = _evaluate_condition(
                        engine=engine, act=act, idx=idx, scale_x=scale_x, scale_y=scale_y,
                        dpi_scale=dpi_scale, default_similarity=similarity,
                        source_session=source_session, var_map=var_map, log=log,
                        prefix=f"WHILE (第 {cur_iter + 1} 輪)",
                    )
                    if cond_ok:
                        loop_iters[pc] = cur_iter + 1
                        var_map["_loop_index"] = str(cur_iter + 1)
                        pc += 1
                    else:
                        loop_iters.pop(pc, None)
                        pc = cf["end_of"][pc] + 1
                    continue

                if kind == "repeat_block":
                    raw_times = interpolate_text(str(act.get("times", 3)), var_map)
                    try:
                        total_times = max(0, int(float(raw_times)))
                    except ValueError:
                        total_times = 0
                    cur_iter = loop_iters.get(pc, 0)
                    if cur_iter < total_times:
                        loop_iters[pc] = cur_iter + 1
                        var_map["_loop_index"] = str(cur_iter + 1)
                        cvar = str(act.get("counter_var", "")).strip()
                        if cvar:
                            var_map[cvar] = str(cur_iter + 1)
                        log(f"  [#{idx}] LOOP 第 {cur_iter + 1}/{total_times} 次" + (f" ({cvar}={cur_iter + 1})" if cvar else ""))
                        pc += 1
                    else:
                        log(f"  [#{idx}] LOOP 已完成 {total_times} 次，離開迴圈")
                        loop_iters.pop(pc, None)
                        pc = cf["end_of"][pc] + 1
                    continue

                if kind == "end_block":
                    end_kind = cf["kind_of_end"][pc]
                    open_idx = cf["open_of"][pc]
                    if end_kind in ("while", "repeat"):
                        pc = open_idx
                    else:
                        if_taken.pop(open_idx, None)
                        pc += 1
                    continue

                if kind == "loop_control":
                    loop_start = cf["enclosing_loop"][pc]
                    l_act = str(act.get("action", "break"))
                    if l_act == "break":
                        log(f"  [#{idx}] 🛑 BREAK -> 跳出迴圈 #{loop_start + 1}")
                        loop_iters.pop(loop_start, None)
                        pc = cf["end_of"][loop_start] + 1
                    else:
                        log(f"  [#{idx}] ⏭️ CONTINUE -> 跳回迴圈 #{loop_start + 1} 下一輪")
                        pc = loop_start
                    continue

                if kind == "set_var":
                    vname = str(act.get("var_name", "")).strip()
                    mode = str(act.get("mode", "set"))
                    raw_val = interpolate_text(str(act.get("value", "")), var_map)
                    if vname:
                        if mode == "from_clipboard":
                            var_map[vname] = get_clipboard_text()
                            preview = var_map[vname].replace("\n", " ")[:40]
                            log(f"  [#{idx}] set_var {vname} <- 剪貼簿 ({len(var_map[vname])} 字: {preview!r})")
                        elif mode == "add":
                            try:
                                res_num = float(var_map.get(vname, 0) or 0) + float(raw_val or 0)
                                var_map[vname] = str(int(res_num)) if res_num.is_integer() else str(round(res_num, 6))
                            except ValueError:
                                var_map[vname] = raw_val
                            log(f"  [#{idx}] set_var {vname} += {raw_val} -> {var_map[vname]!r}")
                        else:
                            var_map[vname] = raw_val
                            log(f"  [#{idx}] set_var {vname} = {raw_val!r}")
                    else:
                        log(f"  [#{idx}] ⚠️ set_var 未指定變數名稱，跳過")
                    pc += 1
                    continue

                if kind == "if_image":
                    next_pc, stop_wf, step_ok = _execute_if_image(
                        engine=engine,
                        act=act,
                        idx=idx,
                        pc=pc,
                        total_steps=len(actions),
                        scale_x=scale_x,
                        scale_y=scale_y,
                        dpi_scale=dpi_scale,
                        default_similarity=similarity,
                        source_session=source_session,
                        log=log,
                    )
                    if not step_ok:
                        ok = False
                    if stop_wf:
                        break
                    pc = next_pc
                    continue

                if kind == "smart_find_click":
                    step_ok = _execute_smart_find_click(
                        engine=engine,
                        act=act,
                        idx=idx,
                        scale_x=scale_x,
                        scale_y=scale_y,
                        default_similarity=similarity,
                        source_session=source_session,
                        log=log,
                    )
                    if not step_ok:
                        ok = False

                elif kind == "window_action":
                    wmode = str(act.get("mode", "focus"))
                    if wmode == "focus":
                        title_q = interpolate_text(str(act.get("title_contains", "")), var_map)
                        maximize = bool(act.get("maximize", False))
                        res_w = engine.focus_window(title_q, maximize=maximize)
                        if res_w.get("found"):
                            log(f"  [#{idx}] window focus -> {res_w['title']!r}" + (" (最大化)" if maximize else ""))
                        else:
                            log(f"  [#{idx}] ⚠️ 找不到標題包含 {title_q!r} 的視窗")
                            if act.get("fail_if_missing", False):
                                ok = False
                                error_detail = f"找不到視窗：{title_q}"
                    else:
                        target_str = interpolate_text(str(act.get("target", "")), var_map)
                        res_o = engine.open_target(target_str, mode=wmode)
                        if res_o.get("ok"):
                            log(f"  [#{idx}] window {res_o['mode']} -> {res_o['target']!r}")
                        else:
                            log(f"  [#{idx}] ❌ 開啟失敗：{res_o.get('error')}")
                            ok = False

                elif kind == "hover":
                    screen_idx = int(act.get("screen", 0))
                    lx = int(round(act.get("x", 960) / scale_x))
                    ly = int(round(act.get("y", 540) / scale_y))
                    off_x = int(act.get("offset_x", 0) or 0)
                    off_y = int(act.get("offset_y", 0) or 0)
                    hold_ms = max(0, int(act.get("hold_ms", 300) or 0))
                    templates = resolve_action_templates(act, source_session=source_session)
                    hovered_visually = False
                    if act.get("match_mode", "visual") != "coord" and templates:
                        for tpl_path in templates:
                            hit = engine.wait_for_image(
                                template_path=tpl_path,
                                similarity=float(act.get("similarity", similarity)),
                                timeout=visual_timeout,
                                expected_xy=(lx, ly),
                                max_drift=max_drift,
                                screen=screen_idx,
                                scale_x=scale_x,
                                scale_y=scale_y,
                            )
                            if hit.get("found"):
                                tx, ty = int(hit["cx"]) + off_x, int(hit["cy"]) + off_y
                                engine.hover(tx, ty, hold_ms=hold_ms, screen=screen_idx)
                                log(f"  [#{idx}] visual hover @ ({tx}, {ty}) hold={hold_ms}ms score={hit['score']:.2f}")
                                hovered_visually = True
                                break
                    if not hovered_visually:
                        tx, ty = lx + off_x, ly + off_y
                        engine.hover(tx, ty, hold_ms=hold_ms, screen=screen_idx)
                        log(f"  [#{idx}] coord hover @ ({tx}, {ty}) hold={hold_ms}ms")

                elif kind == "drag_drop":
                    screen_idx = int(act.get("screen", 0))
                    btn = str(act.get("button", "left"))
                    dur_ms = max(80, int(act.get("duration_ms", 450) or 450))
                    sx1 = int(round(act.get("x", 500) / scale_x))
                    sy1 = int(round(act.get("y", 500) / scale_y))
                    off_x = int(act.get("offset_x", 0) or 0)
                    off_y = int(act.get("offset_y", 0) or 0)
                    templates = resolve_action_templates(act, source_session=source_session)
                    if act.get("match_mode", "visual") != "coord" and templates:
                        for tpl_path in templates:
                            hit = engine.wait_for_image(
                                template_path=tpl_path,
                                similarity=float(act.get("similarity", similarity)),
                                timeout=visual_timeout,
                                expected_xy=(sx1, sy1),
                                max_drift=max_drift,
                                screen=screen_idx,
                                scale_x=scale_x,
                                scale_y=scale_y,
                            )
                            if hit.get("found"):
                                sx1, sy1 = int(hit["cx"]), int(hit["cy"])
                                break
                    sx1 += off_x
                    sy1 += off_y
                    if act.get("relative"):
                        tx2 = sx1 + int(act.get("dx", 200) or 0)
                        ty2 = sy1 + int(act.get("dy", 0) or 0)
                    else:
                        tx2 = int(round(act.get("to_x", sx1 + 200) / scale_x))
                        ty2 = int(round(act.get("to_y", sy1) / scale_y))
                    engine.drag_drop(sx1, sy1, tx2, ty2, button=btn, duration_ms=dur_ms, screen=screen_idx)
                    log(f"  [#{idx}] drag_drop({btn}) ({sx1},{sy1}) -> ({tx2},{ty2}) in {dur_ms}ms")

                elif kind == "click":
                    btn = act.get("button", "left")
                    screen_idx = int(act.get("screen", 0))
                    lx = int(round(act["x"] / scale_x))
                    ly = int(round(act["y"] / scale_y))
                    off_x = int(act.get("offset_x", 0) or 0)
                    off_y = int(act.get("offset_y", 0) or 0)
                    match_mode = act.get("match_mode", "visual")
                    templates = resolve_action_templates(act, source_session=source_session)
                    clicked_visually = False

                    if match_mode != "coord" and templates:
                        for tpl_path in templates:
                            if not template_has_features(tpl_path):
                                continue
                            hit = engine.wait_for_image(
                                template_path=tpl_path,
                                similarity=float(act.get("similarity", similarity)),
                                timeout=visual_timeout,
                                expected_xy=(lx, ly),
                                max_drift=max_drift,
                                screen=screen_idx,
                                scale_x=scale_x,
                                scale_y=scale_y,
                            )
                            if hit.get("found"):
                                cx, cy = int(hit["cx"]), int(hit["cy"])
                                tx, ty = cx + off_x, cy + off_y
                                drift = ((cx - lx) ** 2 + (cy - ly) ** 2) ** 0.5
                                ring_info = f" roi={hit['ring']}" if "ring" in hit else ""
                                off_info = f" offset=({off_x:+d},{off_y:+d})" if (off_x or off_y) else ""
                                engine.click(tx, ty, button=btn, screen=screen_idx)
                                log(
                                    f"  [#{idx}] visual click({btn}) @ ({tx}, {ty}) "
                                    f"score={hit['score']:.2f} drift={drift:.0f}px{ring_info}{off_info}"
                                )
                                clicked_visually = True
                                break
                            elif hit.get("rejected_drift"):
                                log(
                                    f"  [#{idx}] visual match rejected (drift={hit.get('drift', 0):.0f}px > {max_drift}px), "
                                    f"using coord ({lx + off_x}, {ly + off_y})"
                                )

                    if not clicked_visually:
                        tx, ty = lx + off_x, ly + off_y
                        engine.click(tx, ty, button=btn, screen=screen_idx)
                        off_info = f" offset=({off_x:+d},{off_y:+d})" if (off_x or off_y) else ""
                        log(f"  [#{idx}] coord click({btn}) @ ({tx}, {ty}){off_info}")

                elif kind == "scroll":
                    lx = int(round(act["x"] / scale_x))
                    ly = int(round(act["y"] / scale_y))
                    engine.scroll(
                        direction=act.get("direction", "down"),
                        steps=max(1, int(act.get("steps", 3))),
                        lx=lx,
                        ly=ly,
                        screen=int(act.get("screen", 0)),
                    )
                    log(f"  [#{idx}] scroll({act.get('direction')}, steps={act.get('steps')})")

                elif kind == "type_text":
                    text = interpolate_text(str(act["text"]), var_map)
                    use_paste = act.get("paste", paste_text)
                    if use_paste:
                        set_clipboard_text(text)
                        engine.key_combo("v", [get_paste_modifier()], auto_translate=False)
                        log(f"  [#{idx}] paste_text({get_paste_modifier()}+v): {text!r}")
                    else:
                        engine.type_text(text)
                        log(f"  [#{idx}] type_text: {text!r}")

                elif kind == "key_combo":
                    raw_key = str(act["key"])
                    raw_mods = list(act.get("modifiers", []))
                    eff_key, eff_mods = translate_shortcut_for_os(raw_key, raw_mods)
                    engine.key_combo(eff_key, eff_mods, auto_translate=False)
                    combo = "+".join([*eff_mods, eff_key])
                    orig = "+".join([*raw_mods, raw_key])
                    suffix = f" (原 {orig})" if combo != orig.lower() else ""
                    log(f"  [#{idx}] key_combo: {combo}{suffix}")

                elif kind == "wait":
                    dur_ms = max(0, int(act.get("duration_ms", 1000)))
                    log(f"  [#{idx}] wait({dur_ms}ms)")
                    if _interruptible_sleep(dur_ms / 1000.0, stop_signal):
                        continue

                elif kind == "wait_stable":
                    region = act.get("region") or {
                        "x": 400,
                        "y": 150,
                        "width": 1100,
                        "height": 750,
                    }
                    settle_ms = int(act.get("settle_window_ms", 1200))
                    timeout_ms = int(act.get("timeout_ms", 15000))
                    log(f"  [#{idx}] wait_stable(settle={settle_ms}ms, timeout={timeout_ms}ms)")
                    engine.wait_for_stable(
                        region=region,
                        settle_window_ms=settle_ms,
                        timeout_ms=timeout_ms,
                        screen=int(act.get("screen", 0)),
                        abort_event=stop_signal,
                    )

                pc += 1

            # Capture failure screenshot automatically when run did not succeed
            if not ok and not aborted:
                try:
                    err_img = RECORDINGS_DIR / "last_error.png"
                    engine.screenshot(save_to=err_img, screen=0)
                    error_screenshot_path = str(err_img)
                    log(f"[CAPTURE] 📸 已自動儲存失敗當下截圖：{err_img}")
                except Exception:
                    pass
        finally:
            if hud:
                hud.close()
            if hotkey_listener:
                try:
                    hotkey_listener.stop()
                except Exception:
                    pass

    elapsed = round(time.monotonic() - t0, 2)
    clip_output = get_clipboard_text()
    if aborted:
        log(f"[REPLAY] 已緊急中止（耗時 {elapsed}s）")
    else:
        log(f"[REPLAY] 全部步驟執行完畢！（耗時 {elapsed}s）")
    return {
        "ok": ok,
        "aborted": aborted,
        "workflow": wf_name,
        "workflow_file": str(wf_path),
        "variables": var_map,
        "duration_sec": elapsed,
        "steps_executed": steps_executed,
        "output": clip_output,
        "logs": logs,
        "error": None if ok else (error_detail or "部分步驟未達驗證條件"),
        "error_screenshot": error_screenshot_path,
    }


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(
        description="Pure-Python 0-Token desktop workflow replayer."
    )
    parser.add_argument(
        "workflow",
        nargs="?",
        help="Workflow name in saved_workflows/ or path to JSON (defaults to latest recording)",
    )
    parser.add_argument("--similarity", type=float, default=0.72)
    parser.add_argument("--visual-timeout", type=float, default=4.0)
    parser.add_argument("--max-delay", type=float, default=1.5)
    parser.add_argument(
        "--max-drift",
        type=int,
        default=280,
        help="Reject full-screen match farther than N logical px from recorded point (0=disable)",
    )
    parser.add_argument(
        "--var",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Override a workflow variable (repeatable, e.g. --var query='紐約天氣')",
    )
    parser.add_argument("--no-prompt", action="store_true", help="Do not interactively prompt")
    parser.add_argument("--no-paste", action="store_true")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON result to stdout (ideal for AI Agents)",
    )
    args = parser.parse_args()

    var_overrides: dict[str, str] = {}
    for item in args.var:
        if "=" in item:
            k, v = item.split("=", 1)
            var_overrides[k.strip()] = v

    try:
        result = replay_recording(
            actions_file=args.workflow,
            similarity=args.similarity,
            visual_timeout=args.visual_timeout,
            max_delay_sec=args.max_delay,
            paste_text=not args.no_paste,
            max_drift=args.max_drift,
            variables=var_overrides,
            interactive_vars=(not args.no_prompt) and (not args.json),
            quiet=args.json,
        )
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        # Keep stdout strictly clean JSON for Agent parsers
        out_payload = {
            "ok": result["ok"],
            "workflow": result["workflow"],
            "duration_sec": result["duration_sec"],
            "steps_executed": result["steps_executed"],
            "variables": result["variables"],
            "output": result["output"],
            "error": result["error"],
        }
        print(json.dumps(out_payload, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
