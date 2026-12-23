"""Retina 2x 螢幕與視覺模型座標的固定規則轉換器。"""

from __future__ import annotations

import argparse
import json
import math
from typing import Any, Optional, Tuple


LOGICAL_WIDTH = 1470
LOGICAL_HEIGHT = 956
RETINA_SCALE = 2
PX2X_WIDTH = LOGICAL_WIDTH * RETINA_SCALE
PX2X_HEIGHT = LOGICAL_HEIGHT * RETINA_SCALE

Mode = str
Crop = Tuple[float, float, float, float]
Size = Tuple[float, float]


def scale_drift(observed: float, model_believed_w: float, actual_w: float) -> dict:
    """Skydive 式縮放誤差檢測（2026-12-14 教訓工具化）。

    模型以為圖寬 model_believed_w、實際寬 actual_w 時，
    回報偏移比與修正後座標（1568/2048≈0.77，偏 23% toward top-left）。
    """
    ratio = actual_w / model_believed_w
    return {
        "ratio": round(ratio, 4),
        "drift_pct": round((1 - ratio) * 100, 1),
        "corrected": round(observed / ratio, 1) if ratio else observed,
        "direction": "toward top-left" if ratio < 1 else "toward bottom-right",
    }


def _is_number(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _validate_point(x: Any, y: Any, name: str = "座標") -> None:
    if not _is_number(x) or not _is_number(y):
        raise ValueError(f"{name}必須是可比較大小的有限數字")


def _validate_mode(mode: str) -> None:
    if mode not in {"auto", "logical", "px2x", "crop"}:
        raise ValueError("mode 必須是 auto/logical/px2x/crop")


def _validate_size(size: Any, name: str) -> Size:
    if not isinstance(size, (tuple, list)) or len(size) != 2:
        raise ValueError(f"{name}必須是 (width, height)")
    width, height = size
    if not _is_number(width) or not _is_number(height):
        raise ValueError(f"{name}必須是可比較大小的有限數字")
    if float(width) <= 0 or float(height) <= 0:
        raise ValueError(f"{name}必須為正數")
    return float(width), float(height)


def crop_box(x1: Any, y1: Any, x2: Any, y2: Any) -> Crop:
    """驗證 crop 框位於 2x 全圖內，且寬高為偶數。"""
    _validate_point(x1, y1, "crop 左上座標")
    _validate_point(x2, y2, "crop 右下座標")
    left, top, right, bottom = float(x1), float(y1), float(x2), float(y2)
    width = right - left
    height = bottom - top

    if width <= 0 or height <= 0:
        raise ValueError("crop 框寬高必須為正數")
    if left < 0 or top < 0 or right > PX2X_WIDTH or bottom > PX2X_HEIGHT:
        raise ValueError(
            f"crop 框必須位於 2x 範圍 (0,0,{PX2X_WIDTH},{PX2X_HEIGHT}) 內"
        )
    if not width.is_integer() or width % 2 != 0:
        raise ValueError("crop 框寬度必須為偶數")
    if not height.is_integer() or height % 2 != 0:
        raise ValueError("crop 框高度必須為偶數")

    return left, top, right, bottom


def _validated_crop(crop: Optional[Crop]) -> Crop:
    if crop is None:
        raise ValueError("crop 模式必須提供 crop=(x1, y1, x2, y2)")
    if not isinstance(crop, (tuple, list)) or len(crop) != 4:
        raise ValueError("crop 必須是 (x1, y1, x2, y2)")
    return crop_box(crop[0], crop[1], crop[2], crop[3])


def to_logical(
    x: Any,
    y: Any,
    mode: Mode = "auto",
    crop: Optional[Crop] = None,
) -> Tuple[float, float, Optional[str]]:
    """將視覺模型回報的座標轉成 GUI 引擎使用的 logical 座標。"""
    _validate_mode(mode)
    _validate_point(x, y)
    x_value, y_value = float(x), float(y)

    if mode == "auto":
        if x_value > PX2X_WIDTH or y_value > PX2X_HEIGHT:
            return (
                x_value,
                y_value,
                "座標超出所有已知座標系（模型幻覺座標？）",
            )
        if x_value > LOGICAL_WIDTH or y_value > LOGICAL_HEIGHT:
            mode = "px2x"
        else:
            mode = "logical"

    if mode == "logical":
        return x_value, y_value, None
    if mode == "px2x":
        return x_value / RETINA_SCALE, y_value / RETINA_SCALE, None

    left, top, _, _ = _validated_crop(crop)
    return (x_value + left) / RETINA_SCALE, (y_value + top) / RETINA_SCALE, None


def to_logical_typed(
    x: Any,
    y: Any,
    mode: Mode = "auto",
    crop: Optional[Crop] = None,
) -> dict:
    """轉 logical 並回傳帶 space 標籤的座標（DeskDive grounder 合約）。

    space 標籤跟著座標走——座標與其座標系永不分離，
    下游（引擎/preflight/日誌）可憑 space 欄位做二次驗證。
    回傳：{"x": float, "y": float, "space": "logical", "warn": ...}
    幻覺座標（超出所有已知系統）時 space 為 "unknown"。
    """
    lx, ly, warn = to_logical(x, y, mode, crop)
    space = "logical" if warn is None or "幻覺" not in warn else "unknown"
    return {"x": lx, "y": ly, "space": space, "warn": warn}


def from_logical(
    lx: Any,
    ly: Any,
    mode: Mode,
    crop: Optional[Crop] = None,
    *,
    source_size: Optional[Size] = None,
    target_size: Optional[Size] = None,
) -> Tuple[float, float, Optional[str]]:
    """將 logical 座標轉回指定的視覺座標系。

    source_size/target_size 用於模型誤判圖片尺寸的比例修正，例如模型以為
    圖片寬 1568，但實際目標寬 2048。兩者皆提供時，先依比例還原輸入座標。
    """
    _validate_mode(mode)
    _validate_point(lx, ly)
    x_value, y_value = float(lx), float(ly)

    if source_size is not None or target_size is not None:
        if source_size is None or target_size is None:
            raise ValueError("source_size 與 target_size 必須一起提供")
        source_width, source_height = _validate_size(source_size, "source_size")
        target_width, target_height = _validate_size(target_size, "target_size")
        x_value *= target_width / source_width
        y_value *= target_height / source_height

    if mode == "auto":
        if x_value > PX2X_WIDTH or y_value > PX2X_HEIGHT:
            return (
                x_value,
                y_value,
                "座標超出所有已知座標系（模型幻覺座標？）",
            )
        mode = "px2x"

    if mode == "logical":
        return x_value, y_value, None
    if mode == "px2x":
        return x_value * RETINA_SCALE, y_value * RETINA_SCALE, None

    left, top, _, _ = _validated_crop(crop)
    return (
        x_value * RETINA_SCALE - left,
        y_value * RETINA_SCALE - top,
        None,
    )


def _main() -> None:
    parser = argparse.ArgumentParser(description="Retina 2x 座標轉換器")
    subparsers = parser.add_subparsers(dest="command", required=True)

    to_parser = subparsers.add_parser("to", help="視覺座標轉 logical")
    to_parser.add_argument("--x", type=float, required=True)
    to_parser.add_argument("--y", type=float, required=True)
    to_parser.add_argument("--mode", choices=("auto", "logical", "px2x", "crop"), default="auto")
    to_parser.add_argument("--crop", type=float, nargs=4, metavar=("X1", "Y1", "X2", "Y2"))

    from_parser = subparsers.add_parser("from", help="logical 轉視覺座標")
    from_parser.add_argument("--x", type=float, required=True)
    from_parser.add_argument("--y", type=float, required=True)
    from_parser.add_argument("--mode", choices=("auto", "logical", "px2x", "crop"), required=True)
    from_parser.add_argument("--crop", type=float, nargs=4, metavar=("X1", "Y1", "X2", "Y2"))
    from_parser.add_argument("--source-size", type=float, nargs=2, metavar=("WIDTH", "HEIGHT"))
    from_parser.add_argument("--target-size", type=float, nargs=2, metavar=("WIDTH", "HEIGHT"))

    crop_parser = subparsers.add_parser("crop", help="驗證 crop 框")
    crop_parser.add_argument("x1", type=float)
    crop_parser.add_argument("y1", type=float)
    crop_parser.add_argument("x2", type=float)
    crop_parser.add_argument("y2", type=float)

    args = parser.parse_args()
    crop = tuple(args.crop) if getattr(args, "crop", None) is not None else None

    if args.command == "to":
        x, y, warn = to_logical(args.x, args.y, args.mode, crop)
        result: dict[str, Any] = {"x": x, "y": y, "warn": warn}
    elif args.command == "from":
        source_size = tuple(args.source_size) if args.source_size is not None else None
        target_size = tuple(args.target_size) if args.target_size is not None else None
        x, y, warn = from_logical(
            args.x,
            args.y,
            args.mode,
            crop,
            source_size=source_size,
            target_size=target_size,
        )
        result = {"x": x, "y": y, "warn": warn}
    else:
        left, top, right, bottom = crop_box(args.x1, args.y1, args.x2, args.y2)
        result = {
            "crop": [left, top, right, bottom],
            "width": right - left,
            "height": bottom - top,
        }

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    _main()
