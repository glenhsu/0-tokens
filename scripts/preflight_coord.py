#!/usr/bin/env python3
"""派工前座標 Preflight：比對 workflow 與 coord_profile，必要時自動換算成 logical。

規則（固定規則層，全部經 coord.py 換算，不自己算 dpi）：
- coord_space == "logical" 且 monitors/dpi_scale 與 profile 一致 → 直接放行
- coord_space == "px2x" 且 dpi_scale/monitors 一致 → 自動換算所有動作座標為 logical
  後寫出暫存 workflow（coord_space 改為 "logical"）放行
- 任何不一致 / 幻覺座標 → 擋下（exit 2，印出原因）

用法：
  python3 scripts/preflight_coord.py --workflow wf.json [--out converted.json]
輸出：stdout 一行 JSON；exit 0＝通過，exit 2＝擋下。
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import coord  # noqa: E402  單一換算來源

DEFAULT_PROFILE_PATH = _REPO_ROOT / "coord_profile.json"

# 動作卡中的座標欄位（references/action-schema.md）
POINT_PAIRS = (
    ("x", "y"),
    ("to_x", "to_y"),
    ("dx", "dy"),
    ("offset_x", "offset_y"),
    ("focus_x", "focus_y"),
    ("scroll_x", "scroll_y"),
)
SCALAR_FIELDS = ("min_x", "max_x", "min_y", "max_y")
REGION_KEYS = ("x", "y", "width", "height")


class PreflightBlocked(Exception):
    """Preflight 擋關：帶人類可讀原因。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _validate_profile(profile: Any) -> Dict[str, Any]:
    if not isinstance(profile, dict):
        raise PreflightBlocked("coord_profile.json 必須是 object")
    if profile.get("coord_space") != "logical":
        raise PreflightBlocked(
            "coord_profile 的 coord_space 必須是 logical"
            f"（實際：{profile.get('coord_space')!r}）"
        )
    if float(profile.get("dpi_scale", 0)) != float(coord.RETINA_SCALE):
        raise PreflightBlocked(
            f"coord_profile 的 dpi_scale 必須是 {coord.RETINA_SCALE}"
        )
    expected = [coord.LOGICAL_WIDTH, coord.LOGICAL_HEIGHT]
    if list(profile.get("logical_size", [])) != expected:
        raise PreflightBlocked(
            f"coord_profile 的 logical_size 必須是 {expected}"
        )
    monitors = profile.get("monitors")
    if not isinstance(monitors, list) or not monitors:
        raise PreflightBlocked("coord_profile 的 monitors 必須是非空清單")
    for monitor in monitors:
        if not isinstance(monitor, dict) or not monitor.get("id"):
            raise PreflightBlocked("coord_profile 的每個 monitor 必須有 id")
    return profile


def _normalize_monitor(monitor: Any, source: str) -> Dict[str, Any]:
    if not isinstance(monitor, dict):
        raise PreflightBlocked(f"{source} 的每個 monitor 必須是 object")
    size = monitor.get("logical_size", monitor.get("logical"))
    scale = monitor.get("dpi_scale", monitor.get("scale"))
    if not isinstance(size, list) or len(size) != 2:
        raise PreflightBlocked(
            f"{source} 的 monitor 缺少 logical_size（禁止存實體座標）"
        )
    return {
        "id": monitor.get("id"),
        "logical_size": [float(size[0]), float(size[1])],
        "dpi_scale": float(scale) if scale is not None else None,
    }


def _check_monitors(workflow: Dict[str, Any], profile: Dict[str, Any]) -> None:
    wf_monitors = workflow.get("monitors")
    if wf_monitors is None:
        return  # 沒宣告 → 视为 primary 單螢幕，與 profile 一致
    if not isinstance(wf_monitors, list) or not wf_monitors:
        raise PreflightBlocked("workflow 的 monitors 必須是非空清單")
    profile_monitors = [
        _normalize_monitor(m, "coord_profile") for m in profile["monitors"]
    ]
    wf_norm = [_normalize_monitor(m, "workflow") for m in wf_monitors]
    if len(wf_norm) > len(profile_monitors):
        raise PreflightBlocked(
            "monitors 不一致：workflow 螢幕數多於 coord_profile"
        )
    for index, wf_monitor in enumerate(wf_norm):
        match = None
        if wf_monitor["id"] is not None:
            for candidate in profile_monitors:
                if candidate["id"] == wf_monitor["id"]:
                    match = candidate
                    break
        else:
            match = profile_monitors[index]
        if match is None:
            raise PreflightBlocked(
                "monitors 不一致：coord_profile 找不到 monitor "
                f"{wf_monitor['id']!r}"
            )
        if wf_monitor["logical_size"] != match["logical_size"]:
            raise PreflightBlocked(
                "monitors 不一致："
                f"{match['id']!r} logical_size workflow={wf_monitor['logical_size']}"
                f" vs profile={match['logical_size']}"
            )
        if (
            wf_monitor["dpi_scale"] is not None
            and wf_monitor["dpi_scale"] != match["dpi_scale"]
        ):
            raise PreflightBlocked(
                "monitors 不一致："
                f"{match['id']!r} dpi_scale workflow={wf_monitor['dpi_scale']}"
                f" vs profile={match['dpi_scale']}"
            )


