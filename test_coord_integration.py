"""第 2、3 層整合測試：check_templates（筆記定案格式）＋ preflight_coord（派工擋關）。

執行方式：python3 test_coord_integration.py 或 python3 -m pytest test_coord_integration.py
"""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import check_templates  # noqa: E402
import coord  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "preflight_coord", ROOT / "scripts" / "preflight_coord.py"
)
preflight_coord = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(preflight_coord)

PROFILE = check_templates.load_profile()


def _base_workflow(**overrides):
    wf = {
        "name": "preflight-test",
        "coord_space": "logical",
        "dpi_scale": 2,
        "monitors": [
            {"id": "primary", "logical_size": [1470, 956], "dpi_scale": 2}
        ],
        "actions": [
            {"type": "click", "match_mode": "coord", "x": 929, "y": 576},
        ],
    }
    wf.update(overrides)
    return wf


# --- 第 3 層：preflight 三案例 -------------------------------------------------

def test_preflight_monitors_match_pass():
    """monitors 一致 → 通過，无需換算。"""
    result = preflight_coord.preflight(_base_workflow(), PROFILE)
    assert result["ok"] is True
    assert result["converted"] is False
    assert result["coord_space"] == "logical"
    assert result["output"] is None


def test_preflight_monitors_mismatch_blocks():
    """monitors 不一致（1920x1080）→ 擋下並附原因。"""
    wf = _base_workflow(
        monitors=[
            {"id": "primary", "logical_size": [1920, 1080], "dpi_scale": 2}
        ]
    )
    try:
        preflight_coord.preflight(wf, PROFILE)
    except preflight_coord.PreflightBlocked as exc:
        assert "monitors 不一致" in exc.reason
    else:
        raise AssertionError("monitors 不一致時應該擋下")


def test_preflight_auto_conversion_correct():
    """px2x workflow → 自動換算：(2412,1628) → logical (1206,814)。"""
    wf = _base_workflow(
        coord_space="px2x",
        actions=[{"type": "click", "match_mode": "coord", "x": 2412, "y": 1628}],
    )
    with tempfile.TemporaryDirectory() as tmp:
        out = str(Path(tmp) / "converted.json")
        result = preflight_coord.preflight(wf, PROFILE, out_path=out)
        assert result["ok"] is True
        assert result["converted"] is True
        converted = json.loads(Path(out).read_text(encoding="utf-8"))
        assert converted["coord_space"] == "logical"
        action = converted["actions"][0]
        assert (action["x"], action["y"]) == (1206.0, 814.0)
        # 原 workflow 不被修改（deepcopy）
        assert wf["actions"][0]["x"] == 2412


def test_preflight_dpi_mismatch_blocks():
    wf = _base_workflow(dpi_scale=1.5)
    try:
        preflight_coord.preflight(wf, PROFILE)
    except preflight_coord.PreflightBlocked as exc:
        assert "dpi_scale 不一致" in exc.reason
    else:
        raise AssertionError("dpi_scale 不一致時應該擋下")


def test_preflight_missing_coord_space_blocks():
    wf = _base_workflow()
    del wf["coord_space"]
    try:
        preflight_coord.preflight(wf, PROFILE)
    except preflight_coord.PreflightBlocked as exc:
        assert "coord_space" in exc.reason
    else:
        raise AssertionError("缺少 coord_space 時應該擋下")


def test_preflight_hallucination_blocks():
    """px2x 換算後超出 logical 範圍 → 幻覺座標擋下。"""
    wf = _base_workflow(
        coord_space="px2x",
        actions=[{"type": "click", "x": 5000, "y": 6000}],
    )
    try:
        preflight_coord.preflight(wf, PROFILE)
    except preflight_coord.PreflightBlocked as exc:
        assert "幻覺" in exc.reason
    else:
        raise AssertionError("幻覺座標時應該擋下")


def test_preflight_no_monitors_passes():
    """workflow 未宣告 monitors → 視為 primary，放行。"""
    wf = _base_workflow()
    del wf["monitors"]
    result = preflight_coord.preflight(wf, PROFILE)
    assert result["ok"] is True


