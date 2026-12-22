"""scripts/coord_convert.py 單元測試。

驗證重點：
  1. 預設 4K / 2x profile 載入與結構驗證
  2. 4K / 2x 四向轉換與 round-trip 一致性
  3. 多螢幕 origin 偏移（正值與負值 left/top）
  4. origin_correction 套用（含奇數實體像素偏移）與 round-trip
  5. 批次轉換（list 進出）與指定 image_size 換算
  6. CLI（px2logical / logical2px / logical2physical / physical2logical / --json / --profile）
  7. --verify 產生十字標記圖檔與 --calibrate / --fix 寫回 origin_correction
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

# 將 scripts/ 加入 sys.path 以便直接 import coord_convert
REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import coord_convert as cc  # noqa: E402


@pytest.fixture()
def profile_4k() -> cc.CoordProfile:
    """標準 4K / 2x 固定式 profile（origin=(0, 0), correction=(0, 0)）。"""
    return cc.CoordProfile(
        screen=0,
        left=0,
        top=0,
        physical_w=3840,
        physical_h=2160,
        logical_w=1920,
        logical_h=1080,
        dpi_scale=2.0,
        origin_dx=0,
        origin_dy=0,
    )


def test_default_profile_file_loads_4k_2x() -> None:
    """預設 scripts/coord_profile.json 應為 4K / 2x 設定且可正常載入。"""
    prof = cc.load_profile()
    assert prof.screen == 0
    assert prof.left == 0 and prof.top == 0
    assert (prof.physical_w, prof.physical_h) == (3840, 2160)
    assert (prof.logical_w, prof.logical_h) == (1920, 1080)
    assert prof.dpi_scale == 2.0
    assert (prof.origin_dx, prof.origin_dy) == (0, 0)


def test_4k_2x_round_trip_all_four_directions(profile_4k: cc.CoordProfile) -> None:
    """4K / 2x profile 下，logical↔physical 與 logical↔px 皆應精準 round-trip。"""
    sample_logical = [(0, 0), (1, 1), (960, 540), (1919, 1079), (1920, 1080)]
    for lx, ly in sample_logical:
        phys_x, phys_y = cc.to_physical(lx, ly, profile=profile_4k)
        assert (phys_x, phys_y) == (lx * 2, ly * 2)
        assert cc.to_logical(phys_x, phys_y, profile=profile_4k) == (lx, ly)

        px_x, px_y = cc.logical_to_px(lx, ly, profile=profile_4k)
        assert (px_x, px_y) == (lx * 2, ly * 2)
        assert cc.px_to_logical(px_x, px_y, profile=profile_4k) == (lx, ly)


def test_monitor_origin_offset_positive_and_negative() -> None:
    """多螢幕 origin 偏移（含右側正偏移與左側負偏移）應正確套用於 physical，但不影響螢幕本地 px。"""
    right_mon = cc.CoordProfile(
        screen=1,
        left=3840,
        top=120,
        physical_w=3840,
        physical_h=2160,
        logical_w=1920,
        logical_h=1080,
        dpi_scale=2.0,
    )
    assert cc.to_physical(100, 200, profile=right_mon) == (4040, 520)
    assert cc.to_logical(4040, 520, profile=right_mon) == (100, 200)
    # 螢幕本地截圖像素不含桌面 left/top 偏移
    assert cc.logical_to_px(100, 200, profile=right_mon) == (200, 400)
    assert cc.px_to_logical(200, 400, profile=right_mon) == (100, 200)

    left_mon = cc.CoordProfile(
        screen=2,
        left=-3840,
        top=-100,
        physical_w=3840,
        physical_h=2160,
        logical_w=1920,
        logical_h=1080,
        dpi_scale=2.0,
    )
    phys = cc.to_physical(500, 300, profile=left_mon)
    assert phys == (-2840, 500)
    assert cc.to_logical(*phys, profile=left_mon) == (500, 300)


def test_origin_correction_apply_and_round_trip(profile_4k: cc.CoordProfile) -> None:
    """套用 origin_correction（含正負與奇數實體像素偏移）後仍應精準 round-trip。"""
    drifted = cc.CoordProfile(
        screen=1,
        left=3840,
        top=100,
        physical_w=3840,
        physical_h=2160,
        logical_w=1920,
        logical_h=1080,
        dpi_scale=2.0,
        origin_dx=7,
        origin_dy=-5,
    )
    # logical (500, 300) -> 3840 + 7 + 1000 = 4847, 100 - 5 + 600 = 695
    assert cc.to_physical(500, 300, profile=drifted) == (4847, 695)
    assert cc.to_logical(4847, 695, profile=drifted) == (500, 300)
    # 停用 correction 時應回到純 left/top 換算
    assert cc.to_physical(500, 300, profile=drifted, apply_correction=False) == (4840, 700)
    assert cc.to_logical(4840, 700, profile=drifted, apply_correction=False) == (500, 300)

    # 也驗證透過 dict 傳入 profile（無須先轉 CoordProfile）
    d = profile_4k.with_origin_correction(-12, 8).to_dict()
    assert cc.to_physical(960, 540, profile=d) == (1908, 1088)
    assert cc.to_logical(1908, 1088, profile=d) == (960, 540)


def test_batch_and_custom_image_size(profile_4k: cc.CoordProfile) -> None:
    """批次轉換（list 進出）與邏輯解析度截圖（1920x1080 last_error.png）換算應正確。"""
    pts = [(0, 0), (100, 200), (960, 540)]
    phys_list = cc.to_physical_batch(pts, profile=profile_4k)
    assert phys_list == [(0, 0), (200, 400), (1920, 1080)]
    assert cc.to_logical_batch(phys_list, profile=profile_4k) == pts

    assert cc.convert_batch(pts, "logical2px", profile=profile_4k) == phys_list
    assert cc.convert_batch(phys_list, "px2logical", profile=profile_4k) == pts
    assert cc.convert_batch([], "logical2physical", profile=profile_4k) == []

    # 若截圖以邏輯解析度 1920x1080 存檔（如 recordings/last_error.png），比例為 1:1
    assert cc.px_to_logical(960, 540, profile=profile_4k, image_size=(1920, 1080)) == (960, 540)
    assert cc.logical_to_px(960, 540, profile=profile_4k, image_size=(1920, 1080)) == (960, 540)


def test_cli_four_commands_with_json_and_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI 四向子指令應支援 --json 與 --profile（前後位置皆可）。"""
    prof_path = tmp_path / "custom_profile.json"
    cc.save_profile(
        cc.CoordProfile(
            screen=1,
            left=1920,
            top=50,
            physical_w=3840,
            physical_h=2160,
            logical_w=1920,
            logical_h=1080,
            dpi_scale=2.0,
            origin_dx=4,
            origin_dy=-6,
        ),
        prof_path,
    )

    rc = cc.main(["logical2physical", "100", "200", "--profile", str(prof_path), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert (out["x"], out["y"]) == (2124, 444)

    rc = cc.main(["--profile", str(prof_path), "--json", "physical2logical", "2124", "444"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["x"], out["y"]) == (100, 200)

    rc = cc.main(["logical2px", "100", "200", "--profile", str(prof_path), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["x"], out["y"]) == (200, 400)

    rc = cc.main(["px2logical", "200", "400", "--profile", str(prof_path), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["x"], out["y"]) == (100, 200)


def test_verify_draws_crosshair_and_writes_png(
    tmp_path: Path, profile_4k: cc.CoordProfile
) -> None:
    """verify_coordinates 應將十字標記繪製於轉換座標並輸出 PNG。"""
    out_png = tmp_path / "verify.png"

    def fake_capture(prof: cc.CoordProfile) -> Image.Image:
        return Image.new("RGB", (prof.physical_w, prof.physical_h), (0, 0, 0))

    res = cc.verify_coordinates(
        [(960, 540), (100, 200)],
        profile=profile_4k,
        output_path=out_png,
        capture_fn=fake_capture,
    )
    assert res["ok"] is True
    assert out_png.is_file()
    assert res["points"][0]["physical"] == [1920, 1080]
    assert res["points"][1]["image_px"] == [200, 400]

    with Image.open(out_png) as img:
        assert img.size == (3840, 2160)
        # 十字中心像素應已被標記成非黑色
        assert img.getpixel((1920, 1080)) != (0, 0, 0)
        assert img.getpixel((200, 400)) != (0, 0, 0)


def test_calibrate_measure_and_fix_persists_origin_correction(
    tmp_path: Path, profile_4k: cc.CoordProfile, capsys: pytest.CaptureFixture[str]
) -> None:
    """--calibrate 應計算漂移；未帶 --fix 不改檔，帶 --fix 寫回 origin_correction 且具冪等性。"""
    prof_path = tmp_path / "coord_profile.json"
    cc.save_profile(profile_4k, prof_path)

    # 僅量測（不加 --fix）
    rc = cc.main(
        [
            "--calibrate",
            "500",
            "300",
            "--actual",
            "1006",
            "596",
            "--profile",
            str(prof_path),
            "--json",
        ]
    )
    assert rc == 0
    res1 = json.loads(capsys.readouterr().out)
    assert res1["fixed"] is False
    assert res1["delta"] == {"dx": 6, "dy": -4}
    assert res1["origin_correction"] == {"dx": 6, "dy": -4}
    assert cc.load_profile(prof_path).origin_dx == 0

    # 加上 --fix 固定寫回 profile
    rc = cc.main(
        [
            "--calibrate",
            "500",
            "300",
            "--actual",
            "1006",
            "596",
            "--fix",
            "--profile",
            str(prof_path),
            "--json",
        ]
    )
    assert rc == 0
    res2 = json.loads(capsys.readouterr().out)
    assert res2["fixed"] is True
    updated = cc.load_profile(prof_path)
    assert (updated.origin_dx, updated.origin_dy) == (6, -4)
    assert cc.to_physical(500, 300, profile=updated) == (1006, 596)

    # 重複校準同一點應收斂為 delta = (0, 0)
    res3 = cc.calibrate_origin(500, 300, profile_path=prof_path, actual=(1006, 596))
    assert res3["delta"] == {"dx": 0, "dy": 0}
    assert res3["origin_correction"] == {"dx": 6, "dy": -4}


def test_profile_validation_errors(tmp_path: Path) -> None:
    """缺少 profile 或無效 dpi_scale 時應直接報錯，不做動態猜測。"""
    with pytest.raises(FileNotFoundError):
        cc.load_profile(tmp_path / "nonexistent.json")

    with pytest.raises(ValueError):
        cc.CoordProfile(
            screen=0,
            left=0,
            top=0,
            physical_w=3840,
            physical_h=2160,
            logical_w=1920,
            logical_h=1080,
            dpi_scale=0.0,
        )


def test_check_workflow_passes_when_matching(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--check-workflow：工作流與固定 4K/2x profile 一致時應回傳 exit 0 與 {"ok": true}。"""
    wf_path = tmp_path / "ok_workflow.json"
    wf_path.write_text(
        json.dumps(
            {
                "version": 2,
                "name": "Match Test",
                "coord_space": "logical",
                "dpi_scale": 2.0,
                "monitors": [
                    {
                        "screen": 0,
                        "left": 0,
                        "top": 0,
                        "physical_width": 3840,
                        "physical_height": 2160,
                        "logical_width": 1920,
                        "logical_height": 1080,
                        "dpi_scale": 2.0,
                    }
                ],
                "actions": [{"type": "click", "x": 929, "y": 576}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rc = cc.main(["--check-workflow", str(wf_path)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["profile_version"] == "v1"
    assert out["checked"]["monitors_checked"] == 1

    # 倉庫內建範例（無 monitors 欄位之純鍵盤流程）也應通過
    example_wf = REPO_ROOT / "examples" / "example_winr_notepad_type.json"
    rc_ex = cc.main(["--check-workflow", str(example_wf)])
    assert rc_ex == 0
    out_ex = json.loads(capsys.readouterr().out)
    assert out_ex["ok"] is True


def test_check_workflow_blocks_on_dpi_and_monitor_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--check-workflow：dpi_scale 或 monitors[] 不一致時應回傳 exit 2，並輸出差異與換算建議。"""
    wf_path = tmp_path / "mismatch_dpi.json"
    wf_path.write_text(
        json.dumps(
            {
                "version": 2,
                "name": "DPI 1.5x Workflow",
                "coord_space": "logical",
                "dpi_scale": 1.5,
                "monitors": [
                    {
                        "screen": 0,
                        "left": 0,
                        "top": 0,
                        "physical_width": 3840,
                        "physical_height": 2160,
                        "logical_width": 2560,
                        "logical_height": 1440,
                        "dpi_scale": 1.5,
                    }
                ],
                "actions": [
                    {"type": "click", "label": "畫面中心", "x": 1280, "y": 720},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rc = cc.main(["--check-workflow", str(wf_path)])
    assert rc == 2
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    mismatch_fields = {m["field"] for m in out["mismatches"]}
    assert "dpi_scale" in mismatch_fields
    assert "monitors[0].logical_width" in mismatch_fields
    assert "monitors[0].dpi_scale" in mismatch_fields
    # 1.5x 下 (1280, 720) 對應實體 (1920, 1080) → 2.0x 下換算建議應為邏輯 (960, 540)
    assert len(out["suggestions"]) == 1
    sug = out["suggestions"][0]
    assert sug["original"] == [1280, 720]
    assert sug["suggested_logical"] == [960, 540]
    assert sug["target_physical"] == [1920, 1080]


def test_check_workflow_blocks_on_physical_coord_space(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--check-workflow：coord_space 非 logical 時應回傳 exit 2 並提供轉 logical 建議。"""
    wf_path = tmp_path / "physical_space.json"
    wf_path.write_text(
        json.dumps(
            {
                "version": 2,
                "name": "Physical Coord Workflow",
                "coord_space": "physical",
                "dpi_scale": 2.0,
                "actions": [{"type": "click", "label": "Gemini 輸入框", "x": 1858, "y": 1152}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rc = cc.main(["--check-workflow", str(wf_path)])
    assert rc == 2
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert any(m["field"] == "coord_space" for m in out["mismatches"])
    assert out["suggestions"][0]["suggested_logical"] == [929, 576]


def test_check_templates_uses_converter_and_reports_profile_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """check_templates.py 應透過 coord_convert 換算座標並於報表顯示 profile 版次（version 或 mtime）。"""
    import check_templates as ct

    # 建立具獨特紋理的 1920x1080 邏輯截圖與 40x40 模板（放置於中心 (960, 540) 附近）
    rng = np.random.default_rng(42)
    screen = np.zeros((1080, 1920, 3), dtype=np.uint8)
    tpl = rng.integers(30, 240, size=(40, 40, 3), dtype=np.uint8)
    # 模板左上角放於 (940, 520)，中心正好在邏輯座標 (960, 540) → 實體 (1920, 1080)
    screen[520:560, 940:980] = tpl

    shot_path = tmp_path / "last_error.png"
    tpl_dir = tmp_path / "templates"
    tpl_dir.mkdir()
    cv2.imwrite(str(shot_path), screen)
    cv2.imwrite(str(tpl_dir / "btn_center.png"), tpl)

    rc = ct.main([str(shot_path), "--templates-dir", str(tpl_dir)])
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "profile" in stdout
    assert "v1" in stdout
    assert "(960, 540)" in stdout
    assert "(1920, 1080)" in stdout

    # 無 version 欄位的 profile 應自動回退為 mtime:...
    no_ver_path = tmp_path / "no_ver_profile.json"
    no_ver_dict = cc.load_profile().to_dict()
    no_ver_dict.pop("version", None)
    no_ver_path.write_text(json.dumps(no_ver_dict), encoding="utf-8")
    ver_fallback = cc.get_profile_version(no_ver_path)
    assert ver_fallback.startswith("mtime:")


@pytest.mark.skipif(sys.platform != "win32", reason="run_0tokens.ps1 僅於 Windows PowerShell 驗證")
def test_run_0tokens_ps1_preflight_blocks_mismatched_and_allows_matching(
    tmp_path: Path,
) -> None:
    """run_0tokens.ps1 v3.2 應於重播前攔截不符 profile 的工作流（exit 2），符合時才放行。"""
    ps_script = SCRIPTS_DIR / "run_0tokens.ps1"
    # 建立隔離的假引擎目錄（replay_actions.py 僅印出 OK JSON）
    marker = tmp_path / "replayed.txt"
    (tmp_path / "replay_actions.py").write_text(
        f"from pathlib import Path\nPath(r'{marker}').write_text('RAN', encoding='utf-8')\n"
        "print('{\"ok\": true, \"mock\": true}')\n",
        encoding="utf-8",
    )

    bad_wf = tmp_path / "bad_wf.json"
    bad_wf.write_text(
        json.dumps({"version": 2, "name": "Bad", "coord_space": "logical", "dpi_scale": 1.25, "actions": []}),
        encoding="utf-8",
    )
    good_wf = tmp_path / "good_wf.json"
    good_wf.write_text(
        json.dumps({"version": 2, "name": "Good", "coord_space": "logical", "dpi_scale": 2.0, "actions": []}),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["USERPROFILE"] = str(tmp_path)
    env["ZERO_TOKENS_EXE"] = ""
    env["ZERO_TOKENS_DIR"] = str(tmp_path)

    # 1. 不一致的工作流：應被 Preflight 擋下（exit 2），且不得執行 replay_actions.py
    proc_bad = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script), "-Workflow", str(bad_wf)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_bad.returncode == 2
    assert not marker.exists()
    bad_payload = json.loads(proc_bad.stdout)
    assert bad_payload["ok"] is False
    assert any(m["field"] == "dpi_scale" for m in bad_payload["mismatches"])

    # 2. 一致的工作流：應通過 Preflight 並執行 replay_actions.py
    proc_good = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script), "-Workflow", str(good_wf)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_good.returncode == 0
    assert marker.exists()
    assert json.loads(proc_good.stdout)["ok"] is True
