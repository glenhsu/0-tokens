#!/usr/bin/env python3
"""模板健康度體檢（Gemini Round-2 建議 #3；已接線 coord_convert 固定座標器）。

對一張最新全螢幕截圖跑所有工作流模板的 matchTemplate：
- 每個模板回報最高分與位置、以及「第一高分與第二高分（非最大抑制後）的差值」
- 所有命中座標統一透過 coord_convert（to_logical / to_physical / px_to_logical）換算，
  絕不手算 DPI；報表並列印目前採用的 coord_profile.json 版次（version 或 mtime）。
- 標記條件：最高分 < --threshold（預設 0.75）或分差 < --margin（預設 0.05）
  —— 前者＝模板過期/找不到，後者＝鑑別度不足（像 step_021.png 命中任何白區）

用法：
  python scripts/check_templates.py <screenshot.png> [--templates-dir DIR]... [--profile PATH] [--threshold 0.75] [--margin 0.05]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np

# 確保可由任意工作目錄直接 import 同目錄的 coord_convert
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from coord_convert import (  # noqa: E402
    CoordProfile,
    get_profile_version,
    load_profile,
    px_to_logical,
    to_logical,
    to_physical,
)


def _imread_unicode(path: Path) -> np.ndarray | None:
    """讀取影像檔（支援 Windows Unicode 路徑）。"""
    if not path.is_file():
        return None
    data = np.fromfile(str(path), dtype=np.uint8)
    if data.size == 0:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def collect_templates(dirs: Sequence[str | Path]) -> list[Path]:
    """蒐集指定目錄下全部 PNG 模板檔案。"""
    out: list[Path] = []
    for d in dirs:
        p = Path(d)
        if p.is_dir():
            out += sorted(p.glob("*.png"))
    return out


def analyze(screen: np.ndarray, tpl: np.ndarray) -> tuple[float, tuple[int, int], float, float]:
    """計算模板最佳與次佳（非最大抑制後）匹配分數及分差。"""
    res = cv2.matchTemplate(screen, tpl, cv2.TM_CCOEFF_NORMED)
    _, maxv, _, maxloc = cv2.minMaxLoc(res)
    # 次佳分數：遮蔽最佳點周圍視窗後重搜
    h, w = tpl.shape[:2]
    masked = res.copy()
    x0 = max(0, maxloc[0] - w // 2)
    y0 = max(0, maxloc[1] - h // 2)
    x1 = min(res.shape[1], maxloc[0] + w + w // 2)
    y1 = min(res.shape[0], maxloc[1] + h + h // 2)
    masked[y0:y1, x0:x1] = -1.0
    _, maxv2, _, _ = cv2.minMaxLoc(masked)
    margin = maxv - maxv2
    return float(maxv), (int(maxloc[0]), int(maxloc[1])), float(maxv2), float(margin)


def convert_match_center(
    loc: tuple[int, int],
    tpl_size: tuple[int, int],
    screen_size: tuple[int, int],
    profile: CoordProfile,
) -> tuple[tuple[int, int], tuple[int, int]]:
    """將截圖上的模板命中中心點透過 coord_convert 轉為 (logical, physical) 座標。"""
    tpl_w, tpl_h = tpl_size
    scr_w, scr_h = screen_size
    cx = loc[0] + tpl_w // 2
    cy = loc[1] + tpl_h // 2

    if (scr_w, scr_h) == (profile.physical_w, profile.physical_h):
        # 實體解析度截圖：加上螢幕原點後由 to_logical → to_physical 統一接地
        lx, ly = to_logical(profile.left + cx, profile.top + cy, profile=profile)
    else:
        # 邏輯解析度（如 recordings/last_error.png）或其他縮放截圖：由 px_to_logical 依固定比例換算
        lx, ly = px_to_logical(cx, cy, profile=profile, image_size=(scr_w, scr_h))
    phys_x, phys_y = to_physical(lx, ly, profile=profile)
    return (lx, ly), (phys_x, phys_y)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 主入口。"""
    ap = argparse.ArgumentParser(description="0-tokens 模板健康度體檢（使用 coord_convert 固定座標器）")
    ap.add_argument("screenshot", help="待檢查的全螢幕截圖路徑")
    ap.add_argument(
        "--templates-dir",
        action="append",
        default=[],
        help="模板目錄（可重複；預設掃引擎 templates/ 與 recordings/session_*/templates/）",
    )
    ap.add_argument(
        "--profile",
        default=None,
        help="固定座標 profile 路徑（預設 scripts/coord_profile.json）",
    )
    ap.add_argument("--threshold", type=float, default=0.75)
    ap.add_argument("--margin", type=float, default=0.05)
    args = ap.parse_args(argv)

    profile = load_profile(args.profile)
    profile_ver = get_profile_version(args.profile, profile)

    screen = _imread_unicode(Path(args.screenshot))
    if screen is None:
        print(f"ERROR: cannot read screenshot {args.screenshot}")
        return 2

    dirs = args.templates_dir
    if not dirs:
        engine = Path.home() / "Desktop" / "0-Tokens-Portable"
        cand = [engine / "templates"]
        cand += sorted((engine / "recordings").glob("session_*/templates"))
        dirs = [str(c) for c in cand if c.is_dir()]

    tpls = collect_templates(dirs)
    if not tpls:
        print("ERROR: no templates found; pass --templates-dir")
        return 2

    scr_h, scr_w = screen.shape[:2]
    header = (
        f"{'template':36s} {'size':>9s} {'max':>6s} {'2nd':>6s} {'margin':>6s} "
        f"{'profile':10s} {'logical':13s} {'physical':13s} verdict"
    )
    sep = "-" * 124
    print(header)
    print(sep)

    bad = 0
    for t in tpls:
        tpl = _imread_unicode(t)
        if tpl is None or tpl.shape[0] > scr_h or tpl.shape[1] > scr_w:
            print(f"{t.name:36s} {'?':>9s}   SKIP (unreadable or larger than screen)")
            continue
        maxv, loc, maxv2, margin = analyze(screen, tpl)
        logical_pt, physical_pt = convert_match_center(
            loc=loc,
            tpl_size=(tpl.shape[1], tpl.shape[0]),
            screen_size=(scr_w, scr_h),
            profile=profile,
        )
        flags: list[str] = []
        if maxv < args.threshold:
            flags.append(f"STALE? max<{args.threshold}")
        if margin < args.margin:
            flags.append(f"LOW-DISTINCTIVENESS margin<{args.margin}")
        verdict = "⚠️ " + "；".join(flags) if flags else "OK"
        if flags:
            bad += 1
        size_str = f"{tpl.shape[1]}x{tpl.shape[0]}"
        print(
            f"{t.name:36s} {size_str:>9s} {maxv:6.3f} {maxv2:6.3f} {margin:6.3f} "
            f"{profile_ver:10s} {str(logical_pt):13s} {str(physical_pt):13s} {verdict}  @ {loc}"
        )

    print(sep)
    print(f"templates checked: {len(tpls)}, flagged: {bad}, profile: {profile_ver}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