def test_preflight_converts_all_coordinate_fields():
    """點對＋純量＋region 欄位全部換算。"""
    wf = _base_workflow(
        coord_space="px2x",
        actions=[
            {
                "type": "drag_drop",
                "x": 1000, "y": 1000, "to_x": 2000, "to_y": 1600,
                "offset_x": 10, "offset_y": 20,
            },
            {
                "type": "smart_find_click",
                "min_x": 100, "max_x": 2900, "min_y": 0, "max_y": 1912,
                "focus_x": 1470, "focus_y": 956,
            },
            {
                "type": "wait_stable",
                "region": {"x": 200, "y": 400, "width": 600, "height": 300},
            },
        ],
    )
    with tempfile.TemporaryDirectory() as tmp:
        out = str(Path(tmp) / "converted.json")
        result = preflight_coord.preflight(wf, PROFILE, out_path=out)
        converted = json.loads(Path(out).read_text(encoding="utf-8"))
        drag, find, wait = converted["actions"]
        assert (drag["to_x"], drag["to_y"]) == (1000.0, 800.0)
        assert (drag["offset_x"], drag["offset_y"]) == (5.0, 10.0)
        assert (find["min_x"], find["max_x"]) == (50.0, 1450.0)
        assert (find["focus_x"], find["focus_y"]) == (735.0, 478.0)
        region = wait["region"]
        assert (region["x"], region["y"]) == (100.0, 200.0)
        assert (region["width"], region["height"]) == (300.0, 150.0)
        assert result["converted_fields"] == 16


# --- 第 2 層：check_templates 筆記定案格式 ------------------------------------

def test_canonical_note_px2x():
    note = check_templates.canonical_note(2412, 1628, "px2x", profile=PROFILE)
    assert note == {"logical": [1206.0, 814.0], "profile": "v1"}


def test_canonical_note_crop():
    note = check_templates.canonical_note(
        40, 348, "crop", crop=(0, 1300, 300, 1912), profile=PROFILE
    )
    assert note["logical"] == [20.0, 824.0]


def test_canonical_note_hallucination_raises():
    try:
        check_templates.canonical_note(5000, 6000, "auto", profile=PROFILE)
    except ValueError as exc:
        assert "幻覺" in str(exc)
    else:
        raise AssertionError("幻覺座標應該 raise")


def test_check_note_canonical_format_passes():
    assert check_templates.check_note(
        {"logical": [929, 576], "profile": "v1"}, profile=PROFILE
    ) == []


def test_check_note_rejects_physical_storage():
    issues = check_templates.check_note(
        {"physical": [1858, 1152], "profile": "v1"}, profile=PROFILE
    )
    assert issues and "物理" in issues[0]


def test_check_note_rejects_stale_profile_version():
    issues = check_templates.check_note(
        {"logical": [929, 576], "profile": "v0"}, profile=PROFILE
    )
    assert issues and "版次" in issues[0]


# --- CLI 端對端 ---------------------------------------------------------------

def test_preflight_cli_exit_codes():
    with tempfile.TemporaryDirectory() as tmp:
        good = Path(tmp) / "good.json"
        good.write_text(json.dumps(_base_workflow()), encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "preflight_coord.py"),
                "--workflow",
                str(good),
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert json.loads(proc.stdout)["ok"] is True

        bad = Path(tmp) / "bad.json"
        bad.write_text(
            json.dumps(
                _base_workflow(
                    monitors=[
                        {
                            "id": "primary",
                            "logical_size": [1920, 1080],
                            "dpi_scale": 2,
                        }
                    ]
                )
            ),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "preflight_coord.py"),
                "--workflow",
                str(bad),
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 2
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False and "monitors 不一致" in payload["reason"]


def main() -> None:
    tests = [
        value
        for key, value in sorted(globals().items())
        if key.startswith("test_") and callable(value)
    ]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"{len(tests)} tests")
    print("PASS")


if __name__ == "__main__":
    main()
