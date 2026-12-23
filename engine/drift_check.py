#!/usr/bin/env python3
"""動作前畫面漂移檢查（DeskDive ERR_DRIFT_CANCELLED 概念移植）。

目的：防 TOCTOU——preflight 通過後、點擊執行前的時間窗裡，
若有彈窗／廣告／動畫插隊改變了目標區域，點擊就會打錯地方。

機制：對 click 目標座標周圍取「區域簽章」（2x 區域 → 下採樣 → hash）。
- arm(x, y)：記住點擊點周圍簽章（動作序列開始／上一次穩定時）
- verify(x, y)：重取簽章比對——不同＝漂移

v1 為觀察模式；observe/block 模式皆將實際漂移事件附加到 JSONL，供誤報統計。
用法（CLI）：python3 drift_check.py probe 1206 814 [--radius 120]
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
from typing import Optional, Tuple

try:
    import mss
    from PIL import Image

    HAS_DEPS = True
except ImportError:  # 引擎外的純邏輯測試環境
    HAS_DEPS = False

# 簽章區域（logical 單位）：點擊點周圍 radius
DEFAULT_RADIUS = 120
# 下採樣後每邊像素數（固定，讓簽章與 radius 無關地可比）
DOWNSAMPLE = 32
DRIFT_EVENT_PATH = Path("logs/drift_events.jsonl")


def region_box(x: int, y: int, radius: int = DEFAULT_RADIUS) -> Tuple[int, int, int, int]:
    """logical 點 → 2x 截圖框（clamp 到螢幕邊界）。"""
    scale = 2
    cx, cy = x * scale, y * scale
    half = radius * scale
    return (max(0, cx - half), max(0, cy - half), cx + half, cy + half)


def region_signature(x: int, y: int, radius: int = DEFAULT_RADIUS, sct=None) -> str:
    """擷取點擊點周圍區域並回傳簽章（sha1）。需要 mss＋PIL。"""
    if not HAS_DEPS:
        raise RuntimeError("drift_check 需要 mss 與 Pillow")
    x1, y1, x2, y2 = region_box(x, y, radius)
    own = sct is None
    if own:
        sct = mss.mss()
    try:
        shot = sct.grab({"left": x1, "top": y1, "width": x2 - x1, "height": y2 - y1})
        img = Image.frombytes("RGB", shot.size, shot.rgb)
    finally:
        if own:
            sct.close()
    small = img.resize((DOWNSAMPLE, DOWNSAMPLE))
    return hashlib.sha1(small.tobytes()).hexdigest()


def signatures_differ(a: str, b: str) -> bool:
    return a != b


def record_drift_event(
    mode: str,
    action: str,
    detail: str,
    workflow: Optional[str] = None,
    step_index: Optional[int] = None,
    path: Optional[Path] = None,
) -> None:
    """把一次漂移判定附加到 JSONL；寫入失敗只降級到 stdout。"""
    try:
        normalized_step: Optional[int]
        try:
            normalized_step = int(step_index) if step_index is not None else None
        except (TypeError, ValueError):
            normalized_step = None
        event = {
            "ts": dt.datetime.now().astimezone().isoformat(),
            "mode": mode if mode in {"observe", "block"} else "observe",
            "workflow": "" if workflow is None else str(workflow),
            "step_index": normalized_step,
            "detail": str(detail),
            "action": action,
        }
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return

    event_path = Path(path) if path is not None else DRIFT_EVENT_PATH
    try:
        event_path.parent.mkdir(parents=True, exist_ok=True)
        with event_path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    except Exception:
        try:
            print(line)
        except Exception:
            pass


class DriftRetryPolicy:
    """漂移自癒的指數退避策略。"""

    def __init__(self, max_retries: int = 3, base_wait: float = 1.5):
        self.max_retries = max_retries
        self.base_wait = base_wait

    def next_wait(self, attempt: int) -> float:
        return self.base_wait * (2 ** attempt)

    def should_retry(self, attempt: int) -> bool:
        return attempt < self.max_retries


class DriftGuard:
    """動作序列的漂移守衛：arm 一次，每次執行前 verify。"""

    def __init__(
        self,
        radius: int = DEFAULT_RADIUS,
        enabled: bool = True,
        drift_mode: Optional[str] = None,
        workflow: Optional[str] = None,
        step_index: Optional[int] = None,
        event_path: Optional[Path] = None,
    ):
        self.radius = radius
        self.enabled = enabled
        self.drift_mode = drift_mode or os.environ.get("DRIFT_MODE", "observe")
        self.workflow = workflow
        self.step_index = step_index
        self.event_path = event_path
        self._armed: Optional[Tuple[int, int, str]] = None
        self.events: list = []

    def arm(self, x: int, y: int) -> None:
        if not self.enabled:
            return
        sig = region_signature(x, y, self.radius)
        self._armed = (x, y, sig)

    def verify(
        self,
        x: int,
        y: int,
        workflow: Optional[str] = None,
        step_index: Optional[int] = None,
        mode: Optional[str] = None,
        event_path: Optional[Path] = None,
    ) -> Tuple[bool, str]:
        """回傳 (穩定?, 說明)。比對 arm 時的簽章。"""
        if not self.enabled:
            return True, "disabled"
        if self._armed is None:
            return True, "not-armed"
        ax, ay, before = self._armed
        after = region_signature(x, y, self.radius)
        drift = signatures_differ(before, after)
        detail = (
            f"drift: ({ax},{ay})→({x},{y}) 區域簽章改變"
            if drift
            else f"stable: ({x},{y})"
        )
        self.events.append({"x": x, "y": y, "drift": drift, "detail": detail})
        if drift:
            record_drift_event(
                mode=mode or self.drift_mode,
                action="blocked" if (mode or self.drift_mode) == "block" else "logged",
                detail=detail,
                workflow=self.workflow if workflow is None else workflow,
                step_index=self.step_index if step_index is None else step_index,
                path=self.event_path if event_path is None else event_path,
            )
        # 漂移後以現況重新 arm（避免永久失準）
        self._armed = (x, y, after)
        return (not drift), detail


def _cli() -> int:
    ap = argparse.ArgumentParser(description="動作前畫面漂移檢查")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("probe", help="取一次區域簽章")
    p.add_argument("x", type=int)
    p.add_argument("y", type=int)
    p.add_argument("--radius", type=int, default=DEFAULT_RADIUS)
    a = ap.parse_args()
    if a.cmd == "probe":
        sig = region_signature(a.x, a.y, a.radius)
        print(json.dumps({"ok": True, "signature": sig[:16], "box": region_box(a.x, a.y, a.radius)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