def _convert_bounds(lx: float, ly: float) -> None:
    if (
        lx < 0
        or ly < 0
        or lx > coord.LOGICAL_WIDTH
        or ly > coord.LOGICAL_HEIGHT
    ):
        raise PreflightBlocked(
            "座標超出所有已知座標系（模型幻覺座標？）"
        )


def _convert_action(action: Any, dpi_scale: float) -> int:
    """回傳換算的欄位數；原地修改。"""
    if not isinstance(action, dict):
        return 0
    count = 0
    for x_key, y_key in POINT_PAIRS:
        if x_key in action and y_key in action:
            x_value, y_value = action[x_key], action[y_key]
            if isinstance(x_value, (int, float)) and isinstance(
                y_value, (int, float)
            ):
                lx, ly, warn = coord.to_logical(
                    float(x_value), float(y_value), "px2x"
                )
                if warn:
                    raise PreflightBlocked(warn)
                _convert_bounds(lx, ly)
                action[x_key] = lx
                action[y_key] = ly
                count += 2
    for key in SCALAR_FIELDS:
        value = action.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            action[key] = float(value) / dpi_scale
            count += 1
    region = action.get("region")
    if isinstance(region, dict) and all(k in region for k in REGION_KEYS):
        x_value, y_value = region["x"], region["y"]
        width, height = region["width"], region["height"]
        if all(
            isinstance(v, (int, float)) and not isinstance(v, bool)
            for v in (x_value, y_value, width, height)
        ):
            lx, ly, warn = coord.to_logical(
                float(x_value), float(y_value), "px2x"
            )
            if warn:
                raise PreflightBlocked(warn)
            _convert_bounds(lx, ly)
            region["x"] = lx
            region["y"] = ly
            region["width"] = float(width) / dpi_scale
            region["height"] = float(height) / dpi_scale
            count += 4
    return count


def preflight(
    workflow: Any,
    profile: Any,
    *,
    out_path: Optional[str] = None,
) -> Dict[str, Any]:
    """比對＋必要時換算。通過回傳結果 dict；失敗 raise PreflightBlocked。"""
    _validate_profile(profile)
    if not isinstance(workflow, dict):
        raise PreflightBlocked("workflow 必須是 object")

    coord_space = workflow.get("coord_space")
    if coord_space not in ("logical", "px2x"):
        raise PreflightBlocked(
            "workflow 缺少合法的 coord_space（固定規則層需要明確座標系，"
            "不可猜測；允許 logical/px2x）"
        )
    dpi_scale = workflow.get("dpi_scale")
    if dpi_scale is None:
        raise PreflightBlocked(
            "workflow 缺少 dpi_scale（固定規則層需要明確縮放，不可猜測）"
        )
    if float(dpi_scale) != float(profile["dpi_scale"]):
        raise PreflightBlocked(
            f"dpi_scale 不一致：workflow={dpi_scale} vs "
            f"profile={profile['dpi_scale']}"
        )
    _check_monitors(workflow, profile)

    result: Dict[str, Any] = {
        "ok": True,
        "converted": False,
        "coord_space": coord_space,
        "dpi_scale": float(dpi_scale),
        "profile": str(profile.get("profile", "v1")),
        "output": None,
        "converted_fields": 0,
    }
    if coord_space == "logical":
        return result

    actions = workflow.get("actions")
    if not isinstance(actions, list):
        raise PreflightBlocked("coord_space=px2x 時 actions 必須是清單")
    converted = copy.deepcopy(workflow)
    count = 0
    for action in converted.get("actions") or []:
        count += _convert_action(action, float(dpi_scale))
    converted["coord_space"] = "logical"
    result["converted"] = True
    result["converted_fields"] = count

    target = out_path
    if target is None:
        handle, target = tempfile.mkstemp(prefix="0tokens_coord_", suffix=".json")
        os.close(handle)
    Path(target).write_text(
        json.dumps(converted, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    result["output"] = target
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="派工前座標 Preflight")
    parser.add_argument("--workflow", required=True, help="workflow JSON 路徑")
    parser.add_argument("--profile", default=str(DEFAULT_PROFILE_PATH))
    parser.add_argument("--out", default=None, help="換算後 workflow 輸出路徑")
    args = parser.parse_args(argv)

    try:
        workflow = json.loads(Path(args.workflow).read_text(encoding="utf-8"))
        profile = json.loads(Path(args.profile).read_text(encoding="utf-8"))
        result = preflight(workflow, profile, out_path=args.out)
    except (OSError, ValueError, TypeError) as exc:
        print(
            json.dumps({"ok": False, "reason": str(exc)}, ensure_ascii=False)
        )
        return 2
    except PreflightBlocked as blocked:
        print(
            json.dumps({"ok": False, "reason": blocked.reason}, ensure_ascii=False)
        )
        return 2

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
