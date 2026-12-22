#!/usr/bin/env python3
"""0-tokens 固定式座標轉換器（Per-Monitor DPI Aware v2 座標接地）。

參考設計：OpenAI Skydive 與 UpDive-Skydive-Antigravity 的宣告式螢幕 profile
與固定式座標換算，有 profile 時絕不做動態猜測，讓外部工具（OCR、模板體檢、
人工除錯）可在截圖像素、邏輯座標與 OS 實體桌面座標之間進行可驗證的固定映射。

支援功能：
  1. 讀取固定 profile（預設 scripts/coord_profile.json）與 --scan 掃描草稿
  2. 可 import 的轉換函式：to_logical / to_physical / 四向互轉 / 批次轉換
  3. CLI：px2logical、logical2px、logical2physical、physical2logical（支援 --json、--profile）
  4. --verify x y [x y ...]：截圖並於轉換座標繪製十字標記存成 verify.png
  5. --calibrate x y [--actual ax ay] [--fix]：量測偏移並將校正值寫回 origin_correction
  6. --check-workflow <workflow.json>：Preflight 比對工作流座標體系與固定 profile
"""

from __future__ import annotations

import argparse
import ctypes
from datetime import datetime
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

if IS_WIN:
    import ctypes.wintypes

# 預設固定 profile 路徑（與本腳本同目錄）
DEFAULT_PROFILE_PATH = Path(__file__).resolve().parent / "coord_profile.json"

# 支援的四向轉換名稱
FOUR_WAY_MODES = (
    "px2logical",
    "logical2px",
    "logical2physical",
    "physical2logical",
)


@dataclass(frozen=True)
class CoordProfile:
    """宣告式螢幕座標 profile（固定轉換參數，不做執行期猜測）。"""

    screen: int
    left: int
    top: int
    physical_w: int
    physical_h: int
    logical_w: int
    logical_h: int
    dpi_scale: float
    origin_dx: int = 0
    origin_dy: int = 0
    version: str | None = None

    def __post_init__(self) -> None:
        if self.dpi_scale <= 0:
            raise ValueError(f"dpi_scale 必須大於 0，目前為 {self.dpi_scale}")
        if self.physical_w <= 0 or self.physical_h <= 0:
            raise ValueError(
                f"physical 寬高必須大於 0，目前為 ({self.physical_w}, {self.physical_h})"
            )
        if self.logical_w <= 0 or self.logical_h <= 0:
            raise ValueError(
                f"logical 寬高必須大於 0，目前為 ({self.logical_w}, {self.logical_h})"
            )

    @property
    def effective_left(self) -> int:
        """套用 origin_correction 後的實體桌面原點 X。"""
        return self.left + self.origin_dx

    @property
    def effective_top(self) -> int:
        """套用 origin_correction 後的實體桌面原點 Y。"""
        return self.top + self.origin_dy

    def with_origin_correction(self, dx: int, dy: int) -> CoordProfile:
        """回傳套用新 origin_correction 的新 profile 物件。"""
        return CoordProfile(
            screen=self.screen,
            left=self.left,
            top=self.top,
            physical_w=self.physical_w,
            physical_h=self.physical_h,
            logical_w=self.logical_w,
            logical_h=self.logical_h,
            dpi_scale=self.dpi_scale,
            origin_dx=int(dx),
            origin_dy=int(dy),
            version=self.version,
        )

    def to_dict(self) -> dict[str, Any]:
        """序列化為與 coord_profile.json 一致的字典格式。"""
        out: dict[str, Any] = {}
        if self.version is not None:
            out["version"] = self.version
        out.update(
            {
                "screen": int(self.screen),
                "left": int(self.left),
                "top": int(self.top),
                "physical": {"w": int(self.physical_w), "h": int(self.physical_h)},
                "logical": {"w": int(self.logical_w), "h": int(self.logical_h)},
                "dpi_scale": float(self.dpi_scale),
                "origin_correction": {"dx": int(self.origin_dx), "dy": int(self.origin_dy)},
            }
        )
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CoordProfile:
        """從字典建立並驗證 CoordProfile。"""
        try:
            physical = data["physical"]
            logical = data["logical"]
            origin_corr = data.get("origin_correction") or {"dx": 0, "dy": 0}
            raw_ver = data.get("version")
            ver_str = str(raw_ver).strip() if raw_ver is not None and str(raw_ver).strip() else None
            return cls(
                screen=int(data.get("screen", 0)),
                left=int(data["left"]),
                top=int(data["top"]),
                physical_w=int(physical["w"]),
                physical_h=int(physical["h"]),
                logical_w=int(logical["w"]),
                logical_h=int(logical["h"]),
                dpi_scale=float(data["dpi_scale"]),
                origin_dx=int(origin_corr.get("dx", 0)),
                origin_dy=int(origin_corr.get("dy", 0)),
                version=ver_str,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"coord_profile 格式錯誤：{exc}") from exc


ProfileInput = CoordProfile | Mapping[str, Any] | str | Path | None


def load_profile(path: str | Path | None = None) -> CoordProfile:
    """從 JSON 檔載入固定式座標 profile；檔案不存在時直接報錯而不猜測。"""
    target = Path(path) if path is not None else DEFAULT_PROFILE_PATH
    if not target.is_file():
        raise FileNotFoundError(
            f"找不到座標 profile：{target}。請先建立檔案或執行 --scan 產生草稿。"
        )
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        raise ValueError(f"coord_profile 根節點必須是 JSON 物件：{target}")
    return CoordProfile.from_dict(data)


