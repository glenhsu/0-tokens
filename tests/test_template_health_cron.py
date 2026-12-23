# -*- coding: utf-8 -*-
"""template_health_cron 單元測試（≥8 案例：載入路徑／熔斷／分級／反查／唯讀保證）。"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pytest  # noqa: E402

tc = pytest.importorskip("cv2")  # T3 依賴 cv2（無則跳過）
import numpy as np  # noqa: E402

import template_health_cron as thc  # noqa: E402

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


# ---------------------------------------------------------------------------
# 假環境建構
# ---------------------------------------------------------------------------
def make_engine_dir(tmp_path, with_root_decoy: bool = False):
    """假引擎目錄：templates/＋recordings/{session_*,sess_*}/templates＋saved_workflows/。"""
    eng = tmp_path / "engine"
    (eng / "templates").mkdir(parents=True)
    (eng / "recordings" / "session_20261222" / "templates").mkdir(parents=True)
    (eng / "recordings" / "sess_20261223" / "templates").mkdir(parents=True)
    (eng / "saved_workflows").mkdir()
    (eng / "reports").mkdir()
    # 引擎根放 scripts/check_templates.py 複製品（模擬同源載入）
    (eng / "scripts").mkdir()
    src = os.path.join(REPO_ROOT, "scripts", "check_templates.py")
    (eng / "scripts" / "check_templates.py").write_bytes(open(src, "rb").read())
    if with_root_decoy:
        (eng / "check_templates.py").write_text("# decoy: 座標筆記檢查器（非 OpenCV 版）", encoding="utf-8")
    return eng


def save_png(path, arr):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tc.imwrite(str(path), arr)


def white_png():
    return np.full((24, 24, 3), 245, dtype=np.uint8)


def noisy_png(seed=1):
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, (32, 32, 3), dtype=np.uint8)


def workflow引用(tmp_engine, name, thumb):
    wf = {"version": 2, "name": name, "action_count": 1,
          "actions": [{"type": "smart_find_click", "thumb": thumb}]}
    with open(tmp_engine / "saved_workflows" / f"{name}.json", "w", encoding="utf-8") as f:
        json.dump(wf, f, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 測試
# ---------------------------------------------------------------------------
def test_01_loads_scripts_copy_not_root_decoy(tmp_path):
    eng = make_engine_dir(tmp_path, with_root_decoy=True)
    mod = thc.load_check_templates(str(eng))
    assert mod is not None
    assert os.path.normpath(mod.__file__).endswith(
        os.path.join("scripts", "check_templates.py"))  # HR-1：絕不誤載根目錄座標檢查器


def test_02_black_screen_aborts_with_no_recommendations(tmp_path):
    eng = make_engine_dir(tmp_path)
    save_png(eng / "templates" / "t1.png", noisy_png())
    black = np.zeros((1080, 1920, 3), dtype=np.uint8)
    shot = tmp_path / "black.png"
    save_png(shot, black)
    args = thc.build_parser().parse_args(
        ["--engine-dir", str(eng), "--screenshot", str(shot)])
    code, result = thc.run_report(args)
    assert code == thc.EXIT_ABORTED_SCREEN
    assert result["status"] == thc.ST_EXIT
    assert result["recommendations"] == []  # 清空建議（防假陽性全軍覆沒）


def test_03_white_template_graded_disable(tmp_path):
    g = thc.grade_template({}, tpl_stddev=0.5, white_ratio=0.98)
    assert g == "DISABLE_RECOMMENDED"


def test_04_stale_template_graded_resnip(tmp_path):
    g = thc.grade_template({"max": 0.6, "margin": 0.08}, tpl_stddev=15.0, white_ratio=0.1)
    assert g == "RESNIP_RECOMMENDED"


def test_05_healthy_template_graded_ok(tmp_path):
    g = thc.grade_template({"max": 0.9, "margin": 0.12}, tpl_stddev=20.0, white_ratio=0.05)
    assert g == "OK"


def test_06_scan_covers_session_and_sess_dirs(tmp_path):
    eng = make_engine_dir(tmp_path)
    save_png(eng / "templates" / "a.png", noisy_png(1))
    save_png(eng / "recordings" / "session_20261222" / "templates" / "b.png", noisy_png(2))
    save_png(eng / "recordings" / "sess_20261223" / "templates" / "c.png", noisy_png(3))
    dirs = thc.scan_template_dirs(str(eng), [])
    names = [os.path.basename(d) for d in dirs]
    assert "templates" in names  # 引擎主模板目錄
    joined = "|".join(dirs)
    assert "session_20261222" in joined and "sess_20261223" in joined  # HR-7：改名繞道也掃


def test_07_reverse_index_and_missing_refs(tmp_path):
    eng = make_engine_dir(tmp_path)
    save_png(eng / "templates" / "real.png", noisy_png(4))
    workflow引用(eng, "WF_A", "real.png")       # 正常引用
    workflow引用(eng, "WF_B", "ghost.png")      # 斷鏈（檔案不存在）
    index, missing = thc.build_reverse_index(str(eng))
    assert "real.png" in index and any("WF_A" in x for x in index["real.png"])
    assert any(m["template"] == "ghost.png" and m["workflow"] == "WF_B" for m in missing)


def test_08_readonly_guarantee(tmp_path):
    eng = make_engine_dir(tmp_path)
    tpl_path = eng / "templates" / "t1.png"
    save_png(tpl_path, noisy_png(5))
    workflow引用(eng, "WF_A", "t1.png")
    before = (hashlib.sha256(tpl_path.read_bytes()).hexdigest(),
              hashlib.sha256((eng / "saved_workflows" / "WF_A.json").read_bytes()).hexdigest())
    shot = tmp_path / "screen.png"
    save_png(shot, noisy_png(99))
    args = thc.build_parser().parse_args(
        ["--engine-dir", str(eng), "--screenshot", str(shot),
         "--out", str(tmp_path / "report.md")])
    thc.run_report(args)
    after = (hashlib.sha256(tpl_path.read_bytes()).hexdigest(),
             hashlib.sha256((eng / "saved_workflows" / "WF_A.json").read_bytes()).hexdigest())
    assert before == after  # 鐵律：唯讀診斷，絕不改動


def test_09_real_screenshot_marks_white_template(tmp_path):
    """實機樣張：真實截圖＋偏白模板 → 🔴 停用建議。"""
    eng = make_engine_dir(tmp_path)
    save_png(eng / "templates" / "white_btn.png", white_png())   # 模擬 step_021 偏白
    save_png(eng / "templates" / "noisy_btn.png", noisy_png(6))
    real = "/mnt/c/Users/athing/Desktop/0-Tokens-Portable/recordings/last_error.png"
    if not os.path.isfile(real):
        pytest.skip("無實機截圖")
    args = thc.build_parser().parse_args(
        ["--engine-dir", str(eng), "--screenshot", real,
         "--out", str(tmp_path / "report.md")])
    code, result = thc.run_report(args)
    statuses = {r["template"]: r["status"] for r in result["rows"]}
    assert statuses.get("white_btn.png") == "DISABLE_RECOMMENDED"  # 偏白必中
