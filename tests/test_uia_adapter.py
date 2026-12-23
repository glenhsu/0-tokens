"""W1 Day 3：scripts/uia_adapter.py（Windows UIA PoC）單元與實機測試。

非 Windows 環境自動 skip。
"""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows UI Automation（UIA）PoC 測試僅於 Windows 執行",
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import coord_convert as cc  # noqa: E402
import uia_adapter as uia  # noqa: E402


def test_uia_foreground_window_and_tree_read() -> None:
    """實機讀取前景視窗、UIA Tree 與元件 bounding rectangle，並驗證座標經 coord_convert 換算。"""
    live_prof = cc.scan_profile(0)
    adapter = uia.UIAAdapter(profile=live_prof)

    fg = adapter.get_foreground_window()
    assert fg is not None
    assert isinstance(fg["hwnd"], int) and fg["hwnd"] > 0
    assert fg["rect_physical"] is not None
    assert fg["rect_logical"] is not None

    tree = adapter.read_ui_tree(max_depth=3, max_elements=40, timeout_seconds=4.0)
    assert tree["ok"] is True
    assert tree["hwnd"] == fg["hwnd"]
    assert isinstance(tree["elements"], list)

    # 若前景視窗有可見子元件，驗證每筆皆含實體／邏輯矩形且與 coord_convert 一致
    for el in tree["elements"][:5]:
        r_phys = el["rect_physical"]
        assert r_phys["right"] > r_phys["left"]
        assert r_phys["bottom"] > r_phys["top"]
        cx_p, cy_p = el["center_physical"]
        assert tuple(el["center_logical"]) == cc.to_logical(cx_p, cy_p, profile=live_prof)


def test_uia_element_from_point_on_screen_center() -> None:
    """透過 UIA ElementFromPoint 查本機畫面中心實體像素，應回傳具矩形的控制項。"""
    live_prof = cc.scan_profile(0)
    adapter = uia.UIAAdapter(profile=live_prof)
    cx_p, cy_p = cc.to_physical(live_prof.logical_w // 2, live_prof.logical_h // 2, profile=live_prof)
    el = adapter.element_from_point(cx_p, cy_p)
    assert el is not None
    assert isinstance(el["rect_physical"], dict)
    assert isinstance(el["rect_logical"], dict)


def test_uia_dpi_alignment_matrix_100_125_150_and_live() -> None:
    """驗證 100% / 125% / 150% 與本機實機 DPI 對齊矩陣全數通過並可輸出 Markdown 表。"""
    rows = uia.build_dpi_alignment_matrix(include_live=True)
    labels = [r["dpi_label"] for r in rows]
    assert "100%" in labels
    assert "125%" in labels
    assert "150%" in labels
    assert any("實機" in lbl for lbl in labels)

    for row in rows:
        assert row["aligned"] is True, f"DPI {row['dpi_label']} 對齊失敗：{row}"

    md = uia.format_alignment_table(rows)
    assert "| 100% |" in md
    assert "| 125% |" in md
    assert "| 150% |" in md