def save_profile(profile: CoordProfile, path: str | Path | None = None) -> Path:
    """將 CoordProfile 以標準縮排格式寫回 JSON 檔。"""
    target = Path(path) if path is not None else DEFAULT_PROFILE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(profile.to_dict(), ensure_ascii=False, indent=2) + "\n"
    target.write_text(content, encoding="utf-8")
    return target


def get_profile_version(
    path: str | Path | None = None,
    profile: CoordProfile | None = None,
) -> str:
    """取得 profile 版次標記：優先回傳 JSON 的 version 欄位，否則回傳檔案 mtime。"""
    target = Path(path) if path is not None else DEFAULT_PROFILE_PATH
    prof = profile
    if prof is None and target.is_file():
        prof = load_profile(target)
    if prof is not None and prof.version:
        return prof.version
    if target.is_file():
        ts = datetime.fromtimestamp(target.stat().st_mtime).strftime("%Y-%m-%dT%H:%M:%S")
        return f"mtime:{ts}"
    return "unknown"


def _resolve_profile(profile: ProfileInput) -> CoordProfile:
    """將各種型別的 profile 參數解析為 CoordProfile。"""
    if profile is None:
        return load_profile(DEFAULT_PROFILE_PATH)
    if isinstance(profile, CoordProfile):
        return profile
    if isinstance(profile, (str, Path)):
        return load_profile(profile)
    if isinstance(profile, Mapping):
        return CoordProfile.from_dict(profile)
    raise TypeError(f"不支援的 profile 型別：{type(profile).__name__}")


def _resolve_px_scale(
    prof: CoordProfile,
    image_size: tuple[int, int] | None = None,
) -> tuple[float, float]:
    """計算截圖像素與邏輯座標間的固定比例 (scale_x, scale_y)。"""
    if image_size is not None:
        img_w, img_h = image_size
        if img_w <= 0 or img_h <= 0:
            raise ValueError(f"image_size 必須為正整數，目前為 {image_size}")
        return img_w / prof.logical_w, img_h / prof.logical_h
    return prof.dpi_scale, prof.dpi_scale


# ---------------------------------------------------------------------------
# 核心單點轉換函式（可 import）
# ---------------------------------------------------------------------------


def logical_to_physical(
    lx: float,
    ly: float,
    profile: ProfileInput = None,
    *,
    apply_correction: bool = True,
) -> tuple[int, int]:
    """邏輯座標 (lx, ly) → OS 實體桌面座標 (phys_x, phys_y)。

    對齊 vision_engine.PurePythonVisionEngine.logical_to_physical 公式，
    並於 apply_correction=True 時套用固定式 origin_correction (dx, dy)。
    """
    prof = _resolve_profile(profile)
    origin_x = prof.effective_left if apply_correction else prof.left
    origin_y = prof.effective_top if apply_correction else prof.top
    phys_x = int(round(origin_x + lx * prof.dpi_scale))
    phys_y = int(round(origin_y + ly * prof.dpi_scale))
    return phys_x, phys_y


def physical_to_logical(
    px: float,
    py: float,
    profile: ProfileInput = None,
    *,
    apply_correction: bool = True,
) -> tuple[int, int]:
    """OS 實體桌面座標 (px, py) → 邏輯座標 (lx, ly)。"""
    prof = _resolve_profile(profile)
    origin_x = prof.effective_left if apply_correction else prof.left
    origin_y = prof.effective_top if apply_correction else prof.top
    lx = int(round((px - origin_x) / prof.dpi_scale))
    ly = int(round((py - origin_y) / prof.dpi_scale))
    return lx, ly


def to_physical(
    lx: float,
    ly: float,
    profile: ProfileInput = None,
    *,
    apply_correction: bool = True,
) -> tuple[int, int]:
    """規格主介面：邏輯座標 (lx, ly) → OS 實體桌面座標（含 origin_correction）。"""
    return logical_to_physical(lx, ly, profile=profile, apply_correction=apply_correction)


def to_logical(
    px: float,
    py: float,
    profile: ProfileInput = None,
    *,
    apply_correction: bool = True,
) -> tuple[int, int]:
    """規格主介面：OS 實體桌面座標 (px, py) → 邏輯座標（含 origin_correction）。"""
    return physical_to_logical(px, py, profile=profile, apply_correction=apply_correction)


