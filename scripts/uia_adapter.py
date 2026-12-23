#!/usr/bin/env python3
"""0-tokens W1 Day 3：Windows UI Automation（UIA）PoC 轉接層。

透過 `pywinauto`（backend="uia"）與 Per-Monitor DPI Aware v2 提供三項核心能力：
  1. 讀取前景視窗資訊（標題、進程名稱、HWND、實體／邏輯矩形）
  2. 限深限時讀取 UIA Tree，查詢按鈕／文字框及其 bounding rectangle
  3. 以 `coord_convert` 驗證 UIA 回傳之 physical coordinates 與 logical 座標對齊，
     並產出 100% / 125% / 150%（及本機實機 DPI）對齊矩陣表。

依賴限制：Python 3.10+ 標準函式庫 ＋ pywinauto（僅於 Windows 實機呼叫時載入）。
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import ctypes
import json
from pathlib import Path
import sys
import time
from typing import Any

IS_WIN = sys.platform == "win32"
if IS_WIN:
    import ctypes.wintypes as wintypes

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from coord_convert import (  # noqa: E402
    CoordProfile,
    DEFAULT_PROFILE_PATH,
    ProfileInput,
    enable_per_monitor_dpi_aware_v2,
    load_profile,
    scan_profile,
    to_logical,
    to_physical,
)

# 常見可互動 UIA 控制項類型（參考 UpDive desktop_engine.py 白名單）
INTERACTIVE_CONTROL_TYPES: frozenset[str] = frozenset(
    {
        "Button",
        "Edit",
        "Document",
        "MenuItem",
        "TabItem",
        "CheckBox",
        "RadioButton",
        "ComboBox",
        "ListItem",
        "Hyperlink",
        "TreeItem",
        "Slider",
        "SplitButton",
        "DataItem",
        "Text",
        "ToolBar",
        "Window",
        "Pane",
    }
)


def _resolve_profile(profile: ProfileInput) -> CoordProfile:
    if isinstance(profile, CoordProfile):
        return profile
    if isinstance(profile, Mapping):
        return CoordProfile.from_dict(profile)
    return load_profile(profile or DEFAULT_PROFILE_PATH)


def _win32_get_window_title(hwnd: int) -> str:
    """透過 Win32 GetWindowTextW 讀取視窗標題。"""
    if not IS_WIN or not hwnd:
        return ""
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _win32_get_window_rect(hwnd: int) -> dict[str, int] | None:
    """透過 Win32 GetWindowRect 讀取實體像素矩形。"""
    if not IS_WIN or not hwnd:
        return None
    rect = wintypes.RECT()
    if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return {
        "left": int(rect.left),
        "top": int(rect.top),
        "right": int(rect.right),
        "bottom": int(rect.bottom),
    }


def _win32_get_process_name(hwnd: int) -> tuple[int, str]:
    """透過純 Win32 ctypes（不依賴 psutil）取得視窗所屬 PID 與執行檔名稱。"""
    if not IS_WIN or not hwnd:
        return 0, ""
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    pid_val = int(pid.value)
    if not pid_val:
        return 0, ""

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_val)
    if not handle:
        return pid_val, ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return pid_val, Path(buf.value).name
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(handle)
    return pid_val, ""


def _rect_to_logical_and_center(
    rect_phys: Mapping[str, int],
    profile: CoordProfile,
) -> tuple[dict[str, int], tuple[int, int], tuple[int, int]]:
    """一律使用 coord_convert 將 UIA 實體矩形換算為邏輯矩形與中心點。"""
    lx0, ly0 = to_logical(rect_phys["left"], rect_phys["top"], profile=profile)
    lx1, ly1 = to_logical(rect_phys["right"], rect_phys["bottom"], profile=profile)
    rect_logical = {"left": lx0, "top": ly0, "right": lx1, "bottom": ly1}
    center_phys = (
        int(round((rect_phys["left"] + rect_phys["right"]) / 2.0)),
        int(round((rect_phys["top"] + rect_phys["bottom"]) / 2.0)),
    )
    center_logical = to_logical(center_phys[0], center_phys[1], profile=profile)
    return rect_logical, center_phys, center_logical


class UIAAdapter:
    """Windows UI Automation 轉接層（實作 action_verifier.UIInspectionProvider 介面）。"""

    def __init__(self, *, profile: ProfileInput = None) -> None:
        self._profile = _resolve_profile(profile)
        if IS_WIN:
            enable_per_monitor_dpi_aware_v2()

    @property
    def profile(self) -> CoordProfile:
        return self._profile

    def get_foreground_window(self) -> dict[str, Any] | None:
        """取得目前前景視窗之 HWND、標題、進程名及經 coord_convert 換算之矩形。"""
        if not IS_WIN:
            raise RuntimeError("UIAAdapter 僅支援 Windows 平台")
        hwnd = int(ctypes.windll.user32.GetForegroundWindow())
        if not hwnd:
            return None
        title = _win32_get_window_title(hwnd)
        pid, proc_name = _win32_get_process_name(hwnd)
        rect_phys = _win32_get_window_rect(hwnd)
        rect_logical = None
        if rect_phys is not None:
            rect_logical, _, _ = _rect_to_logical_and_center(rect_phys, self._profile)
        return {
            "hwnd": hwnd,
            "title": title,
            "name": title,
            "role": "Window",
            "pid": pid,
            "process_name": proc_name,
            "rect_physical": rect_phys,
            "rect_logical": rect_logical,
        }

    def read_ui_tree(
        self,
        *,
        hwnd: int | None = None,
        max_depth: int = 4,
        max_elements: int = 100,
        timeout_seconds: float = 4.0,
    ) -> dict[str, Any]:
        """限深限時讀取前景（或指定 HWND）視窗之 UIA 樹。"""
        if not IS_WIN:
            raise RuntimeError("UIAAdapter 僅支援 Windows 平台")
        from pywinauto import Desktop

        fg = self.get_foreground_window()
        target_hwnd = int(hwnd) if hwnd else (int(fg["hwnd"]) if fg else 0)
        if not target_hwnd:
            return {"ok": False, "error": "找不到可用前景視窗", "elements": []}

        title = _win32_get_window_title(target_hwnd)
        pid, proc_name = _win32_get_process_name(target_hwnd)
        win_rect = _win32_get_window_rect(target_hwnd)
        max_depth = max(1, min(8, int(max_depth)))
        max_elements = max(1, min(300, int(max_elements)))
        deadline = time.monotonic() + max(0.5, min(15.0, float(timeout_seconds)))

        elements: list[dict[str, Any]] = []
        truncated = False

        win = Desktop(backend="uia").window(handle=target_hwnd)
        root_wrapper = win.wrapper_object()

        def _walk(ctrl: Any, depth: int) -> None:
            nonlocal truncated
            if len(elements) >= max_elements or time.monotonic() > deadline:
                truncated = True
                return
            if depth > max_depth:
                return
            try:
                children = ctrl.children()
            except Exception:
                return
            for child in children:
                if len(elements) >= max_elements or time.monotonic() > deadline:
                    truncated = True
                    return
                try:
                    info = child.element_info
                    role = str(getattr(info, "control_type", "") or "")
                    name = str(getattr(info, "name", "") or "").strip()
                    auto_id = str(getattr(info, "automation_id", "") or "").strip()
                    rect = child.rectangle()
                    w = int(rect.right - rect.left)
                    h = int(rect.bottom - rect.top)
                    if w > 0 and h > 0 and (role in INTERACTIVE_CONTROL_TYPES or name or auto_id):
                        r_phys = {
                            "left": int(rect.left),
                            "top": int(rect.top),
                            "right": int(rect.right),
                            "bottom": int(rect.bottom),
                        }
                        r_log, c_phys, c_log = _rect_to_logical_and_center(r_phys, self._profile)
                        elements.append(
                            {
                                "name": name[:120],
                                "role": role,
                                "automation_id": auto_id[:80],
                                "depth": depth,
                                "rect_physical": r_phys,
                                "rect_logical": r_log,
                                "center_physical": list(c_phys),
                                "center_logical": list(c_log),
                            }
                        )
                except Exception:
                    pass
                if depth < max_depth:
                    _walk(child, depth + 1)

        _walk(root_wrapper, 1)
        return {
            "ok": True,
            "hwnd": target_hwnd,
            "title": title,
            "process_name": proc_name,
            "pid": pid,
            "window_rect_physical": win_rect,
            "element_count": len(elements),
            "truncated": truncated,
            "elements": elements,
        }

    def find_elements(
        self,
        *,
        name: str | None = None,
        role: str | None = None,
        hwnd: int | None = None,
        max_depth: int = 4,
        max_elements: int = 120,
        timeout_seconds: float = 4.0,
    ) -> list[dict[str, Any]]:
        """於 UIA 樹中查詢符合名稱與角色（如 Button、Edit）的元件與矩形。"""
        tree = self.read_ui_tree(
            hwnd=hwnd,
            max_depth=max_depth,
            max_elements=max_elements,
            timeout_seconds=timeout_seconds,
        )
        if not tree.get("ok"):
            return []

        want_name = (name or "").strip().lower()
        want_role = (role or "").strip().lower().removesuffix("control")
        matched: list[dict[str, Any]] = []
        for el in tree["elements"]:
            el_name = str(el.get("name") or "").strip().lower()
            el_role = str(el.get("role") or "").strip().lower().removesuffix("control")
            if want_name and want_name not in el_name:
                continue
            if want_role and el_role != want_role:
                continue
            matched.append(el)
        return matched

    def element_from_point(self, phys_x: int, phys_y: int) -> dict[str, Any] | None:
        """透過 UIA ElementFromPoint 直接查出實體螢幕點位下的控制項與矩形。"""
        if not IS_WIN:
            raise RuntimeError("UIAAdapter 僅支援 Windows 平台")
        from pywinauto.uia_defines import IUIA
        from pywinauto.uia_element_info import UIAElementInfo

        pt = wintypes.POINT(int(phys_x), int(phys_y))
        raw_elem = IUIA().iuia.ElementFromPoint(pt)
        if raw_elem is None:
            return None
        info = UIAElementInfo(raw_elem)
        rect = info.rectangle
        r_phys = {
            "left": int(rect.left),
            "top": int(rect.top),
            "right": int(rect.right),
            "bottom": int(rect.bottom),
        }
        r_log, c_phys, c_log = _rect_to_logical_and_center(r_phys, self._profile)
        return {
            "name": str(info.name or "").strip(),
            "role": str(info.control_type or "").strip(),
            "automation_id": str(info.automation_id or "").strip(),
            "rect_physical": r_phys,
            "rect_logical": r_log,
            "center_physical": list(c_phys),
            "center_logical": list(c_log),
        }


# ---------------------------------------------------------------------------
# UIA ↔ coord_convert DPI 對齊驗證矩陣（100% / 125% / 150% ＋ 本機實機）
# ---------------------------------------------------------------------------


def evaluate_rect_alignment(
    rect_physical: Mapping[str, int],
    profile: CoordProfile,
) -> dict[str, Any]:
    """驗證 UIA 實體矩形經 coord_convert (physical→logical→physical) 往返對齊誤差。"""
    cx_p = int(round((rect_physical["left"] + rect_physical["right"]) / 2.0))
    cy_p = int(round((rect_physical["top"] + rect_physical["bottom"]) / 2.0))
    lx, ly = to_logical(cx_p, cy_p, profile=profile)
    rt_px, rt_py = to_physical(lx, ly, profile=profile)
    err_x = abs(rt_px - cx_p)
    err_y = abs(rt_py - cy_p)
    # 允許單一邏輯像素捨入半寬：ceil(dpi_scale / 2)
    tolerance_px = max(1, int(round(profile.dpi_scale / 2.0)))
    return {
        "center_physical": [cx_p, cy_p],
        "center_logical": [lx, ly],
        "roundtrip_physical": [rt_px, rt_py],
        "error_px": [err_x, err_y],
        "tolerance_px": tolerance_px,
        "aligned": err_x <= tolerance_px and err_y <= tolerance_px,
    }


def build_dpi_alignment_matrix(
    *,
    include_live: bool = True,
    live_rect: Mapping[str, int] | None = None,
) -> list[dict[str, Any]]:
    """建立 100% / 125% / 150%（模擬 profile）與本機實機 DPI 的 UIA 對齊結果表。"""
    rows: list[dict[str, Any]] = []

    # 1. 標準測試矩陣：100% / 125% / 150%（因 Windows 無法於無 RDP 下程式化熱切系統 DPI，採固定 profile 縮放模擬）
    matrix_specs = [
        ("100%", 1.0, 1920, 1080, {"left": 700, "top": 520, "right": 1220, "bottom": 560}),
        ("125%", 1.25, 2400, 1350, {"left": 875, "top": 650, "right": 1525, "bottom": 700}),
        ("150%", 1.5, 2880, 1620, {"left": 1050, "top": 780, "right": 1830, "bottom": 840}),
    ]
    for label, scale, pw, ph, rect in matrix_specs:
        prof = CoordProfile(
            screen=0,
            left=0,
            top=0,
            physical_w=pw,
            physical_h=ph,
            logical_w=int(round(pw / scale)),
            logical_h=int(round(ph / scale)),
            dpi_scale=scale,
        )
        res = evaluate_rect_alignment(rect, prof)
        rows.append(
            {
                "dpi_label": label,
                "dpi_scale": scale,
                "mode": "simulated_profile",
                "physical_res": f"{pw}x{ph}",
                "logical_res": f"{prof.logical_w}x{prof.logical_h}",
                "sample_source": "標準邏輯中心元件模擬（免切換系統 DPI）",
                **res,
                "notes": "縮放模擬驗證；實機動態切 DPI 需透過 Windows 顯示設定或 RDP 工作階段",
            }
        )

    # 2. 本機實機 Windows UIA 採樣（如本機 4K 200% DPI）
    if include_live and IS_WIN:
        try:
            live_prof = scan_profile(0)
            adapter = UIAAdapter(profile=live_prof)
            sample_rect = dict(live_rect) if live_rect is not None else None
            sample_src = "caller_supplied"
            if sample_rect is None:
                tree = adapter.read_ui_tree(max_depth=3, max_elements=30, timeout_seconds=3.0)
                if tree.get("ok") and tree["elements"]:
                    chosen = tree["elements"][0]
                    sample_rect = chosen["rect_physical"]
                    sample_src = f"live UIA ({chosen['role'] or 'Control'}: {chosen['name'][:24] or '<unnamed>'})"
                else:
                    fg = adapter.get_foreground_window()
                    if fg and fg.get("rect_physical"):
                        sample_rect = fg["rect_physical"]
                        sample_src = f"live ForegroundWindow ({fg['title'][:24]})"

            if sample_rect is not None:
                res = evaluate_rect_alignment(sample_rect, live_prof)
                # 進一步實測 ElementFromPoint 是否能回讀該實體中心點
                cx_p, cy_p = res["center_physical"]
                pt_el = adapter.element_from_point(cx_p, cy_p)
                hit_desc = (
                    f"ElementFromPoint 命中 {pt_el['role'] or 'Control'}"
                    if pt_el is not None
                    else "ElementFromPoint 未命中"
                )
                rows.append(
                    {
                        "dpi_label": f"{int(round(live_prof.dpi_scale * 100))}% (實機)",
                        "dpi_scale": live_prof.dpi_scale,
                        "mode": "live_windows_uia",
                        "physical_res": f"{live_prof.physical_w}x{live_prof.physical_h}",
                        "logical_res": f"{live_prof.logical_w}x{live_prof.logical_h}",
                        "sample_source": sample_src,
                        **res,
                        "notes": hit_desc,
                    }
                )
        except Exception as exc:
            rows.append(
                {
                    "dpi_label": "live",
                    "dpi_scale": None,
                    "mode": "live_error",
                    "physical_res": "-",
                    "logical_res": "-",
                    "sample_source": "-",
                    "center_physical": None,
                    "center_logical": None,
                    "roundtrip_physical": None,
                    "error_px": None,
                    "tolerance_px": 1,
                    "aligned": False,
                    "notes": f"實機 UIA 採樣失敗：{exc}",
                }
            )

    return rows


def format_alignment_table(rows: Sequence[Mapping[str, Any]]) -> str:
    """將 DPI 對齊矩陣格式化為 Markdown 表格。"""
    lines = [
        "| DPI | 模式 | 實體／邏輯解析度 | 實體中心 (UIA) | 換算邏輯 (`coord_convert`) | 往返誤差 (px) | 對齊 | 備註 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :---: | :--- |",
    ]
    for r in rows:
        status = "PASS" if r.get("aligned") else "FAIL"
        lines.append(
            f"| {r['dpi_label']} | {r['mode']} | {r['physical_res']} / {r['logical_res']} | "
            f"`{r['center_physical']}` | `{r['center_logical']}` | `{r['error_px']}` | {status} | {r['notes']} |"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口：提供 --inspect / --find / --dpi-matrix。"""
    ap = argparse.ArgumentParser(description="0-tokens Windows UIA PoC 轉接層")
    ap.add_argument("--inspect", action="store_true", help="讀取前景視窗與 UIA Tree")
    ap.add_argument("--find", action="store_true", help="查詢符合 --name / --role 的 UIA 元件")
    ap.add_argument("--name", default=None, help="搭配 --find 過濾元件名稱")
    ap.add_argument("--role", default=None, help="搭配 --find 過濾控制項類型（例如 Button、Edit）")
    ap.add_argument("--dpi-matrix", action="store_true", help="執行 100%/125%/150% 及實機 DPI 對齊矩陣")
    ap.add_argument("--profile", default=None, help="指定 coord_profile.json 路徑")
    ap.add_argument("--max-depth", type=int, default=4)
    ap.add_argument("--max-elements", type=int, default=80)
    ap.add_argument("--json", dest="as_json", action="store_true")
    args = ap.parse_args(argv)

    try:
        if args.dpi_matrix:
            rows = build_dpi_alignment_matrix(include_live=IS_WIN)
            if args.as_json:
                print(json.dumps({"ok": True, "matrix": rows}, ensure_ascii=False, indent=2))
            else:
                print(format_alignment_table(rows))
            return 0

        adapter = UIAAdapter(profile=args.profile)
        if args.find:
            elems = adapter.find_elements(
                name=args.name,
                role=args.role,
                max_depth=args.max_depth,
                max_elements=args.max_elements,
            )
            print(json.dumps({"ok": True, "count": len(elems), "elements": elems}, ensure_ascii=False, indent=2))
            return 0

        if args.inspect:
            tree = adapter.read_ui_tree(max_depth=args.max_depth, max_elements=args.max_elements)
            print(json.dumps(tree, ensure_ascii=False, indent=2))
            return 0

        ap.print_help()
        return 2
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
