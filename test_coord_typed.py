#!/usr/bin/env python3
"""space 標籤＋漂移檢查驗收（DeskDive 移植）——純邏輯層，不需截屏依賴。"""
import sys

sys.path.insert(0, ".")
from coord import to_logical_typed  # noqa: E402
from drift_check import DriftGuard, region_box, signatures_differ  # noqa: E402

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

# 漂移案例：arm 後重截回不同簽章

guard2 = DriftGuard(enabled=True)
guard2.arm(1206, 814)
guard2._armed = (1206, 814, "AAA")
orig = dc.region_signature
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

print()
if fails:
    print(f"FAIL x{len(fails)}: {fails}")
    sys.exit(1)
print("ALL PASS")