def px_to_logical(
    px: float,
    py: float,
    profile: ProfileInput = None,
    *,
    image_size: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """單一螢幕截圖像素 (px, py，以該螢幕左上角為原點) → 邏輯座標 (lx, ly)。

    預設對應螢幕實體解析度（3840×2160）；若截圖以其他解析度存檔（例如
    recordings/last_error.png 為 1920×1080），可傳入 image_size=(w, h)。
    """
    prof = _resolve_profile(profile)
    scale_x, scale_y = _resolve_px_scale(prof, image_size=image_size)
    return int(round(px / scale_x)), int(round(py / scale_y))


def logical_to_px(
    lx: float,
    ly: float,
    profile: ProfileInput = None,
    *,
    image_size: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """邏輯座標 (lx, ly) → 單一螢幕截圖像素 (px, py，以該螢幕左上角為原點)。"""
    prof = _resolve_profile(profile)
    scale_x, scale_y = _resolve_px_scale(prof, image_size=image_size)
    return int(round(lx * scale_x)), int(round(ly * scale_y))


# ---------------------------------------------------------------------------
# 批次轉換函式（list 進出）
# ---------------------------------------------------------------------------


def to_physical_batch(
    points: Sequence[tuple[float, float]],
    profile: ProfileInput = None,
    *,
    apply_correction: bool = True,
) -> list[tuple[int, int]]:
    """批次轉換：邏輯座標清單 → OS 實體桌面座標清單。"""
    prof = _resolve_profile(profile)
    return [
        logical_to_physical(x, y, profile=prof, apply_correction=apply_correction)
        for x, y in points
    ]


def to_logical_batch(
    points: Sequence[tuple[float, float]],
    profile: ProfileInput = None,
    *,
    apply_correction: bool = True,
) -> list[tuple[int, int]]:
    """批次轉換：OS 實體桌面座標清單 → 邏輯座標清單。"""
    prof = _resolve_profile(profile)
    return [
        physical_to_logical(x, y, profile=prof, apply_correction=apply_correction)
        for x, y in points
    ]


def logical_to_physical_batch(
    points: Sequence[tuple[float, float]],
    profile: ProfileInput = None,
    *,
    apply_correction: bool = True,
) -> list[tuple[int, int]]:
    """批次轉換：logical → physical。"""
    return to_physical_batch(points, profile=profile, apply_correction=apply_correction)


def physical_to_logical_batch(
    points: Sequence[tuple[float, float]],
    profile: ProfileInput = None,
    *,
    apply_correction: bool = True,
) -> list[tuple[int, int]]:
    """批次轉換：physical → logical。"""
    return to_logical_batch(points, profile=profile, apply_correction=apply_correction)


def px_to_logical_batch(
    points: Sequence[tuple[float, float]],
    profile: ProfileInput = None,
    *,
    image_size: tuple[int, int] | None = None,
) -> list[tuple[int, int]]:
    """批次轉換：截圖像素 (px) → 邏輯座標 (logical)。"""
    prof = _resolve_profile(profile)
    return [px_to_logical(x, y, profile=prof, image_size=image_size) for x, y in points]


def logical_to_px_batch(
    points: Sequence[tuple[float, float]],
    profile: ProfileInput = None,
    *,
    image_size: tuple[int, int] | None = None,
) -> list[tuple[int, int]]:
    """批次轉換：邏輯座標 (logical) → 截圖像素 (px)。"""
    prof = _resolve_profile(profile)
    return [logical_to_px(x, y, profile=prof, image_size=image_size) for x, y in points]


def convert_batch(
    points: Sequence[tuple[float, float]],
    direction: str,
    profile: ProfileInput = None,
    *,
    apply_correction: bool = True,
    image_size: tuple[int, int] | None = None,
) -> list[tuple[int, int]]:
    """依方向名稱批次執行四向座標轉換。"""
    prof = _resolve_profile(profile)
    if direction == "px2logical":
        return px_to_logical_batch(points, profile=prof, image_size=image_size)
    if direction == "logical2px":
        return logical_to_px_batch(points, profile=prof, image_size=image_size)
    if direction == "logical2physical":
        return logical_to_physical_batch(points, profile=prof, apply_correction=apply_correction)
    if direction == "physical2logical":
        return physical_to_logical_batch(points, profile=prof, apply_correction=apply_correction)
    raise ValueError(f"未知的轉換方向：{direction!r}，僅支援 {', '.join(FOUR_WAY_MODES)}")


# ---------------------------------------------------------------------------
# Per-Monitor DPI Aware v2 掃描（僅供 --scan 生成 profile 草稿）
# ---------------------------------------------------------------------------


def enable_per_monitor_dpi_aware_v2() -> str:
    """在 Windows 啟用 Per-Monitor DPI Aware v2，回傳採用的 API 名稱。"""
    if not IS_WIN:
        return "noop"
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (HANDLE)(-4)
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE)"
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return "SetProcessDPIAware"
    except Exception:
        return "unavailable"


def _query_monitor_dpi_scale(left: int, top: int, width: int, height: int) -> float:
    """查詢單一螢幕的 DPI 縮放比例（僅供 --scan 使用）。"""
    if IS_WIN:
        try:
            monitor_default_to_nearest = 2
            mdt_effective_dpi = 0
            pt = ctypes.wintypes.POINT(left + width // 2, top + height // 2)
            hmon = ctypes.windll.user32.MonitorFromPoint(pt, monitor_default_to_nearest)
            dpi_x = ctypes.c_uint()
            dpi_y = ctypes.c_uint()
            hr = ctypes.windll.shcore.GetDpiForMonitor(
                hmon,
                mdt_effective_dpi,
                ctypes.byref(dpi_x),
                ctypes.byref(dpi_y),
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
            import mss

            with mss.MSS() as sct:
                probe = sct.grab({"left": left, "top": top, "width": 2, "height": 2})
                if probe.size[0] >= 2:
                    return round(probe.size[0] / 2.0, 3)
        except Exception:
            pass
    return 1.0


def scan_monitors() -> list[CoordProfile]:
    """透過 mss 與系統 DPI API 掃描全部螢幕並回傳 profile 草稿清單。"""
    import mss

    enable_per_monitor_dpi_aware_v2()
    profiles: list[CoordProfile] = []
    with mss.MSS() as sct:
        # mss.monitors[0] 為虛擬全桌面，實體螢幕從索引 1 開始
        for idx, mon in enumerate(sct.monitors[1:]):
            left = int(mon["left"])
            top = int(mon["top"])
            width = int(mon["width"])
            height = int(mon["height"])
            scale = _query_monitor_dpi_scale(left, top, width, height)
            if IS_MAC:
                # macOS 上 mss monitor 尺寸為邏輯點，實際擷取像素為 scale 倍
                lw, lh = width, height
                pw, ph = int(round(lw * scale)), int(round(lh * scale))
            else:
                pw, ph = width, height
                lw, lh = int(round(pw / scale)), int(round(ph / scale))
            profiles.append(
                CoordProfile(
                    screen=idx,
                    left=left,
                    top=top,
                    physical_w=pw,
                    physical_h=ph,
                    logical_w=lw,
                    logical_h=lh,
                    dpi_scale=float(scale),
                    origin_dx=0,
                    origin_dy=0,
                )
            )
    return profiles


def scan_profile(screen: int = 0) -> CoordProfile:
    """掃描指定螢幕編號（預設 0）並回傳單一 profile 草稿。"""
    monitors = scan_monitors()
    if not monitors:
        raise RuntimeError("mss 未偵測到任何實體螢幕")
    if 0 <= screen < len(monitors):
        return monitors[screen]
    raise IndexError(f"螢幕索引 {screen} 超出範圍（共偵測到 {len(monitors)} 個螢幕）")


# ---------------------------------------------------------------------------
# 截圖與 Skydive 式視覺接地驗證（--verify）
# ---------------------------------------------------------------------------


def _capture_monitor_image(prof: CoordProfile) -> Any:
    """依照固定 profile 區域擷取螢幕並回傳 RGB Pillow Image。"""
    import mss
    from PIL import Image

    enable_per_monitor_dpi_aware_v2()
    if IS_MAC:
        box = {
            "left": prof.left,
            "top": prof.top,
            "width": prof.logical_w,
            "height": prof.logical_h,
        }
    else:
        box = {
            "left": prof.left,
            "top": prof.top,
            "width": prof.physical_w,
            "height": prof.physical_h,
        }
    with mss.MSS() as sct:
        shot = sct.grab(box)
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def _draw_crosshair(
    draw: Any,
    x: int,
    y: int,
    label: str,
    *,
    color: tuple[int, int, int] = (255, 45, 85),
    arm: int = 24,
    radius: int = 12,
) -> None:
    """在圖片座標 (x, y) 繪製高對比十字標記與座標文字。"""
    outline = (255, 255, 255)
    # 白色外框提升任意底色上的辨識度
    draw.line([(x - arm, y), (x + arm, y)], fill=outline, width=5)
    draw.line([(x, y - arm), (x, y + arm)], fill=outline, width=5)
    draw.ellipse([(x - radius - 1, y - radius - 1), (x + radius + 1, y + radius + 1)], outline=outline, width=4)

    # 主色十字與同心圓
    draw.line([(x - arm, y), (x + arm, y)], fill=color, width=2)
    draw.line([(x, y - arm), (x, y + arm)], fill=color, width=2)
    draw.ellipse([(x - radius, y - radius), (x + radius, y + radius)], outline=color, width=2)

    # 標籤背景框 + 文字
    tx, ty = x + radius + 6, max(4, y - radius - 10)
    text_w = max(80, len(label) * 7 + 8)
    draw.rectangle([(tx - 3, ty - 2), (tx + text_w, ty + 16)], fill=(18, 18, 22))
    draw.text((tx, ty), label, fill=(255, 255, 255))


def verify_coordinates(
    points: Sequence[tuple[float, float]],
    profile: ProfileInput = None,
    *,
    output_path: str | Path = "verify.png",
    input_space: str = "logical",
    capture_fn: Callable[[CoordProfile], Any] | None = None,
) -> dict[str, Any]:
    """截一張圖、在轉換後座標繪製十字標記並存檔（預設 verify.png）。"""
    from PIL import ImageDraw

    if not points:
        raise ValueError("verify 至少需要一組 (x, y) 座標")
    if input_space not in ("logical", "physical", "px"):
        raise ValueError(f"不支援的 input_space：{input_space!r}")

    prof = _resolve_profile(profile)
    img = (capture_fn or _capture_monitor_image)(prof).copy().convert("RGB")
    img_w, img_h = img.size
    draw = ImageDraw.Draw(img)

    # 若實際截圖解析度與 profile.physical 不同（例如縮放截圖），按比例對齊圖面像素
    scale_to_img_x = img_w / prof.physical_w
    scale_to_img_y = img_h / prof.physical_h

    records: list[dict[str, Any]] = []
    for idx, (x, y) in enumerate(points, start=1):
        if input_space == "logical":
            lx, ly = int(round(x)), int(round(y))
            phys_x, phys_y = to_physical(lx, ly, profile=prof)
        elif input_space == "physical":
            phys_x, phys_y = int(round(x)), int(round(y))
            lx, ly = to_logical(phys_x, phys_y, profile=prof)
        else:  # px（螢幕本地截圖像素）
            lx, ly = px_to_logical(x, y, profile=prof)
            phys_x, phys_y = to_physical(lx, ly, profile=prof)

        # 轉換為該螢幕截圖內的像素座標
        local_phys_x = phys_x - prof.left
        local_phys_y = phys_y - prof.top
        img_x = int(round(local_phys_x * scale_to_img_x))
        img_y = int(round(local_phys_y * scale_to_img_y))

        label = f"#{idx} L({lx},{ly})->P({phys_x},{phys_y})"
        _draw_crosshair(draw, img_x, img_y, label)
        records.append(
            {
                "index": idx,
                "input": [x, y],
                "logical": [lx, ly],
                "physical": [phys_x, phys_y],
                "image_px": [img_x, img_y],
            }
        )

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return {
        "ok": True,
        "output": str(out_path.resolve()),
        "input_space": input_space,
        "image_size": {"w": img_w, "h": img_h},
        "origin_correction": {"dx": prof.origin_dx, "dy": prof.origin_dy},
        "points": records,
    }


# ---------------------------------------------------------------------------
# 漂移量測與固定校正（--calibrate / --fix）
# ---------------------------------------------------------------------------


def _probe_live_cursor_physical(target_phys_x: int, target_phys_y: int) -> tuple[int, int]:
    """將游標移至預期實體座標並回讀 OS 實際回報座標（無 --actual 時的實機量測）。"""
    enable_per_monitor_dpi_aware_v2()
    if IS_WIN:
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(target_phys_x), int(target_phys_y))
        pt = ctypes.wintypes.POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    try:
        from pynput import mouse

        ctrl = mouse.Controller()
        ctrl.position = (int(target_phys_x), int(target_phys_y))
        ax, ay = ctrl.position
        return int(round(ax)), int(round(ay))
    except Exception as exc:
        raise RuntimeError(
            "無法自動探測實際游標位置，請改以 --actual AX AY 指定截圖上量測到的實際座標"
        ) from exc


def calibrate_origin(
    expected_lx: float,
    expected_ly: float,
    profile_path: str | Path | None = None,
    *,
    actual: tuple[float, float] | None = None,
    actual_space: str = "px",
    fix: bool = False,
    probe_fn: Callable[[int, int], tuple[int, int]] | None = None,
    profile: CoordProfile | None = None,
) -> dict[str, Any]:
    """量測「預期點擊座標 vs 截圖上實際位置」的實體偏移，並可選擇 --fix 寫回 profile。

    偏移定義：
      base_physical    = logical_to_physical(expected_lx, expected_ly, apply_correction=False)
      current_physical = logical_to_physical(expected_lx, expected_ly, apply_correction=True)
      new_dx = actual_phys_x - base_phys_x
      new_dy = actual_phys_y - base_phys_y
      delta  = (actual_phys_x - current_phys_x, actual_phys_y - current_phys_y)

    套用 new_origin_correction 後，to_physical(expected_lx, expected_ly) 將精準落於
    actual_physical，且重複校準同一目標會收斂為 delta=(0, 0)。
    """
    target_path = Path(profile_path) if profile_path is not None else DEFAULT_PROFILE_PATH
    prof = profile if profile is not None else load_profile(target_path)

    base_px, base_py = logical_to_physical(
        expected_lx, expected_ly, profile=prof, apply_correction=False
    )
    curr_px, curr_py = logical_to_physical(
        expected_lx, expected_ly, profile=prof, apply_correction=True
    )

    if actual is not None:
        ax, ay = actual
        if actual_space == "physical":
            actual_phys_x, actual_phys_y = int(round(ax)), int(round(ay))
        elif actual_space == "px":
            # 截圖像素為螢幕本地座標，轉成實體桌面座標需加上該螢幕 left/top
            actual_phys_x = int(round(prof.left + ax))
            actual_phys_y = int(round(prof.top + ay))
        elif actual_space == "logical":
            actual_phys_x, actual_phys_y = logical_to_physical(
                ax, ay, profile=prof, apply_correction=False
            )
        else:
            raise ValueError(f"不支援的 actual_space：{actual_space!r}")
        mode = "measured"
    else:
        probe = probe_fn or _probe_live_cursor_physical
        actual_phys_x, actual_phys_y = probe(curr_px, curr_py)
        mode = "live_probe"

    delta_dx = actual_phys_x - curr_px
    delta_dy = actual_phys_y - curr_py
    new_dx = actual_phys_x - base_px
    new_dy = actual_phys_y - base_py

    fixed = False
    if fix:
        updated = prof.with_origin_correction(new_dx, new_dy)
        save_profile(updated, target_path)
        fixed = True

    return {
        "ok": True,
        "mode": mode,
        "profile": str(target_path.resolve()),
        "expected_logical": [int(round(expected_lx)), int(round(expected_ly))],
        "base_physical": [base_px, base_py],
        "expected_physical": [curr_px, curr_py],
        "actual_physical": [actual_phys_x, actual_phys_y],
        "delta": {"dx": delta_dx, "dy": delta_dy},
        "previous_origin_correction": {"dx": prof.origin_dx, "dy": prof.origin_dy},
        "origin_correction": {"dx": new_dx, "dy": new_dy},
        "fixed": fixed,
    }


# ---------------------------------------------------------------------------
# 工作流 Preflight 座標檢查（--check-workflow）
# ---------------------------------------------------------------------------


def _build_workflow_source_profile(
    workflow: Mapping[str, Any],
    target_profile: CoordProfile,
    wf_monitor: Mapping[str, Any] | None,
) -> CoordProfile:
    """從工作流的 monitors[] / dpi_scale 建立來源 profile，供自動換算預覽使用。"""
    if wf_monitor is not None:
        phys_dict = wf_monitor.get("physical") if isinstance(wf_monitor.get("physical"), Mapping) else {}
        log_dict = wf_monitor.get("logical") if isinstance(wf_monitor.get("logical"), Mapping) else {}
        wf_scale = float(wf_monitor.get("dpi_scale", workflow.get("dpi_scale", target_profile.dpi_scale)))
        pw = int(wf_monitor.get("physical_width", phys_dict.get("w", target_profile.physical_w)))
        ph = int(wf_monitor.get("physical_height", phys_dict.get("h", target_profile.physical_h)))
        lw = int(wf_monitor.get("logical_width", log_dict.get("w", round(pw / wf_scale))))
        lh = int(wf_monitor.get("logical_height", log_dict.get("h", round(ph / wf_scale))))
        return CoordProfile(
            screen=int(wf_monitor.get("screen", target_profile.screen)),
            left=int(wf_monitor.get("left", target_profile.left)),
            top=int(wf_monitor.get("top", target_profile.top)),
            physical_w=max(1, pw),
            physical_h=max(1, ph),
            logical_w=max(1, lw),
            logical_h=max(1, lh),
            dpi_scale=wf_scale if wf_scale > 0 else target_profile.dpi_scale,
        )

    raw_scale = workflow.get("dpi_scale")
    wf_scale = float(raw_scale) if isinstance(raw_scale, (int, float)) and raw_scale > 0 else target_profile.dpi_scale
    lw = max(1, int(round(target_profile.physical_w / wf_scale)))
    lh = max(1, int(round(target_profile.physical_h / wf_scale)))
    return CoordProfile(
        screen=target_profile.screen,
        left=target_profile.left,
        top=target_profile.top,
        physical_w=target_profile.physical_w,
        physical_h=target_profile.physical_h,
        logical_w=lw,
        logical_h=lh,
        dpi_scale=wf_scale,
    )


def _extract_action_coord_pairs(action: Mapping[str, Any]) -> list[tuple[str, float, float]]:
    """擷取單一步驟卡中所有成對座標欄位（x/y、to_x/to_y、focus/scroll、ROI 等）。"""
    pairs: list[tuple[str, float, float]] = []
    for key_x, key_y in (
        ("x", "y"),
        ("to_x", "to_y"),
        ("focus_x", "focus_y"),
        ("scroll_x", "scroll_y"),
        ("min_x", "min_y"),
        ("max_x", "max_y"),
    ):
        vx, vy = action.get(key_x), action.get(key_y)
        if isinstance(vx, (int, float)) and isinstance(vy, (int, float)):
            pairs.append((f"{key_x},{key_y}", float(vx), float(vy)))
    region = action.get("region")
    if isinstance(region, Mapping):
        rx, ry = region.get("x"), region.get("y")
        if isinstance(rx, (int, float)) and isinstance(ry, (int, float)):
            pairs.append(("region.x,region.y", float(rx), float(ry)))
    return pairs


def check_workflow(
    workflow_path: str | Path,
    profile: ProfileInput = None,
) -> dict[str, Any]:
    """比對工作流 JSON 的 coord_space / dpi_scale / monitors[] 與固定 coord_profile.json。

    - 一致時回傳 {"ok": True, ...}
    - 不一致時回傳 {"ok": False, "mismatches": [...], "suggestions": [...]}
      並使用本模組的 to_physical / to_logical 產生換算後座標預覽。
    """
    wf_path = Path(workflow_path)
    if not wf_path.is_file():
        raise FileNotFoundError(f"找不到工作流檔案：{wf_path}")
    wf_data = json.loads(wf_path.read_text(encoding="utf-8"))
    if not isinstance(wf_data, Mapping):
        raise ValueError(f"工作流 JSON 根節點必須是物件：{wf_path}")

    prof_path = (
        Path(profile)
        if isinstance(profile, (str, Path))
        else (DEFAULT_PROFILE_PATH if profile is None else None)
    )
    prof = _resolve_profile(profile)
    prof_ver = get_profile_version(prof_path, prof)

    mismatches: list[dict[str, Any]] = []

    # 1. 比對 coord_space（0-tokens 固定要求 logical）
    wf_space = wf_data.get("coord_space")
    if wf_space != "logical":
        mismatches.append(
            {
                "field": "coord_space",
                "workflow": wf_space,
                "profile": "logical",
            }
        )

    # 2. 比對 dpi_scale
    wf_dpi = wf_data.get("dpi_scale")
    if not isinstance(wf_dpi, (int, float)) or abs(float(wf_dpi) - prof.dpi_scale) > 1e-3:
        mismatches.append(
            {
                "field": "dpi_scale",
                "workflow": wf_dpi,
                "profile": prof.dpi_scale,
            }
        )

    # 3. 比對 monitors[]（若有宣告）
    monitors = wf_data.get("monitors")
    matched_mon: Mapping[str, Any] | None = None
    monitors_checked = 0
    if isinstance(monitors, list) and monitors:
        monitors_checked = len(monitors)
        for mon in monitors:
            if isinstance(mon, Mapping) and mon.get("screen") == prof.screen:
                matched_mon = mon
                break
        if matched_mon is None and 0 <= prof.screen < len(monitors) and isinstance(monitors[prof.screen], Mapping):
            matched_mon = monitors[prof.screen]

        if matched_mon is None:
            mismatches.append(
                {
                    "field": "monitors",
                    "workflow": [m.get("screen") for m in monitors if isinstance(m, Mapping)],
                    "profile": prof.screen,
                }
            )
        else:
            mon_idx = matched_mon.get("screen", prof.screen)
            phys_sub = matched_mon.get("physical") if isinstance(matched_mon.get("physical"), Mapping) else {}
            log_sub = matched_mon.get("logical") if isinstance(matched_mon.get("logical"), Mapping) else {}
            checks = [
                ("left", matched_mon.get("left"), prof.left),
                ("top", matched_mon.get("top"), prof.top),
                ("physical_width", matched_mon.get("physical_width", phys_sub.get("w")), prof.physical_w),
                ("physical_height", matched_mon.get("physical_height", phys_sub.get("h")), prof.physical_h),
                ("logical_width", matched_mon.get("logical_width", log_sub.get("w")), prof.logical_w),
                ("logical_height", matched_mon.get("logical_height", log_sub.get("h")), prof.logical_h),
                ("dpi_scale", matched_mon.get("dpi_scale"), prof.dpi_scale),
            ]
            for key, wf_val, prof_val in checks:
                if wf_val is None:
                    continue
                if isinstance(prof_val, float):
                    diff = not isinstance(wf_val, (int, float)) or abs(float(wf_val) - prof_val) > 1e-3
                else:
                    diff = wf_val != prof_val
                if diff:
                    mismatches.append(
                        {
                            "field": f"monitors[{mon_idx}].{key}",
                            "workflow": wf_val,
                            "profile": prof_val,
                        }
                    )

    if not mismatches:
        return {
            "ok": True,
            "workflow": str(wf_path.resolve()),
            "profile": str(prof_path.resolve()) if prof_path is not None else "<in-memory>",
            "profile_version": prof_ver,
            "checked": {
                "coord_space": wf_space,
                "dpi_scale": float(wf_dpi),
                "monitors_checked": monitors_checked,
            },
        }

    # 不一致時，以 converter 產生各步驟座標的自動換算預覽
    src_prof = _build_workflow_source_profile(wf_data, prof, matched_mon)
    suggestions: list[dict[str, Any]] = []
    actions = wf_data.get("actions")
    if isinstance(actions, list):
        for idx, action in enumerate(actions):
            if not isinstance(action, Mapping):
                continue
            for field_name, cx, cy in _extract_action_coord_pairs(action):
                if wf_space == "physical":
                    # 工作流存的是實體座標 → 直接透過 to_logical 轉成目標邏輯座標
                    sug_lx, sug_ly = to_logical(cx, cy, profile=prof)
                    tgt_px, tgt_py = to_physical(sug_lx, sug_ly, profile=prof)
                else:
                    # 來源邏輯座標 → 來源實體座標 → 目標邏輯座標
                    src_px, src_py = to_physical(cx, cy, profile=src_prof)
                    sug_lx, sug_ly = to_logical(src_px, src_py, profile=prof)
                    tgt_px, tgt_py = to_physical(sug_lx, sug_ly, profile=prof)
                suggestions.append(
                    {
                        "step_index": idx,
                        "type": action.get("type"),
                        "label": action.get("label"),
                        "field": field_name,
                        "original": [int(round(cx)), int(round(cy))],
                        "suggested_logical": [sug_lx, sug_ly],
                        "target_physical": [tgt_px, tgt_py],
                    }
                )

    return {
        "ok": False,
        "workflow": str(wf_path.resolve()),
        "profile": str(prof_path.resolve()) if prof_path is not None else "<in-memory>",
        "profile_version": prof_ver,
        "mismatches": mismatches,
        "suggestions": suggestions,
    }


# ---------------------------------------------------------------------------
# CLI 參數解析與執行入口
# ---------------------------------------------------------------------------


def _parse_xy_pairs(raw_nums: Sequence[float]) -> list[tuple[float, float]]:
    """將一維數字序列配對成 [(x1, y1), (x2, y2), ...]。"""
    if len(raw_nums) < 2 or len(raw_nums) % 2 != 0:
        raise ValueError(f"座標參數必須成對提供（X Y [X Y ...]），目前收到 {len(raw_nums)} 個數值")
    return [(raw_nums[i], raw_nums[i + 1]) for i in range(0, len(raw_nums), 2)]


def _build_parser() -> argparse.ArgumentParser:
    """建立 CLI 解析器，同時支援四向子指令與 --scan / --verify / --calibrate。"""
    # 共用參數（主解析器與子指令皆可接受 --json 與 --profile）
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--profile",
        dest="profile",
        default=None,
        help="指定 coord_profile.json 路徑（預設 scripts/coord_profile.json）",
    )
    common.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=False,
        help="輸出機器可讀 JSON 格式",
    )

    parser = argparse.ArgumentParser(
        prog="coord_convert.py",
        description="0-tokens 固定式座標轉換器（Per-Monitor DPI Aware v2）",
        parents=[common],
    )

    # 頂層功能旗標（對應規格 --scan / --verify / --calibrate / --fix）
    parser.add_argument(
        "--scan",
        action="store_true",
        help="使用 mss 與系統 DPI API 掃描螢幕並輸出 profile 草稿",
    )
    parser.add_argument(
        "--screen",
        type=int,
        default=0,
        help="搭配 --scan 指定螢幕索引（預設 0）",
    )
    parser.add_argument(
        "--all-screens",
        action="store_true",
        help="搭配 --scan 列出全部偵測到的螢幕草稿",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="搭配 --scan 將草稿寫入 --profile 指定路徑（或預設 coord_profile.json）",
    )
    parser.add_argument(
        "--verify",
        nargs="+",
        type=float,
        metavar="N",
        help="截圖並在轉換後座標畫十字標記，格式：--verify X Y [X Y ...]",
    )
    parser.add_argument(
        "--output",
        default="verify.png",
        help="搭配 --verify 指定輸出圖片檔名（預設 verify.png）",
    )
    parser.add_argument(
        "--space",
        choices=("logical", "physical", "px"),
        default="logical",
        help="搭配 --verify 指定輸入座標空間（預設 logical）",
    )
    parser.add_argument(
        "--calibrate",
        nargs=2,
        type=float,
        metavar=("X", "Y"),
        help="量測預期點擊邏輯座標 (X, Y) 與截圖實際位置的偏移",
    )
    parser.add_argument(
        "--actual",
        nargs=2,
        type=float,
        metavar=("AX", "AY"),
        help="搭配 --calibrate 指定截圖上量測到的實際座標 (AX, AY)",
    )
    parser.add_argument(
        "--actual-space",
        choices=("px", "physical", "logical"),
        default="px",
        help="搭配 --calibrate --actual 指定實際座標所屬空間（預設 px）",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="搭配 --calibrate 將量測到的偏移固定寫回 profile 的 origin_correction",
    )
    parser.add_argument(
        "--check-workflow",
        metavar="WORKFLOW_JSON",
        default=None,
        help="Preflight 比對工作流 JSON 與固定 coord_profile.json（一致回 0、不一致回 2）",
    )

    # 四向轉換子指令
    subparsers = parser.add_subparsers(dest="command")
    cmd_help = {
        "px2logical": "截圖像素 (px) → 邏輯座標 (logical)",
        "logical2px": "邏輯座標 (logical) → 截圖像素 (px)",
        "logical2physical": "邏輯座標 (logical) → OS 實體桌面座標 (physical)",
        "physical2logical": "OS 實體桌面座標 (physical) → 邏輯座標 (logical)",
    }
    for name, help_text in cmd_help.items():
        sub = subparsers.add_parser(name, help=help_text, parents=[common])
        sub.add_argument(
            "coords",
            nargs="+",
            type=float,
            metavar="N",
            help="一組或多組座標：X Y [X Y ...]",
        )
        sub.add_argument(
            "--image-size",
            nargs=2,
            type=int,
            metavar=("W", "H"),
            default=None,
            help="選填：指定截圖解析度 W H（僅 px2logical / logical2px 使用）",
        )
        sub.add_argument(
            "--no-correction",
            action="store_true",
            help="停用 origin_correction 套用（僅供除錯比對）",
        )

    return parser


