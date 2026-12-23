"""第 2 層模板檢查：座標筆記一律存 logical 座標＋coord_profile 版次。

定案格式：{"logical": [x, y], "profile": "v1"}
換算規則全部委派 coord.py（單一事實來源），本模組不做任何 DPI 計算，
也禁止在筆記中存放物理（2x）座標。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import coord

PROFILE_PATH = Path(__file__).resolve().parent / "coord_profile.json"
NOTE_KEYS = {"logical", "profile"}


def load_profile(path: Path = PROFILE_PATH) -> Dict[str, Any]:
    """讀取 canonical coord_profile（repo 根目录 coord_profile.json）。"""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _check_logical_bounds(lx: float, ly: float) -> None:
    if lx < 0 or ly < 0 or lx > coord.LOGICAL_WIDTH or ly > coord.LOGICAL_HEIGHT:
        raise ValueError("座標超出所有已知座標系（模型幻覺座標？）")


def canonical_note(
    x: Any,
    y: Any,
    mode: str = "auto",
    crop: Optional[coord.Crop] = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """把視覺座標轉成定案筆記格式；換算只透過 coord.to_logical。"""
    profile = profile if profile is not None else load_profile()
    lx, ly, warn = coord.to_logical(x, y, mode, crop)
    if warn:
        raise ValueError(warn)
    _check_logical_bounds(lx, ly)
    return {"logical": [lx, ly], "profile": str(profile.get("profile", "v1"))}


def note_from_logical(
    lx: Any,
    ly: Any,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """已是 logical 的座標直接包成定案筆記（仍做範圍驗證）。"""
    profile = profile if profile is not None else load_profile()
    lx_value, ly_value = float(lx), float(ly)
    _check_logical_bounds(lx_value, ly_value)
    return {"logical": [lx_value, ly_value], "profile": str(profile.get("profile", "v1"))}


def check_note(
    note: Any,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """檢查單一座標筆記是否符合定案格式，回傳問題清單（空清單＝通過）。"""
    profile = profile if profile is not None else load_profile()
    if not isinstance(note, dict):
        return ["座標筆記必須是 object"]
    keys = set(note)
    if keys != NOTE_KEYS:
        return [
            "座標筆記欄位必須恰為 logical+profile（禁止存物理座標），"
            f"目前為 {sorted(keys)}"
        ]
    logical = note["logical"]
    if (
        not isinstance(logical, list)
        or len(logical) != 2
        or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in logical
        )
    ):
        return ["logical 必須是 [x, y] 兩個數字"]
    issues: List[str] = []
    lx, ly = float(logical[0]), float(logical[1])
    if lx < 0 or ly < 0 or lx > coord.LOGICAL_WIDTH or ly > coord.LOGICAL_HEIGHT:
        issues.append(
            f"logical 座標 ({lx}, {ly}) 超出 "
            f"{coord.LOGICAL_WIDTH}x{coord.LOGICAL_HEIGHT} 範圍"
        )
    if note["profile"] != str(profile.get("profile")):
        issues.append(
            "coord_profile 版次不符：筆記="
            f"{note['profile']!r}，現在={profile.get('profile')!r}"
        )
    return issues


def check_template(
    template: Any,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """檢查模板（dict）內的所有座標筆記，回傳違規清單。"""
    profile = profile if profile is not None else load_profile()
    if not isinstance(template, dict):
        return [{"field": "<template>", "issues": ["template 必須是 object"]}]
    findings: List[Dict[str, Any]] = []
    notes: List[tuple] = []
    if "coord_note" in template:
        notes.append(("coord_note", template["coord_note"]))
    for index, note in enumerate(template.get("coord_notes") or []):
        notes.append((f"coord_notes[{index}]", note))
    for field, note in notes:
        issues = check_note(note, profile=profile)
        if issues:
            findings.append({"field": field, "issues": issues})
    return findings


def _main() -> None:
    parser = argparse.ArgumentParser(description="模板座標筆記檢查（logical+profile 定案格式）")
    subparsers = parser.add_subparsers(dest="command", required=True)

    note_parser = subparsers.add_parser("note", help="由視覺座標產生定案筆記")
    note_parser.add_argument("--x", type=float, required=True)
    note_parser.add_argument("--y", type=float, required=True)
    note_parser.add_argument("--mode", choices=("auto", "logical", "px2x", "crop"), default="auto")
    note_parser.add_argument("--crop", type=float, nargs=4, metavar=("X1", "Y1", "X2", "Y2"))

    check_parser = subparsers.add_parser("check", help="檢查模板檔的座標筆記")
    check_parser.add_argument("path")

    args = parser.parse_args()
    if args.command == "note":
        crop = tuple(args.crop) if args.crop is not None else None
        note = canonical_note(args.x, args.y, args.mode, crop)
        print(json.dumps(note, ensure_ascii=False))
    else:
        template = json.loads(Path(args.path).read_text(encoding="utf-8"))
        findings = check_template(template)
        print(
            json.dumps(
                {"ok": not findings, "findings": findings},
                ensure_ascii=False,
            )
        )
        if findings:
            raise SystemExit(2)


if __name__ == "__main__":
    _main()
