#!/usr/bin/env python3
"""space 標籤＋漂移檢查驗收（DeskDive 移植）——純邏輯層，不需截屏依賴。"""
import io
import json
import tempfile
from contextlib import redirect_stdout
import sys
from pathlib import Path
from types import ModuleType

ENGINE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE_DIR))
from coord import to_logical_typed  # noqa: E402
from drift_analytics import analyze, recommend  # noqa: E402
from drift_check import (  # noqa: E402
    DriftGuard,
    DriftRetryPolicy,
    record_drift_event,
    region_box,
    signatures_differ,
)

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# --- space 標籤 ---
r = to_logical_typed(2412, 1628)
check("typed: 2x→logical 帶 space", r["space"] == "logical" and (r["x"], r["y"]) == (1206.0, 814.0))

r = to_logical_typed(5000, 6000)
check("typed: 幻覺座標 space=unknown", r["space"] == "unknown" and r["warn"] is not None)

r = to_logical_typed(1206, 814)
check("typed: logical 直通", r["space"] == "logical" and r["warn"] is None)

# --- drift 框計算（純邏輯）---
x1, y1, x2, y2 = region_box(1206, 814, radius=120)
check("box: 2x 換算", (x1, y1, x2, y2) == (1206 * 2 - 240, 814 * 2 - 240, 1206 * 2 + 240, 814 * 2 + 240))

x1, y1, x2, y2 = region_box(10, 10, radius=120)
check("box: 邊界 clamp", x1 == 0 and y1 == 0)

# --- DriftGuard（mock 簽章）---
import drift_check as dc

# 穩定案例：arm 與 verify 都回同一簽章（mock region_signature）
guard = DriftGuard(enabled=True)
orig = dc.region_signature
dc.region_signature = lambda x, y, radius=120, sct=None: "AAA"
guard.arm(1206, 814)
ok, detail = guard.verify(1206, 814)
dc.region_signature = orig
check("guard: 簽章相同=穩定", ok and "stable" in detail)

with tempfile.TemporaryDirectory(prefix="guard-drift-events-") as guard_tmp:
    guard2 = DriftGuard(enabled=True, event_path=Path(guard_tmp) / "drift_events.jsonl")
    orig = dc.region_signature
    dc.region_signature = lambda x, y, radius=120, sct=None: "AAA"
    guard2.arm(1206, 814)
    dc.region_signature = lambda x, y, radius=120, sct=None: "BBB"
    ok, detail = guard2.verify(1206, 814)
    dc.region_signature = orig
    check("guard: 簽章改變=漂移", (not ok) and "drift" in detail)
    check("guard: 漂移後重新 arm", guard2._armed[2] == "BBB")

guard3 = DriftGuard(enabled=False)
guard3.arm(1, 1)
ok, detail = guard3.verify(1, 1)
check("guard: disabled 直通", ok and detail == "disabled")

# --- 比對函數 ---
check("differ: 相同=否", not signatures_differ("A", "A"))
check("differ: 不同=是", signatures_differ("A", "B"))

# --- 漂移事件落地（使用暫檔，避免污染 repo logs）---
with tempfile.TemporaryDirectory(prefix="drift-events-") as event_tmp:
    event_path = Path(event_tmp) / "drift_events.jsonl"
    observe_guard = DriftGuard(enabled=True, drift_mode="observe", event_path=event_path)
    observe_guard._armed = (1, 1, "AAA")
    drift_original = dc.region_signature
    dc.region_signature = lambda x, y, radius=120, sct=None: "BBB"
    try:
        observe_guard.verify(1, 1, workflow="wf-observe", step_index=3)
    finally:
        dc.region_signature = drift_original
    block_guard = DriftGuard(enabled=True, drift_mode="block", event_path=event_path)
    block_guard._armed = (1, 1, "AAA")
    drift_original = dc.region_signature
    dc.region_signature = lambda x, y, radius=120, sct=None: "BBB"
    try:
        block_guard.verify(1, 1, workflow="wf-block", step_index=5)
    finally:
        dc.region_signature = drift_original
    record_drift_event(
        mode="block",
        action="retried",
        detail="retry recovered",
        workflow="wf-retry",
        step_index=7,
        path=event_path,
    )
    logged = [json.loads(line) for line in event_path.read_text(encoding="utf-8").splitlines()]
    check(
        "drift event: observe/block/retried 動作與 metadata 落地",
        [item["action"] for item in logged] == ["logged", "blocked", "retried"]
        and [item["workflow"] for item in logged] == ["wf-observe", "wf-block", "wf-retry"]
        and [item["step_index"] for item in logged] == [3, 5, 7]
        and set(logged[0]) == {"ts", "mode", "workflow", "step_index", "detail", "action"},
    )

    blocked_path = Path(event_tmp) / "not-a-directory"
    blocked_path.mkdir()
    blocked_output = io.StringIO()
    try:
        with redirect_stdout(blocked_output):
            record_drift_event(
                mode="observe",
                action="logged",
                detail="write failure",
                path=blocked_path,
            )
        write_failure_safe = True
    except Exception:
        write_failure_safe = False
    check(
        "drift event: 寫入失敗不中斷主流程並降級 stdout",
        write_failure_safe and "write failure" in blocked_output.getvalue(),
    )