def _emit(payload: dict[str, Any], as_json: bool, plain_text: str) -> None:
    """依 --json 旗標輸出 JSON 或精簡文字。"""
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(plain_text)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 主入口。"""
    parser = _build_parser()
    # 為了支援 --profile / --json 出現在子指令之前或之後，先解析主層參數再合併
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    # 避免 argparse 把頂層 --json/--profile 吃掉或被子指令預設值覆蓋
    top_profile: str | None = None
    top_json = False
    cleaned: list[str] = []
    i = 0
    while i < len(raw_argv):
        tok = raw_argv[i]
        if tok == "--json":
            top_json = True
            i += 1
        elif tok == "--profile" and i + 1 < len(raw_argv):
            top_profile = raw_argv[i + 1]
            i += 2
        elif tok.startswith("--profile="):
            top_profile = tok.split("=", 1)[1]
            i += 1
        else:
            cleaned.append(tok)
            i += 1

    args = parser.parse_args(cleaned)
    as_json = bool(top_json or args.as_json)
    profile_path = top_profile if top_profile is not None else args.profile

    try:
        # 模式 1：--scan 掃描系統螢幕產生 profile 草稿
        if args.scan:
            if args.all_screens:
                profiles = scan_monitors()
                payload = {"ok": True, "screens": [p.to_dict() for p in profiles]}
                print(json.dumps(payload if as_json else [p.to_dict() for p in profiles], ensure_ascii=False, indent=2))
                return 0
            draft = scan_profile(screen=args.screen)
            written_to: str | None = None
            if args.write:
                written_to = str(save_profile(draft, profile_path).resolve())
            if as_json:
                out = {"ok": True, "profile": draft.to_dict()}
                if written_to:
                    out["written_to"] = written_to
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print(json.dumps(draft.to_dict(), ensure_ascii=False, indent=2))
                if written_to:
                    print(f"# 已寫入 {written_to}", file=sys.stderr)
            return 0

        # 模式 2：--verify 截圖並繪製十字驗證
        if args.verify is not None:
            pts = _parse_xy_pairs(args.verify)
            result = verify_coordinates(
                pts,
                profile=profile_path,
                output_path=args.output,
                input_space=args.space,
            )
            lines = [f"已產生視覺驗證圖：{result['output']}"]
            for p in result["points"]:
                lines.append(
                    f"  #{p['index']} logical={tuple(p['logical'])} -> physical={tuple(p['physical'])} image_px={tuple(p['image_px'])}"
                )
            _emit(result, as_json, "\n".join(lines))
            return 0

        # 模式 3：--calibrate（搭配選填 --actual 與 --fix）
        if args.calibrate is not None:
            exp_x, exp_y = args.calibrate
            actual_pt = tuple(args.actual) if args.actual is not None else None
            result = calibrate_origin(
                exp_x,
                exp_y,
                profile_path=profile_path,
                actual=actual_pt,
                actual_space=args.actual_space,
                fix=args.fix,
            )
            corr = result["origin_correction"]
            delta = result["delta"]
            plain = (
                f"expected_logical={tuple(result['expected_logical'])} "
                f"expected_physical={tuple(result['expected_physical'])} "
                f"actual_physical={tuple(result['actual_physical'])} "
                f"delta=({delta['dx']}, {delta['dy']}) "
                f"origin_correction=({corr['dx']}, {corr['dy']})"
                + (" [已寫回 profile]" if result["fixed"] else "")
            )
            _emit(result, as_json, plain)
            return 0

        # 模式 3.5：--check-workflow Preflight 擋關（一律輸出 JSON，不一致回傳 exit 2）
        if args.check_workflow is not None:
            result = check_workflow(args.check_workflow, profile=profile_path)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ok"] else 2

        # 模式 4：四向座標轉換子指令
        if args.command in FOUR_WAY_MODES:
            pts = _parse_xy_pairs(args.coords)
            prof = load_profile(profile_path)
            image_size = tuple(args.image_size) if args.image_size is not None else None
            apply_corr = not args.no_correction
            converted = convert_batch(
                pts,
                direction=args.command,
                profile=prof,
                apply_correction=apply_corr,
                image_size=image_size,
            )
            if len(converted) == 1:
                ox, oy = converted[0]
                payload = {
                    "ok": True,
                    "mode": args.command,
                    "input": {"x": pts[0][0], "y": pts[0][1]},
                    "output": {"x": ox, "y": oy},
                    "x": ox,
                    "y": oy,
                }
                plain = f"{ox} {oy}"
            else:
                payload = {
                    "ok": True,
                    "mode": args.command,
                    "inputs": [{"x": x, "y": y} for x, y in pts],
                    "outputs": [{"x": x, "y": y} for x, y in converted],
                }
                plain = "\n".join(f"{x} {y}" for x, y in converted)
            _emit(payload, as_json, plain)
            return 0

        parser.print_help()
        return 2
    except Exception as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"錯誤：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
