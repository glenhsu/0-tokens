"""Pure-Python visual desktop automation engine (zero Java / zero external server).

Uses mss + OpenCV (cv2) + NumPy + pynput + Win32 ctypes for:
- Per-Monitor DPI-aware logical coordinate mapping (1920x1080 on 4K 200%)
- Fast ROI template matching with concentric expansion (1.5x -> 3x -> full screen)
- Region-constrained vertical-strip matching (eliminates sidebar/code-block false hits)
- Screen stability waiting (wait_stable)
- Keyboard / mouse input & Unicode Windows clipboard
- Extensible OCR hook for future packaging (RapidOCR / Windows OCR)
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any

import cv2
import mss
import numpy as np
from PIL import Image, ImageStat
from pynput import keyboard, mouse

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

if IS_WIN:
    import ctypes.wintypes


def enable_dpi_awareness() -> None:
    if not IS_WIN:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


enable_dpi_awareness()


KEY_NAME_MAP: dict[str, keyboard.Key] = {
    "enter": keyboard.Key.enter,
    "return": keyboard.Key.enter,
    "esc": keyboard.Key.esc,
    "escape": keyboard.Key.esc,
    "tab": keyboard.Key.tab,
    "space": keyboard.Key.space,
    "backspace": keyboard.Key.backspace,
    "delete": keyboard.Key.delete,
    # pynput on macOS has no Key.insert (Windows/Linux only) — guard it so the
    # module imports cleanly on Mac; recordings using "insert" simply won't map.
    **({"insert": keyboard.Key.insert} if hasattr(keyboard.Key, "insert") else {}),
    "home": keyboard.Key.home,
    "end": keyboard.Key.end,
    "pageup": keyboard.Key.page_up,
    "pagedown": keyboard.Key.page_down,
    "up": keyboard.Key.up,
    "down": keyboard.Key.down,
    "left": keyboard.Key.left,
    "right": keyboard.Key.right,
    "f1": keyboard.Key.f1,
    "f2": keyboard.Key.f2,
    "f3": keyboard.Key.f3,
    "f4": keyboard.Key.f4,
    "f5": keyboard.Key.f5,
    "f6": keyboard.Key.f6,
    "f7": keyboard.Key.f7,
    "f8": keyboard.Key.f8,
    "f9": keyboard.Key.f9,
    "f10": keyboard.Key.f10,
    "f11": keyboard.Key.f11,
    "f12": keyboard.Key.f12,
}

MODIFIER_NAME_MAP: dict[str, keyboard.Key] = {
    "ctrl": keyboard.Key.ctrl_l,
    "control": keyboard.Key.ctrl_l,
    "alt": keyboard.Key.alt_l,
    "opt": keyboard.Key.alt_l,
    "option": keyboard.Key.alt_l,
    "shift": keyboard.Key.shift_l,
    "win": keyboard.Key.cmd,
    "meta": keyboard.Key.cmd,
    "cmd": keyboard.Key.cmd,
    "command": keyboard.Key.cmd,
}

_CROSS_PLATFORM_CMD_KEYS = {
    "a", "c", "v", "x", "z", "y", "s", "f", "l", "t", "w", "n", "r", "p",
}


def get_paste_modifier() -> str:
    return "cmd" if IS_MAC else "ctrl"


def translate_shortcut_for_os(
    key: str,
    modifiers: list[str] | None = None,
    target_os: str | None = None,
) -> tuple[str, list[str]]:
    """Automatically map common Windows <-> macOS shortcuts so workflows are cross-platform."""
    os_name = target_os or ("darwin" if IS_MAC else ("win32" if IS_WIN else sys.platform))
    k = key.strip().lower()
    mods = [m.strip().lower() for m in (modifiers or []) if m and m.strip()]
    mod_set = set(mods)

    if os_name == "darwin":
        if mod_set == {"alt"} and k == "f4":
            return "q", ["cmd"]
        if mod_set == {"alt"} and k == "space":
            return "space", ["cmd"]
        if not mods and k == "end":
            return "down", ["cmd"]
        if not mods and k == "home":
            return "up", ["cmd"]
        if ("ctrl" in mod_set or "control" in mod_set) and k in _CROSS_PLATFORM_CMD_KEYS:
            mapped = ["cmd" if m in ("ctrl", "control") else m for m in mods]
            return k, mapped
        mapped = ["cmd" if m in ("win", "meta", "command") else ("alt" if m in ("opt", "option") else m) for m in mods]
        return k, mapped

    if os_name == "win32":
        if mod_set == {"cmd"} and k == "q":
            return "f4", ["alt"]
        if ("cmd" in mod_set or "command" in mod_set or "meta" in mod_set) and k in _CROSS_PLATFORM_CMD_KEYS:
            mapped = ["ctrl" if m in ("cmd", "command", "meta") else m for m in mods]
            return k, mapped
        mapped = ["alt" if m in ("opt", "option") else m for m in mods]
        return k, mapped

    return k, mods


def move_path_to_trash(target: Path) -> None:
    """Safely move a file or directory to OS Trash / Recycle Bin (never permanently delete)."""
    if not target.exists():
        return
    if IS_WIN:
        resolved = str(target.resolve()).replace("'", "''")
        method = "DeleteDirectory" if target.is_dir() else "DeleteFile"
        ps = (
            "Add-Type -AssemblyName Microsoft.VisualBasic; "
            f"$t = (Resolve-Path -LiteralPath '{resolved}').ProviderPath; "
            f"[Microsoft.VisualBasic.FileIO.FileSystem]::{method}($t, 'OnlyErrorDialogs', 'SendToRecycleBin')"
        )
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "無法移至資源回收筒")
        return

    if IS_MAC:
        posix = str(target.resolve()).replace("\\", "\\\\").replace('"', '\\"')
        script = f'tell application "Finder" to delete POSIX file "{posix}"'
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "無法移至 macOS 垃圾桶")
        return

    # Linux fallback via gio trash
    proc = subprocess.run(["gio", "trash", str(target.resolve())], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "無法移至系統垃圾桶")


def get_monitor_dpi_scale(left: int, top: int, width: int, height: int) -> float:
    if IS_WIN:
        try:
            MONITOR_DEFAULTTONEAREST = 2
            MDT_EFFECTIVE_DPI = 0
            pt = ctypes.wintypes.POINT(left + width // 2, top + height // 2)
            hmon = ctypes.windll.user32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
            dpi_x = ctypes.c_uint()
            dpi_y = ctypes.c_uint()
            hr = ctypes.windll.shcore.GetDpiForMonitor(
                hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)
            )
            if hr == 0 and dpi_x.value > 0:
                return round(dpi_x.value / 96.0, 3)
        except Exception:
            pass
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
            if dpi > 0:
                return round(dpi / 96.0, 3)
        except Exception:
            pass
        return 1.0
    if IS_MAC:
        try:
            with mss.MSS() as sct:
                probe = sct.grab({"left": left, "top": top, "width": 2, "height": 2})
                if probe.size[0] >= 2:
                    return round(probe.size[0] / 2.0, 3)
        except Exception:
            pass
    return 1.0


def get_system_dpi_scale() -> float:
    if IS_WIN:
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
            if dpi > 0:
                return round(dpi / 96.0, 3)
        except Exception:
            pass
        return 1.0
    if IS_MAC:
        try:
            with mss.MSS() as sct:
                m0 = sct.monitors[1]
                return get_monitor_dpi_scale(m0["left"], m0["top"], m0["width"], m0["height"])
        except Exception:
            pass
    return 1.0


def set_clipboard_text(text: str) -> None:
    """Copy Unicode text to the OS clipboard (Win32 on Windows, pbcopy on macOS)."""
    if IS_MAC:
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
        return
    if not IS_WIN:
        subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), check=False)
        return

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_bool
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_bool

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool

    encoded = text.encode("utf-16-le") + b"\x00\x00"
    for _ in range(8):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("Failed to open Windows clipboard")

    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            raise MemoryError("GlobalAlloc failed")
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            raise RuntimeError("GlobalLock failed")
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            raise RuntimeError("SetClipboardData failed")
    finally:
        user32.CloseClipboard()


def get_clipboard_text() -> str:
    """Read Unicode text from the OS clipboard (Win32 on Windows, pbpaste on macOS)."""
    if IS_MAC:
        try:
            proc = subprocess.run(["pbpaste"], capture_output=True, check=False)
            return proc.stdout.decode("utf-8", errors="replace")
        except Exception:
            return ""
    if not IS_WIN:
        try:
            proc = subprocess.run(["xclip", "-selection", "clipboard", "-o"], capture_output=True, check=False)
            return proc.stdout.decode("utf-8", errors="replace")
        except Exception:
            return ""

    CF_UNICODETEXT = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_bool
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool

    for _ in range(8):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        return ""
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(h)
    except Exception:
        return ""
    finally:
        user32.CloseClipboard()


def template_has_features(path: Path) -> bool:
    img = Image.open(path).convert("RGB")
    stat = ImageStat.Stat(img)
    return max(stat.stddev) >= 8.0


def load_template_bgr(path: Path) -> np.ndarray:
    """Load an image file (including Unicode paths on Windows) as OpenCV BGR."""
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"Failed to decode template image: {path}")
    return img


class PurePythonVisionEngine:
    """Fast, pure-Python desktop perception and input controller."""

    def __init__(self) -> None:
        self._sct = mss.MSS()
        self._mouse = mouse.Controller()
        self._keyboard = keyboard.Controller()
        self._monitors: list[dict[str, Any]] = []
        self._template_cache: dict[tuple[str, float, float], np.ndarray] = {}
        self.refresh_monitors()

    def __enter__(self) -> "PurePythonVisionEngine":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._sct.close()
        except Exception:
            pass

    def refresh_monitors(self) -> None:
        mons: list[dict[str, Any]] = []
        for idx, m in enumerate(self._sct.monitors[1:]):
            scale = get_monitor_dpi_scale(m["left"], m["top"], m["width"], m["height"])
            if IS_MAC:
                # On macOS, mss monitor width/height are already in logical points; raw grab is scale x
                lw, lh = int(m["width"]), int(m["height"])
                pw, ph = int(round(lw * scale)), int(round(lh * scale))
            else:
                pw, ph = int(m["width"]), int(m["height"])
                lw, lh = int(round(pw / scale)), int(round(ph / scale))
            mons.append(
                {
                    "screen": idx,
                    "left": int(m["left"]),
                    "top": int(m["top"]),
                    "physical_width": pw,
                    "physical_height": ph,
                    "logical_width": lw,
                    "logical_height": lh,
                    "dpi_scale": float(scale),
                }
            )
        self._monitors = mons

    def get_monitor(self, screen: int = 0) -> dict[str, Any]:
        if 0 <= screen < len(self._monitors):
            return self._monitors[screen]
        return self._monitors[0]

    def logical_to_physical(self, lx: int, ly: int, screen: int = 0) -> tuple[int, int]:
        m = self.get_monitor(screen)
        if IS_MAC:
            return int(round(m["left"] + lx)), int(round(m["top"] + ly))
        px = int(round(m["left"] + lx * m["dpi_scale"]))
        py = int(round(m["top"] + ly * m["dpi_scale"]))
        return px, py

    def grab_logical_bgr(
        self,
        region: dict[str, int] | None = None,
        screen: int = 0,
    ) -> tuple[np.ndarray, int, int]:
        """Capture a logical screen region and return (bgr_array, origin_lx, origin_ly)."""
        m = self.get_monitor(screen)
        scale = m["dpi_scale"]
        lw, lh = m["logical_width"], m["logical_height"]

        if region is None:
            rx, ry, rw, rh = 0, 0, lw, lh
        else:
            rx = max(0, min(lw - 1, int(region["x"])))
            ry = max(0, min(lh - 1, int(region["y"])))
            rx2 = max(rx + 1, min(lw, int(region["x"] + region["width"])))
            ry2 = max(ry + 1, min(lh, int(region["y"] + region["height"])))
            rw, rh = rx2 - rx, ry2 - ry

        if IS_MAC:
            box = {
                "left": int(m["left"] + rx),
                "top": int(m["top"] + ry),
                "width": max(1, int(rw)),
                "height": max(1, int(rh)),
            }
        else:
            box = {
                "left": int(round(m["left"] + rx * scale)),
                "top": int(round(m["top"] + ry * scale)),
                "width": max(1, int(round(rw * scale))),
                "height": max(1, int(round(rh * scale))),
            }
        raw = self._sct.grab(box)
        arr = np.asarray(raw, dtype=np.uint8)[:, :, :3]  # BGRA -> BGR
        if arr.shape[1] != rw or arr.shape[0] != rh:
            arr = cv2.resize(arr, (rw, rh), interpolation=cv2.INTER_AREA)
        return arr, rx, ry

    def screenshot(
        self,
        save_to: Path | None = None,
        region: dict[str, int] | None = None,
        screen: int = 0,
    ) -> dict[str, Any]:
        bgr, rx, ry = self.grab_logical_bgr(region=region, screen=screen)
        h, w = bgr.shape[:2]
        if save_to is not None:
            save_to.parent.mkdir(parents=True, exist_ok=True)
            ok, buf = cv2.imencode(".png", bgr)
            if ok:
                save_to.write_bytes(buf.tobytes())
        return {"width": w, "height": h, "x": rx, "y": ry}

    def _get_template_bgr(self, path: Path, scale_x: float = 1.0, scale_y: float = 1.0) -> np.ndarray:
        key = (str(path.resolve()), round(scale_x, 2), round(scale_y, 2))
        cached = self._template_cache.get(key)
        if cached is not None:
            return cached
        bgr = load_template_bgr(path)
        if abs(scale_x - 1.0) >= 0.05 or abs(scale_y - 1.0) >= 0.05:
            nh = max(8, int(round(bgr.shape[0] / scale_y)))
            nw = max(8, int(round(bgr.shape[1] / scale_x)))
            bgr = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA)
        self._template_cache[key] = bgr
        return bgr

    def find_image(
        self,
        template_path: Path,
        similarity: float = 0.78,
        region: dict[str, int] | None = None,
        screen: int = 0,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
    ) -> dict[str, Any]:
        """Match a template inside a logical region (or full screen) using OpenCV."""
        tpl = self._get_template_bgr(template_path, scale_x=scale_x, scale_y=scale_y)
        th, tw = tpl.shape[:2]
        frame, ox, oy = self.grab_logical_bgr(region=region, screen=screen)
        fh, fw = frame.shape[:2]
        if fh < th or fw < tw:
            return {"found": False, "score": 0.0}

        # 2-stage coarse-to-fine fast search on large canvases (~25ms vs ~120ms, exact full-res verification)
        if fw >= 900 and fh >= 500 and tw >= 16 and th >= 16:
            f_half = cv2.resize(frame, (fw // 2, fh // 2), interpolation=cv2.INTER_AREA)
            t_half = cv2.resize(tpl, (max(8, tw // 2), max(8, th // 2)), interpolation=cv2.INTER_AREA)
            if f_half.shape[0] >= t_half.shape[0] and f_half.shape[1] >= t_half.shape[1]:
                coarse = cv2.matchTemplate(f_half, t_half, cv2.TM_CCOEFF_NORMED)
                coarse_floor = max(0.40, similarity - 0.24)
                best_verified_score = -1.0
                best_verified_loc: tuple[int, int] | None = None
                work = coarse.copy()
                suppress_r = max(4, min(t_half.shape[0], t_half.shape[1]) // 2)

                for _ in range(5):
                    _, c_val, _, c_loc = cv2.minMaxLoc(work)
                    c_score = float(c_val)
                    if c_score < coarse_floor:
                        break
                    est_x = int(c_loc[0]) * 2
                    est_y = int(c_loc[1]) * 2
                    pad = 14
                    rx1 = max(0, est_x - pad)
                    ry1 = max(0, est_y - pad)
                    rx2 = min(fw, est_x + tw + pad)
                    ry2 = min(fh, est_y + th + pad)
                    patch = frame[ry1:ry2, rx1:rx2]
                    if patch.shape[0] >= th and patch.shape[1] >= tw:
                        fine = cv2.matchTemplate(patch, tpl, cv2.TM_CCOEFF_NORMED)
                        _, f_val, _, f_loc = cv2.minMaxLoc(fine)
                        f_score = float(f_val)
                        if f_score > best_verified_score:
                            best_verified_score = f_score
                            best_verified_loc = (rx1 + int(f_loc[0]), ry1 + int(f_loc[1]))
                        if f_score >= similarity:
                            fx = ox + rx1 + int(f_loc[0])
                            fy = oy + ry1 + int(f_loc[1])
                            return {
                                "found": True,
                                "score": f_score,
                                "x": fx,
                                "y": fy,
                                "width": tw,
                                "height": th,
                                "cx": int(round(fx + tw / 2)),
                                "cy": int(round(fy + th / 2)),
                            }
                    # Suppress this coarse peak neighborhood and check next candidate
                    sy1 = max(0, int(c_loc[1]) - suppress_r)
                    sy2 = min(work.shape[0], int(c_loc[1]) + suppress_r + 1)
                    sx1 = max(0, int(c_loc[0]) - suppress_r)
                    sx2 = min(work.shape[1], int(c_loc[0]) + suppress_r + 1)
                    work[sy1:sy2, sx1:sx2] = -1.0

                if best_verified_score >= 0.0:
                    return {"found": False, "score": best_verified_score}
                _, raw_cmax, _, _ = cv2.minMaxLoc(coarse)
                return {"found": False, "score": float(raw_cmax)}

        res = cv2.matchTemplate(frame, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        score = float(max_val)
        if score >= similarity:
            fx = ox + int(max_loc[0])
            fy = oy + int(max_loc[1])
            return {
                "found": True,
                "score": score,
                "x": fx,
                "y": fy,
                "width": tw,
                "height": th,
                "cx": int(round(fx + tw / 2)),
                "cy": int(round(fy + th / 2)),
            }
        return {"found": False, "score": score}

    def find_image_concentric(
        self,
        template_path: Path,
        expected_x: int,
        expected_y: int,
        similarity: float = 0.75,
        screen: int = 0,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
        max_drift: int = 280,
    ) -> dict[str, Any]:
        """Fast concentric ROI search: 1.5x box -> 3x box -> full screen with drift guard."""
        tpl = self._get_template_bgr(template_path, scale_x=scale_x, scale_y=scale_y)
        th, tw = tpl.shape[:2]
        m = self.get_monitor(screen)
        lw, lh = m["logical_width"], m["logical_height"]

        rings = [
            (max(int(tw * 1.5), tw + 90), max(int(th * 1.5), th + 90)),
            (max(int(tw * 3.0), tw + 240), max(int(th * 3.0), th + 240)),
        ]
        for rw, rh in rings:
            rx = max(0, expected_x - rw // 2)
            ry = max(0, expected_y - rh // 2)
            rx2 = min(lw, rx + rw)
            ry2 = min(lh, ry + rh)
            hit = self.find_image(
                template_path=template_path,
                similarity=similarity,
                region={"x": rx, "y": ry, "width": rx2 - rx, "height": ry2 - ry},
                screen=screen,
                scale_x=scale_x,
                scale_y=scale_y,
            )
            if hit.get("found"):
                hit["ring"] = f"{rw}x{rh}"
                return hit

        hit = self.find_image(
            template_path=template_path,
            similarity=similarity,
            region=None,
            screen=screen,
            scale_x=scale_x,
            scale_y=scale_y,
        )
        if hit.get("found"):
            drift = ((hit["cx"] - expected_x) ** 2 + (hit["cy"] - expected_y) ** 2) ** 0.5
            hit["drift"] = drift
            if max_drift > 0 and drift > max_drift:
                hit["found"] = False
                hit["rejected_drift"] = True
        return hit

    def wait_for_image(
        self,
        template_path: Path,
        similarity: float = 0.75,
        timeout: float = 4.0,
        region: dict[str, int] | None = None,
        expected_xy: tuple[int, int] | None = None,
        max_drift: int = 280,
        screen: int = 0,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, timeout)
        last: dict[str, Any] = {"found": False, "score": 0.0}
        while True:
            if region is not None:
                last = self.find_image(
                    template_path,
                    similarity=similarity,
                    region=region,
                    screen=screen,
                    scale_x=scale_x,
                    scale_y=scale_y,
                )
            elif expected_xy is not None:
                last = self.find_image_concentric(
                    template_path,
                    expected_x=expected_xy[0],
                    expected_y=expected_xy[1],
                    similarity=similarity,
                    screen=screen,
                    scale_x=scale_x,
                    scale_y=scale_y,
                    max_drift=max_drift,
                )
            else:
                last = self.find_image(
                    template_path,
                    similarity=similarity,
                    region=None,
                    screen=screen,
                    scale_x=scale_x,
                    scale_y=scale_y,
                )
            if last.get("found"):
                return last
            if time.monotonic() >= deadline:
                return last
            time.sleep(0.15)

    def region_digest(self, region: dict[str, int], screen: int = 0) -> str:
        bgr, _, _ = self.grab_logical_bgr(region=region, screen=screen)
        return hashlib.sha1(bgr.tobytes()).hexdigest()

    def wait_for_stable(
        self,
        region: dict[str, int],
        settle_window_ms: int = 1200,
        timeout_ms: int = 15000,
        poll_interval_ms: int = 180,
        min_pixel_delta: int = 25000,
        screen: int = 0,
        abort_event: Any = None,
    ) -> bool:
        start = time.monotonic()
        deadline = start + timeout_ms / 1000.0
        prev, _, _ = self.grab_logical_bgr(region=region, screen=screen)
        stable_since = time.monotonic()

        while time.monotonic() < deadline:
            if abort_event is not None and abort_event.is_set():
                return False
            time.sleep(poll_interval_ms / 1000.0)
            if abort_event is not None and abort_event.is_set():
                return False
            cur, _, _ = self.grab_logical_bgr(region=region, screen=screen)
            if cur.shape == prev.shape:
                diff = int(np.abs(cur.astype(np.int16) - prev.astype(np.int16)).sum())
            else:
                diff = min_pixel_delta + 1
            if diff <= min_pixel_delta:
                if (time.monotonic() - stable_since) * 1000.0 >= settle_window_ms:
                    return True
            else:
                stable_since = time.monotonic()
                prev = cur
        return False

    # ---- Input actions ----
    def move_to(self, lx: int, ly: int, screen: int = 0) -> None:
        px, py = self.logical_to_physical(lx, ly, screen=screen)
        if IS_WIN:
            ctypes.windll.user32.SetCursorPos(px, py)
        else:
            self._mouse.position = (px, py)
        time.sleep(0.02)

    def hover(self, lx: int, ly: int, hold_ms: int = 300, screen: int = 0) -> None:
        self.move_to(lx, ly, screen=screen)
        if hold_ms > 0:
            time.sleep(hold_ms / 1000.0)

    def drag_drop(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        button: str = "left",
        duration_ms: int = 450,
        screen: int = 0,
    ) -> None:
        btn = mouse.Button.right if button == "right" else mouse.Button.left
        self.move_to(x1, y1, screen=screen)
        time.sleep(0.04)
        self._mouse.press(btn)
        try:
            steps = max(8, min(40, int(max(100, duration_ms) / 20)))
            step_sleep = max(0.008, (duration_ms / 1000.0) / steps)
            for i in range(1, steps + 1):
                t = i / steps
                cx = int(round(x1 + (x2 - x1) * t))
                cy = int(round(y1 + (y2 - y1) * t))
                px, py = self.logical_to_physical(cx, cy, screen=screen)
                if IS_WIN:
                    ctypes.windll.user32.SetCursorPos(px, py)
                else:
                    self._mouse.position = (px, py)
                time.sleep(step_sleep)
            time.sleep(0.04)
        finally:
            self._mouse.release(btn)

    def focus_window(self, title_contains: str, maximize: bool = False) -> dict[str, Any]:
        """Find first visible window matching title_contains and bring it to foreground (Win & macOS)."""
        needle = title_contains.strip().lower()
        if not needle:
            return {"found": False, "title": ""}

        if IS_MAC:
            safe_q = title_contains.strip().replace("\\", "\\\\").replace('"', '\\"')
            max_block = (
                'tell application "Finder" to set b to bounds of window of desktop\n'
                'try\nset position of front window of targetProc to {0, 25}\n'
                'set size of front window of targetProc to {item 3 of b, (item 4 of b) - 25}\nend try\n'
                if maximize
                else ""
            )
            script = f'''
set q to "{safe_q}"
tell application "System Events"
    set targetProc to missing value
    set matchedName to ""
    repeat with p in (every application process whose background only is false)
        set pname to name of p
        if pname contains q then
            set targetProc to p
            set matchedName to pname
            exit repeat
        end if
        try
            repeat with w in windows of p
                if (name of w) contains q then
                    set targetProc to p
                    set matchedName to (name of w)
                    exit repeat
                end if
            end repeat
        end try
        if targetProc is not missing value then exit repeat
    end repeat
    if targetProc is missing value then return ""
    set frontmost of targetProc to true
    {max_block}
    return matchedName
end tell
'''
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, check=False)
            found_title = proc.stdout.strip()
            if found_title:
                time.sleep(0.18)
                return {"found": True, "title": found_title}
            return {"found": False, "title": ""}

        if not IS_WIN:
            return {"found": False, "title": ""}

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        matches: list[tuple[int, str]] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
            if needle in title.lower():
                matches.append((hwnd, title))
                return False
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not matches:
            return {"found": False, "title": ""}

        hwnd, title = matches[0]
        SW_RESTORE = 9
        SW_MAXIMIZE = 3
        if maximize:
            user32.ShowWindow(hwnd, SW_MAXIMIZE)
        elif user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)

        # Reliable foreground switch across threads
        fg_hwnd = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        attached = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        time.sleep(0.15)
        return {"found": True, "hwnd": int(hwnd), "title": title}

    def open_target(self, target: str, mode: str = "auto") -> dict[str, Any]:
        """Open a URL in default browser or launch a local program/file (Win & macOS)."""
        raw = target.strip()
        if not raw:
            return {"ok": False, "error": "目標路徑或網址不可為空"}
        is_url = mode == "open_url" or raw.lower().startswith(("http://", "https://"))
        if is_url:
            url = raw if raw.lower().startswith(("http://", "https://")) else "https://" + raw
            if IS_MAC:
                subprocess.Popen(["open", url])
            else:
                webbrowser.open(url)
            return {"ok": True, "mode": "open_url", "target": url}
        if IS_MAC:
            # If user passed a Mac app name like "Google Chrome" or "Safari", use `open -a`
            if "/" not in raw and not raw.startswith("."):
                subprocess.Popen(["open", "-a", raw])
            else:
                subprocess.Popen(["open", os.path.expanduser(raw)])
            return {"ok": True, "mode": "launch_app", "target": raw}
        try:
            os.startfile(raw)  # type: ignore[attr-defined]
            return {"ok": True, "mode": "launch_app", "target": raw}
        except Exception:
            subprocess.Popen(raw, shell=True)
            return {"ok": True, "mode": "launch_app", "target": raw}

    def click(self, lx: int, ly: int, button: str = "left", screen: int = 0) -> None:
        self.move_to(lx, ly, screen=screen)
        if button == "right":
            self._mouse.click(mouse.Button.right, 1)
        elif button == "double":
            self._mouse.click(mouse.Button.left, 2)
        elif button == "middle":
            self._mouse.click(mouse.Button.middle, 1)
        else:
            self._mouse.click(mouse.Button.left, 1)

    def scroll(
        self,
        direction: str = "down",
        steps: int = 3,
        lx: int | None = None,
        ly: int | None = None,
        screen: int = 0,
    ) -> None:
        if lx is not None and ly is not None:
            self.move_to(lx, ly, screen=screen)
        delta = max(1, int(steps))
        dy = delta if direction == "up" else -delta
        self._mouse.scroll(0, dy)

    def type_text(self, text: str) -> None:
        self._keyboard.type(text)

    def key_combo(
        self,
        key: str,
        modifiers: list[str] | None = None,
        auto_translate: bool = True,
    ) -> None:
        if auto_translate:
            k_lower, norm_mods = translate_shortcut_for_os(key, modifiers)
        else:
            k_lower = key.lower()
            norm_mods = [m.lower() for m in (modifiers or [])]
        mods = [MODIFIER_NAME_MAP[m] for m in norm_mods if m in MODIFIER_NAME_MAP]
        target_key: keyboard.Key | str = KEY_NAME_MAP.get(k_lower, k_lower)

        for m in mods:
            self._keyboard.press(m)
            time.sleep(0.015)
        try:
            self._keyboard.press(target_key)
            time.sleep(0.025)
            self._keyboard.release(target_key)
        finally:
            for m in reversed(mods):
                time.sleep(0.015)
                self._keyboard.release(m)
