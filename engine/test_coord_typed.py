#!/usr/bin/env python3
"""space 標籤＋漂移檢查驗收（DeskDive 移植）——純邏輯層，不需截屏依賴。"""
import sys
from pathlib import Path
from types import ModuleType

ENGINE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE_DIR))
from coord import to_logical_typed  # noqa: E402
from drift_check import DriftGuard, DriftRetryPolicy, region_box, signatures_differ  # noqa: E402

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

guard2 = DriftGuard(enabled=True)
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

# --- DRIFT_MODE hook（mock _orig_click＋region_signature）---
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