# --- drift analytics ---
with tempfile.TemporaryDirectory(prefix="drift-analytics-") as analytics_tmp:
    analytics_path = Path(analytics_tmp) / "drift_events.jsonl"
    analytics_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "ts": "2026-12-24T10:00:00+08:00",
                        "mode": "observe",
                        "workflow": "a",
                        "step_index": 1,
                        "detail": "logged",
                        "action": "logged",
                    }
                ),
                json.dumps(
                    {
                        "ts": "2026-12-24T10:01:00+08:00",
                        "mode": "block",
                        "workflow": "a",
                        "step_index": 2,
                        "detail": "blocked",
                        "action": "blocked",
                    }
                ),
                json.dumps(
                    {
                        "ts": "2026-12-24T10:02:00Z",
                        "mode": "block",
                        "workflow": "a",
                        "step_index": 3,
                        "detail": "retried",
                        "action": "retried",
                    }
                ),
                json.dumps(
                    {
                        "ts": "2026-12-24T10:02:30Z",
                        "mode": "block",
                        "workflow": "a",
                        "step_index": 4,
                        "detail": "blocked",
                        "action": "blocked",
                    }
                ),
                "{bad json",
                json.dumps(["not", "an", "event"]),
                json.dumps({"mode": "block", "action": "unknown"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    stats = analyze(analytics_path)
    check(
        "analytics: 統計 mode/action、blocked 比例與時間跨度",
        stats["total_events"] == 4
        and stats["mode_counts"] == {"observe": 1, "block": 3}
        and stats["action_counts"] == {"logged": 1, "blocked": 2, "retried": 1}
        and stats["false_positive_rate"] == 0.5
        and stats["time_span_seconds"] == 28950.0,
    )
    check(
        "analytics: recommend 三分支",
        recommend({"total_events": 19, "action_counts": {"blocked": 19}}) == "數據不足，繼續觀察"
        and recommend({"total_events": 20, "action_counts": {"blocked": 3}}) == "誤報偏高，保持 observe"
        and recommend({"total_events": 20, "action_counts": {"blocked": 2}}) == "可考慮 DRIFT_MODE=block",
    )
    missing_stats = analyze(Path(analytics_tmp) / "missing.jsonl")
    check(
        "analytics: 檔案不存在回傳零值且不炸",
        missing_stats["total_events"] == 0
        and missing_stats["false_positive_rate"] == 0.0
        and recommend(missing_stats) == "數據不足，繼續觀察",
    )

# --- DRIFT_MODE hook（mock _orig_click＋region_signature）---
event_tmp_dir = tempfile.TemporaryDirectory(prefix="drift-hook-events-")
dc.DRIFT_EVENT_PATH = Path(event_tmp_dir.name) / "drift_events.jsonl"
pynput_stub = ModuleType("pynput")
pynput_keyboard_stub = ModuleType("pynput.keyboard")
sys.modules.setdefault("pynput", pynput_stub)
sys.modules.setdefault("pynput.keyboard", pynput_keyboard_stub)
pynput_stub.keyboard = pynput_keyboard_stub

vision_engine_stub = ModuleType("vision_engine")
for _name in (
    "IS_MAC",
    "IS_WIN",
    "PurePythonVisionEngine",
    "get_clipboard_text",
    "get_paste_modifier",
    "set_clipboard_text",
    "template_has_features",
    "translate_shortcut_for_os",
):
    setattr(vision_engine_stub, _name, None)
sys.modules["vision_engine"] = vision_engine_stub
import replay_actions  # noqa: E402


def _make_drift_fixture(mode):
    guard = DriftGuard(enabled=True)
    guard._armed = (1206, 814, "STABLE")
    clicks = []
    messages = []
    waits = []

    def _orig_click(x, y, button="left", screen=0):
        clicks.append((x, y, button, screen))
        return "clicked"

    original_signature = dc.region_signature
    dc.region_signature = lambda x, y, radius=120, sct=None: "DRIFT"
    wrapped = replay_actions._make_drift_click(
        _orig_click=_orig_click,
        guard=guard,
        drift_mode=mode,
        log=messages.append,
        sleep_fn=waits.append,
    )
    return wrapped, guard, clicks, messages, waits, original_signature


wrapped, guard, clicks, messages, waits, original_signature = _make_drift_fixture("block")
try:
    result = wrapped(1206, 814, button="left", screen=2)
finally:
    dc.region_signature = original_signature
check("drift block: 漂移時跳過 click", result is None and clicks == [])
check("drift block: 漂移時仍重新 arm", guard._armed == (1206, 814, "DRIFT"))
check(
    "drift block: 記錄擋下原因",
    any("[DRIFT] ⛔ 已擋下（block 模式）：" in message for message in messages),
)

wrapped, guard, clicks, messages, waits, original_signature = _make_drift_fixture("observe")
try:
    result = wrapped(1206, 814, button="left", screen=2)
finally:
    dc.region_signature = original_signature
check("drift observe: 漂移時照常 click", result == "clicked" and clicks == [(1206, 814, "left", 2)])
check("drift observe: 漂移時仍重新 arm", guard._armed == (1206, 814, "DRIFT"))

# --- drift block 自癒（mock 簽章序列＋sleep 替身）---


def _make_heal_fixture(signature_sequence):
    guard = DriftGuard(enabled=True)
    guard._armed = (1206, 814, "STABLE")
    clicks = []
    messages = []
    waits = []
    signatures = list(signature_sequence)

    def _orig_click(x, y, button="left", screen=0):
        clicks.append((x, y, button, screen))
        return "clicked"

    def _region_signature(x, y, radius=120, sct=None):
        return signatures.pop(0) if len(signatures) > 1 else signatures[0]

    original_signature = dc.region_signature
    dc.region_signature = _region_signature
    wrapped = replay_actions._make_drift_click(
        _orig_click=_orig_click,
        guard=guard,
        drift_mode="block",
        log=messages.append,
        sleep_fn=waits.append,
    )
    return wrapped, guard, clicks, messages, waits, original_signature


policy = DriftRetryPolicy(max_retries=3, base_wait=1.5)
check(
    "retry policy: next_wait 指數退避序列",
    [policy.next_wait(attempt) for attempt in range(3)] == [1.5, 3.0, 6.0],
)

wrapped, guard, clicks, messages, waits, original_signature = _make_heal_fixture(["DRIFT", "STABLE"])
try:
    result = wrapped(1206, 814, button="left", screen=2)
finally:
    dc.region_signature = original_signature
check("drift heal: 一次漂移後恢復并重試 click", result == "clicked" and clicks == [(1206, 814, "left", 2)])
check("drift heal: 恢復案例只退避一輪", waits == [1.5])
check("drift heal: 恢復後重新錨定", guard._armed == (1206, 814, "STABLE"))

wrapped, guard, clicks, messages, waits, original_signature = _make_heal_fixture(["DRIFT"])
try:
    result = wrapped(1206, 814, button="left", screen=2)
finally:
    dc.region_signature = original_signature
check("drift heal: 連續漂移三輪後跳過 click", result is None and clicks == [])
check("drift heal: 連續漂移恰使用三次退避", waits == [1.5, 3.0, 6.0])
check(
    "drift heal: 記錄自癒失敗",
    any("[DRIFT] ⛔ 自癒失敗（3 輪），跳過該 click" in message for message in messages),
)

print()
if fails:
    print(f"FAIL x{len(fails)}: {fails}")
    sys.exit(1)
print("ALL PASS")
