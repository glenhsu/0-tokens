"""M1' 層 A（ai_handoff 救援監看）單元測試。

涵蓋項目：
  1. handoff_bundle 組裝：假 last_error.png → target_crop.png（PII 保護不內嵌全圖）、
     expected_template.png、bundle.json 欄位齊全、原工作流 JSON 零污染
  2. staleness_warning 觸發邏輯：截圖距今 <=120 秒為 False，>120 秒為 True
  3. risk_level 推斷：hover/一般 click → read、type_text/key_combo → write、
     含 delete/submit 語意點擊 → destructive
  4. telemetry.jsonl 追加寫入且永不破壞既有行，並驗證符合 telemetry_schema.json
  5. norm → logical / physical 換算（以 4K/2x 1920×1080 coord_profile 驗證）
  6. ai_handoff_rescue --poll-once 整合流程（mock /api/replay/status、產出 report.md、
     destructive 步驟標記「僅人工，禁 AI 代行」、重複輪詢去重）
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any

import pytest

# 將 scripts/ 加入 sys.path 以便直接 import
REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ai_handoff_rescue as rescue  # noqa: E402
import coord_convert as cc  # noqa: E402
import handoff_bundle as hb  # noqa: E402


def _make_synthetic_png(
    path: Path,
    width: int = 1920,
    height: int = 1080,
    *,
    mark_box: tuple[int, int, int, int] = (900, 520, 960, 580),
) -> Path:
    """以純 stdlib 建立 8-bit RGB 測試用 PNG，並在指定區域填入辨識色塊。"""
    x0, y0, x1, y1 = mark_box
    base_row = bytearray(b"\x10\x20\x30" * width)
    rows: list[bytes] = []
    for y in range(height):
        if y0 <= y < y1:
            row = bytearray(base_row)
            for x in range(max(0, x0), min(width, x1)):
                row[x * 3 : x * 3 + 3] = b"\xff\x40\x20"
            rows.append(bytes(row))
        else:
            rows.append(bytes(base_row))
    return hb.write_png_from_rows(path, width, height, 2, rows)


def test_bundle_assembly_creates_target_crop_template_and_full_metadata(tmp_path: Path) -> None:
    """bundle 組裝應產出裁切圖與齊全 bundle.json，且絕不複製全螢幕或改動原工作流 JSON。"""
    rec_dir = tmp_path / "recordings"
    tpl_dir = rec_dir / "templates"
    tpl_dir.mkdir(parents=True)

    last_err_png = _make_synthetic_png(rec_dir / "last_error.png", 1920, 1080)
    tpl_png = _make_synthetic_png(tpl_dir / "step_012.png", 40, 24, mark_box=(0, 0, 40, 24))
    assert tpl_png.is_file()

    wf_path = tmp_path / "saved_workflows" / "Gemini_查詢.json"
    wf_path.parent.mkdir(parents=True)
    wf_raw = json.dumps(
        {
            "version": 2,
            "name": "Gemini 查詢",
            "coord_space": "logical",
            "dpi_scale": 2.0,
            "actions": [
                {"type": "wait", "duration_ms": 500},
                {
                    "type": "click",
                    "label": "點擊 Gemini 輸入框",
                    "x": 929,
                    "y": 576,
                    "thumb": "step_012.png",
                },
            ],
        },
        ensure_ascii=False,
        indent=2,
    )
    wf_path.write_text(wf_raw, encoding="utf-8")

    logs = [f"[INFO] line {i}" for i in range(30)]
    now = datetime(2026, 12, 23, 5, 30, 0, tzinfo=timezone.utc)
    shot_dt = now - timedelta(seconds=15)

    bundle_dir, bundle = hb.build_handoff_bundle(
        workflow="Gemini 查詢",
        last_error_png=last_err_png,
        out_base_dir=tmp_path / "handoff_bundle",
        workflow_file=wf_path,
        templates_dirs=[tpl_dir],
        step_idx=1,
        match_score=0.61,
        last_error_msg="模板相似度過低 0.61 < 0.75",
        logs=logs,
        failure_time=now,
        screenshot_time=shot_dt,
    )

    # 1. bundle 目錄與檔案檢查（含 PII 保護：不得出現全螢幕 last_error.png）
    assert (bundle_dir / "bundle.json").is_file()
    assert (bundle_dir / "target_crop.png").is_file()
    assert (bundle_dir / "expected_template.png").is_file()
    assert not (bundle_dir / "last_error.png").exists()

    # 2. 裁切尺寸應為預期座標 ±150px = 300x300（非全螢幕 1920x1080）
    crop_w, crop_h = hb.get_png_dimensions(bundle_dir / "target_crop.png")
    assert (crop_w, crop_h) == (300, 300)

    # 3. bundle.json 核心欄位齊全且日誌僅取尾 20 行
    assert bundle["workflow"] == "Gemini 查詢"
    assert bundle["step_idx"] == 1
    assert bundle["action"]["thumb"] == "step_012.png"
    assert bundle["match_score"] == 0.61
    assert bundle["failure_time"] == "2026-12-23T05:30:00Z"
    assert bundle["screenshot_time"] == "2026-12-23T05:29:45Z"
    assert bundle["staleness_warning"] is False
    assert len(bundle["logs_tail"]) == 20
    assert bundle["logs_tail"][0] == "[INFO] line 10"
    assert bundle["logs_tail"][-1] == "[INFO] line 29"
    assert bundle["artifacts"]["full_screen_embedded"] is False
    assert bundle["artifacts"]["target_crop"] == "target_crop.png"
    assert bundle["artifacts"]["expected_template"] == "expected_template.png"

    # 4. 原工作流 JSON 零污染（位元組完全一致）
    assert wf_path.read_text(encoding="utf-8") == wf_raw


def test_staleness_warning_triggers_over_120_seconds(tmp_path: Path) -> None:
    """截圖距今 <= 120 秒不警示；> 120 秒應觸發 staleness_warning=True。"""
    shot = _make_synthetic_png(tmp_path / "last_error.png", 640, 480)
    failure_dt = datetime(2026, 12, 23, 6, 0, 0, tzinfo=timezone.utc)

    # 剛好 120 秒（未超過）→ False
    _, b_fresh = hb.build_handoff_bundle(
        workflow="FreshWF",
        last_error_png=shot,
        out_base_dir=tmp_path / "bundles",
        failure_time=failure_dt,
        screenshot_time=failure_dt - timedelta(seconds=120),
    )
    assert b_fresh["screenshot_age_sec"] == 120.0
    assert b_fresh["staleness_warning"] is False

    # 121 秒（大於 120 秒）→ True；同時驗證透過檔案 mtime 自動判定
    stale_epoch = (failure_dt - timedelta(seconds=185)).timestamp()
    os.utime(shot, (stale_epoch, stale_epoch))
    _, b_stale = hb.build_handoff_bundle(
        workflow="StaleWF",
        last_error_png=shot,
        out_base_dir=tmp_path / "bundles",
        failure_time=failure_dt,
    )
    assert b_stale["screenshot_age_sec"] >= 184.0
    assert b_stale["staleness_warning"] is True


def test_risk_level_inference_rules() -> None:
    """risk_level 推斷：唯讀→read、type_text/key_combo→write、delete/submit 語意點擊→destructive。"""
    assert hb.infer_risk_level({"type": "hover", "label": "移到選單"}) == "read"
    assert hb.infer_risk_level({"type": "click", "label": "點擊複製按鈕"}) == "read"
    assert hb.infer_risk_level({"type": "type_text", "text": "hello", "label": "輸入查詢"}) == "write"
    assert hb.infer_risk_level({"type": "key_combo", "key": "c", "modifiers": ["ctrl"]}) == "write"
    assert hb.infer_risk_level({"type": "click", "label": "Submit Order"}) == "destructive"
    assert hb.infer_risk_level({"type": "click", "label": "刪除全部紀錄"}) == "destructive"
    assert hb.infer_risk_level({"type": "click", "thumb": "btn_delete_confirm.png"}) == "destructive"
    assert hb.infer_risk_level({"type": "key_combo", "key": "delete", "modifiers": []}) == "destructive"


def test_telemetry_jsonl_append_only_preserves_existing_lines(tmp_path: Path) -> None:
    """telemetry.jsonl 必須純追加寫入，不得改動或破壞既有行，且需符合 telemetry_schema.json。"""
    schema = json.loads((SCRIPTS_DIR / "telemetry_schema.json").read_text(encoding="utf-8"))
    required_keys = set(schema["required"])

    tel_path = tmp_path / "telemetry.jsonl"
    existing_line = json.dumps(
        {
            "ts": "2026-12-23T01:00:00Z",
            "event": "failed",
            "workflow": "Legacy WF",
            "step_idx": 0,
            "match_score": 0.55,
            "risk_level": "read",
            "handoff_triggered": False,
            "outcome": "recorded",
            "notes": "existing history line",
        },
        ensure_ascii=False,
    )
    tel_path.write_text(existing_line + "\n", encoding="utf-8")

    new_rec = {
        "ts": "2026-12-23T05:15:00Z",
        "event": "rescue_attempt",
        "workflow": "Gemini 查詢",
        "step_idx": 4,
        "match_score": 0.62,
        "risk_level": "write",
        "handoff_triggered": True,
        "outcome": "report_ready",
        "notes": "mode=low_match_score",
    }
    rescue.append_telemetry(tel_path, new_rec)

    lines = tel_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    # 第一行既有紀錄須原封不動保留
    assert lines[0] == existing_line
    parsed_second = json.loads(lines[1])
    assert set(parsed_second.keys()) == required_keys
    assert parsed_second == new_rec

    # 不合法 event 應被拒絕且不寫入檔案
    with pytest.raises(ValueError):
        rescue.append_telemetry(tel_path, {**new_rec, "event": "invalid_event"})
    assert len(tel_path.read_text(encoding="utf-8").splitlines()) == 2


def test_norm_to_logical_and_physical_with_4k_2x_profile() -> None:
    """使用 4K / dpi_scale=2.0 / logical 1920x1080 profile 驗證 norm→logical 與 origin_correction。"""
    prof = cc.load_profile()  # scripts/coord_profile.json (3840x2160 / 1920x1080 / 2.0)
    assert (prof.logical_w, prof.logical_h) == (1920, 1080)
    assert prof.dpi_scale == 2.0

    # 畫面中心 (0.5, 0.5) → logical (960, 540) → physical (1920, 1080)
    assert rescue.norm_to_logical(0.5, 0.5, profile=prof) == (960, 540)
    assert rescue.norm_to_physical(0.5, 0.5, profile=prof) == (1920, 1080)

    # 已知參考點：Gemini 輸入框 (929, 576) 歸一化往返精準還原
    xn, yn = rescue.pixel_to_norm(929, 576, 1920, 1080)
    assert rescue.norm_to_logical(xn, yn, profile=prof) == (929, 576)

    # 帶 origin_correction (dx=10, dy=-6) 時，norm_to_physical 透過 coord_convert 套用校正
    drifted = prof.with_origin_correction(10, -6)
    assert rescue.norm_to_logical(0.5, 0.5, profile=drifted) == (960, 540)
    assert rescue.norm_to_physical(0.5, 0.5, profile=drifted) == (1930, 1074)
    assert rescue.norm_to_logical(0.5, 0.5, profile=drifted, apply_origin_correction=True) == (965, 537)


def test_poll_once_destructive_gate_report_and_deduplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--poll-once 偵測失敗後應組包、產出 report.md（含 destructive 警告）、追加 telemetry 並去重。"""
    shot = _make_synthetic_png(tmp_path / "last_error.png", 1920, 1080)
    wf_dir = tmp_path / "saved_workflows"
    wf_dir.mkdir()
    wf_file = wf_dir / "Order_Submit.json"
    wf_original = json.dumps(
        {
            "version": 2,
            "name": "Order Submit",
            "coord_space": "logical",
            "dpi_scale": 2.0,
            "actions": [
                {"type": "click", "label": "Submit Payment 送出訂單", "x": 960, "y": 540},
            ],
        },
        ensure_ascii=False,
    )
    wf_file.write_text(wf_original, encoding="utf-8")

    fake_status = {
        "running": False,
        "logs": [
            "[INFO] 準備重播 Order_Submit.json ...",
            "[STEP] 步驟 1 嘗試匹配模板 score=0.58",
        ],
        "last_error": "步驟 1 模板相似度過低 similarity=0.58",
        "finished_at": 1766467000.0,
        "has_error_screenshot": True,
    }

    class _FakeResp:
        status_code = 200
        content = b""

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return fake_status

    monkeypatch.setattr(rescue.requests, "get", lambda url, timeout=5.0: _FakeResp())

    out_dir = tmp_path / "handoff_bundle"
    tel_path = tmp_path / "telemetry.jsonl"

    res1 = rescue.poll_once(
        engine_url="http://127.0.0.1:8791",
        out_base_dir=out_dir,
        telemetry_path=tel_path,
        last_error_png=shot,
        workflow_dirs=[wf_dir],
    )
    assert res1["triggered"] is True
    assert res1["risk_level"] == "destructive"
    assert res1["failure_mode"] == "low_match_score"

    report_text = Path(res1["report_path"]).read_text(encoding="utf-8")
    assert "僅人工，禁 AI 代行" in report_text
    assert "x_norm=" in report_text and "y_norm=" in report_text
    assert "coord_profile.logical" in report_text

    # telemetry 應追加 formed + rescue_attempt 兩行
    tel_rows = [json.loads(ln) for ln in tel_path.read_text(encoding="utf-8").splitlines()]
    assert len(tel_rows) == 2
    assert [r["event"] for r in tel_rows] == ["formed", "rescue_attempt"]
    assert tel_rows[-1]["outcome"] == "manual_only_destructive"
    assert tel_rows[-1]["handoff_triggered"] is True

    # 同一筆失敗再次輪詢應自動去重，不重複組包
    res2 = rescue.poll_once(
        engine_url="http://127.0.0.1:8791",
        out_base_dir=out_dir,
        telemetry_path=tel_path,
        last_error_png=shot,
        workflow_dirs=[wf_dir],
    )
    assert res2["triggered"] is False
    assert res2["reason"] == "already_handled"

    # 原工作流 JSON 零污染
    assert wf_file.read_text(encoding="utf-8") == wf_original


def test_stdlib_png_crop_matches_opencv_filtered_png_pixels(tmp_path: Path) -> None:
    """純 stdlib PNG 裁剪應能正確解碼 OpenCV 輸出（含 Sub/Up/Average/Paeth filter）並像素精準一致。"""
    import cv2
    import numpy as np

    # 建立含線性漸層與雜訊之 400x300 影像（會觸發 zlib/PNG Paeth 等 filter）
    yy, xx = np.mgrid[0:300, 0:400]
    img = np.stack(
        [(xx * 3) % 256, (yy * 5) % 256, ((xx + yy) * 2) % 256],
        axis=-1,
    ).astype(np.uint8)
    src_png = tmp_path / "cv_last_error.png"
    dst_png = tmp_path / "target_crop.png"
    assert cv2.imwrite(str(src_png), img)

    cw, ch = hb.crop_png(src_png, (50, 40, 210, 190), dst_png)
    assert (cw, ch) == (160, 150)

    cropped = cv2.imread(str(dst_png))
    assert cropped is not None
    assert cropped.shape == (150, 160, 3)
    assert np.array_equal(cropped, img[40:190, 50:210])

