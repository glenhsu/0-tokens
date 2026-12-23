#!/usr/bin/env python3
"""0-tokens M1' 層 A：ai_handoff 救援監看器（給外部 Agent 掛 cron，零引擎改動）。

職責範圍（嚴格唯讀原工作流 JSON，不做任何自動覆寫或熱更新）：
  1. 輪詢 0-tokens 引擎 REST `GET /api/replay/status`
  2. 偵測「剛結束（running=false）且 last_error 非空」之新失敗事件
  3. 呼叫 `handoff_bundle.py` 組裝 PII 保護救護包（target_crop.png + bundle.json + expected_template.png）
  4. 產出供人工審核之診斷報告 `report.md`：
     - 模板健康度檢查（< 0.70 警示）
     - 失敗模式分類（模板低分 / 視窗失焦 / 頁面未載完 / 使用者中止 / 未知）
     - 歸一化座標建議（x_norm / y_norm，0-1 相對 last_error.png 全圖）與 coord_profile 落地換算
     - risk_level 閘門：destructive 步驟強制標記「僅人工，禁 AI 代行」
  5. 以 append-only 模式追加寫入 `telemetry.jsonl`（永不改寫既有行）

依賴限制：Python 3.10+ 標準函式庫 ＋ requests（唯二依賴）。
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Any

import requests

# 確保可由任意工作目錄 import 同目錄的 coord_convert 與 handoff_bundle
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from coord_convert import (  # noqa: E402
    CoordProfile,
    DEFAULT_PROFILE_PATH,
    ProfileInput,
    get_profile_version,
    load_profile,
    to_physical,
)
from handoff_bundle import (  # noqa: E402
    DEFAULT_BUNDLE_BASE,
    build_handoff_bundle,
    infer_risk_level,
    resolve_last_error_screenshot,
)

# 預設常數
DEFAULT_ENGINE_URL = "http://127.0.0.1:8791"
DEFAULT_TELEMETRY_PATH = Path("telemetry.jsonl")
TELEMETRY_SCHEMA_PATH = _SCRIPTS_DIR / "telemetry_schema.json"
LOW_MATCH_THRESHOLD = 0.70

# 遙測合法枚舉值（與 telemetry_schema.json 對齊，含 W1 擴充之 recovery_* 事件）
VALID_TELEMETRY_EVENTS: frozenset[str] = frozenset(
    {
        "formed",
        "failed",
        "rescue_attempt",
        "rescue_ok",
        "recovery_inspected",
        "recovery_proposed",
        "recovery_approved",
        "recovery_rejected",
    }
)
VALID_RISK_LEVELS: frozenset[str] = frozenset({"read", "write", "destructive"})
REQUIRED_TELEMETRY_KEYS: tuple[str, ...] = (
    "ts",
    "event",
    "workflow",
    "step_idx",
    "match_score",
    "risk_level",
    "handoff_triggered",
    "outcome",
    "notes",
)


# ---------------------------------------------------------------------------
# 座標契約：歸一化座標 (x_norm, y_norm) ↔ logical / physical
# ---------------------------------------------------------------------------


def _resolve_coord_profile(profile: ProfileInput) -> CoordProfile:
    """解析 profile 參數為 CoordProfile 實例。"""
    if isinstance(profile, CoordProfile):
        return profile
    if isinstance(profile, (str, Path)):
        return load_profile(profile)
    if isinstance(profile, Mapping):
        return CoordProfile.from_dict(profile)
    return load_profile(DEFAULT_PROFILE_PATH)


def pixel_to_norm(x: float, y: float, img_w: int, img_h: int) -> tuple[float, float]:
    """將截圖像素座標 (x, y) 歸一化為相對全圖之 (x_norm, y_norm) ∈ [0, 1]。"""
    if img_w <= 0 or img_h <= 0:
        raise ValueError(f"截圖寬高必須為正整數，目前為 ({img_w}, {img_h})")
    xn = max(0.0, min(1.0, float(x) / float(img_w)))
    yn = max(0.0, min(1.0, float(y) / float(img_h)))
    return round(xn, 6), round(yn, 6)


def norm_to_logical(
    x_norm: float,
    y_norm: float,
    profile: ProfileInput = None,
    *,
    apply_origin_correction: bool = False,
) -> tuple[int, int]:
    """歸一化座標 (x_norm, y_norm) → 工作流邏輯座標 (lx, ly)。

    公式：logical = norm × coord_profile.logical.{w,h}。
    實體點擊落地時由 coord_convert.to_physical 自動套用 origin_correction；
    若呼叫端需於邏輯層直接預覽 origin_correction 位移，可設 apply_origin_correction=True。
    """
    prof = _resolve_coord_profile(profile)
    lx_f = float(x_norm) * prof.logical_w
    ly_f = float(y_norm) * prof.logical_h
    if apply_origin_correction:
        lx_f += prof.origin_dx / prof.dpi_scale
        ly_f += prof.origin_dy / prof.dpi_scale
    return int(round(lx_f)), int(round(ly_f))


def norm_to_physical(
    x_norm: float,
    y_norm: float,
    profile: ProfileInput = None,
) -> tuple[int, int]:
    """歸一化座標 → logical → 透過 coord_convert.to_physical 套用 left/top、dpi_scale 與 origin_correction。"""
    prof = _resolve_coord_profile(profile)
    lx, ly = norm_to_logical(x_norm, y_norm, profile=prof, apply_origin_correction=False)
    return to_physical(lx, ly, profile=prof, apply_correction=True)


# ---------------------------------------------------------------------------
# Telemetry（append-only JSONL，永不改寫既有行）
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    """回傳目前 UTC ISO-8601 時間字串。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_telemetry_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """以純 stdlib 驗證遙測紀錄符合 scripts/telemetry_schema.json 契約。"""
    missing = [k for k in REQUIRED_TELEMETRY_KEYS if k not in record]
    if missing:
        raise ValueError(f"telemetry 紀錄缺少必填欄位：{missing}")
    extra = [k for k in record.keys() if k not in REQUIRED_TELEMETRY_KEYS]
    if extra:
        raise ValueError(f"telemetry 紀錄包含未定義欄位：{extra}")

    if not isinstance(record["ts"], str) or not record["ts"].strip():
        raise ValueError("telemetry.ts 必須為非空 ISO 時間字串")
    if record["event"] not in VALID_TELEMETRY_EVENTS:
        raise ValueError(f"telemetry.event 不合法：{record['event']!r}")
    if not isinstance(record["workflow"], str) or not record["workflow"].strip():
        raise ValueError("telemetry.workflow 必須為非空字串")
    step_idx = record["step_idx"]
    if step_idx is not None and (isinstance(step_idx, bool) or not isinstance(step_idx, int) or step_idx < 0):
        raise ValueError(f"telemetry.step_idx 必須為非負整數或 null：{step_idx!r}")
    score = record["match_score"]
    if score is not None and (
        isinstance(score, bool) or not isinstance(score, (int, float)) or not (0.0 <= float(score) <= 1.0)
    ):
        raise ValueError(f"telemetry.match_score 必須介於 0.0–1.0 或為 null：{score!r}")
    if record["risk_level"] not in VALID_RISK_LEVELS:
        raise ValueError(f"telemetry.risk_level 不合法：{record['risk_level']!r}")
    if not isinstance(record["handoff_triggered"], bool):
        raise ValueError("telemetry.handoff_triggered 必須為布林值")
    if not isinstance(record["outcome"], str) or not record["outcome"].strip():
        raise ValueError("telemetry.outcome 必須為非空字串")
    if not isinstance(record["notes"], str):
        raise ValueError("telemetry.notes 必須為字串")

    return {k: record[k] for k in REQUIRED_TELEMETRY_KEYS}


def append_telemetry(
    telemetry_path: str | Path,
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """以 append-only 模式將單筆 JSON 紀錄追加至 telemetry.jsonl，永不覆寫既有行。"""
    clean = validate_telemetry_record(record)
    target = Path(telemetry_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(clean, ensure_ascii=False, separators=(",", ":")) + "\n"
    with target.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)
        fh.flush()
    return clean


# ---------------------------------------------------------------------------
# 引擎狀態解析與失敗模式分類
# ---------------------------------------------------------------------------


def parse_engine_status_context(status: Mapping[str, Any]) -> dict[str, Any]:
    """從 /api/replay/status 的 logs 與 last_error 擷取 workflow 名稱、失敗 step_idx 與 match_score。"""
    logs = [str(x) for x in (status.get("logs") or [])]
    last_error = str(status.get("last_error") or "")
    combined_tail = "\n".join(logs[-30:] + [last_error])

    # 1. 解析工作流名稱
    workflow = str(status.get("workflow") or "").strip()
    if not workflow:
        for line in logs:
            m = re.search(r"準備重播\s+(.+?\.json)", line)
            if m:
                workflow = Path(m.group(1).strip()).stem.replace("_", " ")
                break
            m2 = re.search(r"workflow[=:\s]+([^\s,\]]+)", line, re.IGNORECASE)
            if m2:
                workflow = m2.group(1).strip().strip("\"'")
                break
    if not workflow:
        workflow = "unknown_workflow"

    # 2. 解析失敗步驟索引（優先吃 status.step_idx，否則從日誌／錯誤訊息推斷）
    step_idx: int | None = None
    if isinstance(status.get("step_idx"), int) and not isinstance(status.get("step_idx"), bool):
        step_idx = status["step_idx"]
    else:
        # 支援格式：step_idx=3 / step #3 / 步驟 4 / [4/10]（1-based 標記自動轉 0-based）
        for pattern, one_based in (
            (r"step_idx\s*[=:]\s*(\d+)", False),
            (r"step\s*#?(\d+)", True),
            (r"步驟\s*#?(\d+)", True),
            (r"\[(\d+)\s*/\s*\d+\]", True),
        ):
            matches = list(re.finditer(pattern, combined_tail, re.IGNORECASE))
            if matches:
                val = int(matches[-1].group(1))
                step_idx = max(0, val - 1) if one_based else val
                break

    # 3. 解析模板匹配分數（0.0–1.0）
    match_score: float | None = None
    raw_score = status.get("match_score")
    if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
        if 0.0 <= float(raw_score) <= 1.0:
            match_score = round(float(raw_score), 4)
    else:
        for pattern in (
            r"(?:match_score|score|similarity|max|相似度)\s*[=:\s]\s*(0?\.\d+|1\.0+)",
            r"最高分\s*[=:\s]?\s*(0?\.\d+|1\.0+)",
        ):
            matches = list(re.finditer(pattern, combined_tail, re.IGNORECASE))
            if matches:
                val = float(matches[-1].group(1))
                if 0.0 <= val <= 1.0:
                    match_score = round(val, 4)
                    break

    return {
        "workflow": workflow,
        "step_idx": step_idx,
        "match_score": match_score,
        "last_error": last_error,
        "logs": logs,
    }


def classify_failure_mode(bundle: Mapping[str, Any]) -> tuple[str, str, list[str]]:
    """依據 bundle.json 判斷失敗模式、中文摘要與建議人工檢查項目。"""
    score = bundle.get("match_score")
    err_text = str(bundle.get("last_error") or "")
    logs_text = "\n".join(str(x) for x in (bundle.get("logs_tail") or []))
    text_all = f"{err_text}\n{logs_text}".lower()
    action = bundle.get("action") if isinstance(bundle.get("action"), Mapping) else {}
    act_type = str(action.get("type") or "").lower()

    if any(k in text_all for k in ("取消", "abort", "f10")):
        return (
            "user_aborted",
            "使用者手動中止重播",
            ["確認是否為人工緊急中斷（F10），無須修改工作流。"],
        )

    if any(k in text_all for k in ("focus", "失焦", "找不到視窗", "window not found", "未聚焦", "視窗")):
        return (
            "window_unfocused",
            "目標視窗失焦或未出現在前景",
            [
                "檢查前置 `window_action (mode=focus)` 的 `title_contains` 是否仍符合視窗標題。",
                "確認目標應用程式是否被系統彈窗、通知或螢幕鎖定遮擋。",
            ],
        )

    if any(k in text_all for k in ("timeout", "逾時", "wait_stable", "未載完", "載入", "loading", "未穩定")):
        return (
            "page_not_loaded",
            "頁面尚未載入完成或畫面尚未穩定即逾時",
            [
                "核對 `target_crop.png` 是否仍處於骨架屏／轉圈狀態。",
                "評估於 Studio UI 適度延長 `wait` / `timeout_sec` / `settle_window_ms`。",
            ],
        )

    if (
        (isinstance(score, (int, float)) and float(score) < LOW_MATCH_THRESHOLD)
        or any(k in text_all for k in ("相似度", "similarity", "not found", "找不到", "模板", "template"))
        or act_type in ("click", "smart_find_click", "if_image")
    ):
        score_hint = f"（match_score={score:.3f} < {LOW_MATCH_THRESHOLD:.2f}）" if isinstance(score, (int, float)) else ""
        return (
            "low_match_score",
            f"模板匹配低分或目標元素未出現{score_hint}",
            [
                "比對 `target_crop.png` 與 `expected_template.png`，確認 UI 圖示、字型或深淺色主題是否變動。",
                "若元素已位移或改版，請於 Studio UI 以 F8 重新框選模板或透過 `add_alt_template` 補充備援模板。",
                "執行 `python scripts/check_templates.py recordings/last_error.png` 檢查全體模板鑑別度。",
            ],
        )

    return (
        "unknown",
        "未能歸類的失敗事件，請依日誌尾段與裁切圖人工判讀",
        [
            "檢視 `bundle.json` 的 `logs_tail` 與 `target_crop.png` 確認現場狀態。",
            "確認螢幕設定是否與 `scripts/coord_profile.json` 一致（執行 `coord_convert.py --check-workflow`）。",
        ],
    )


# ---------------------------------------------------------------------------
# 診斷報告產生器（report.md）
# ---------------------------------------------------------------------------


def generate_report_md(
    bundle_dir: str | Path,
    *,
    profile: ProfileInput = None,
) -> tuple[Path, dict[str, Any]]:
    """讀取 `<bundle_dir>/bundle.json` 並產生人工審核用診斷報告 `report.md`。"""
    bdir = Path(bundle_dir)
    bundle_json_path = bdir / "bundle.json"
    bundle = json.loads(bundle_json_path.read_text(encoding="utf-8"))

    prof = _resolve_coord_profile(profile)
    prof_ver = get_profile_version(
        profile if isinstance(profile, (str, Path)) else DEFAULT_PROFILE_PATH,
        prof,
    )

    risk_level = str(bundle.get("risk_level") or infer_risk_level(bundle.get("action")))
    mode_code, mode_desc, advice_items = classify_failure_mode(bundle)

    # 計算歸一化建議座標（x_norm / y_norm 相對 last_error.png 全圖）
    crop_box = bundle.get("crop_box")
    src_size = bundle.get("source_image_size")
    action = bundle.get("action") if isinstance(bundle.get("action"), Mapping) else {}

    x_norm: float | None = None
    y_norm: float | None = None
    if isinstance(crop_box, Mapping) and isinstance(src_size, Mapping):
        cx = (crop_box["x0"] + crop_box["x1"]) / 2.0
        cy = (crop_box["y0"] + crop_box["y1"]) / 2.0
        x_norm, y_norm = pixel_to_norm(cx, cy, int(src_size["w"]), int(src_size["h"]))
    elif isinstance(action.get("x"), (int, float)) and isinstance(action.get("y"), (int, float)):
        x_norm, y_norm = pixel_to_norm(
            float(action["x"]), float(action["y"]), prof.logical_w, prof.logical_h
        )

    landed_logical: tuple[int, int] | None = None
    landed_physical: tuple[int, int] | None = None
    if x_norm is not None and y_norm is not None:
        landed_logical = norm_to_logical(x_norm, y_norm, profile=prof)
        landed_physical = norm_to_physical(x_norm, y_norm, profile=prof)

    # 模板健康狀態摘要
    score = bundle.get("match_score")
    artifacts = bundle.get("artifacts") if isinstance(bundle.get("artifacts"), Mapping) else {}
    if score is None:
        tpl_health = "無匹配分數紀錄（非視覺步驟或日誌未回報）"
    elif float(score) < LOW_MATCH_THRESHOLD:
        tpl_health = f"⚠️ 偏低（`{float(score):.3f}` < `{LOW_MATCH_THRESHOLD:.2f}`），建議體檢或重剪模板"
    else:
        tpl_health = f"正常範圍（`{float(score):.3f}` >= `{LOW_MATCH_THRESHOLD:.2f}`）"

    lines: list[str] = [
        f"# ai_handoff 失敗診斷報告 — {bundle.get('workflow', 'unknown')}",
        "",
        "> **層 A 唯讀診斷模式**：本報告僅供人工審核，**原工作流 JSON 零改動、零自動覆寫**。",
        "",
    ]

    if risk_level == "destructive":
        lines.extend(
            [
                "> ⚠️ **風險閘門（`destructive`）：僅人工，禁 AI 代行**",
                "> 此步驟帶有刪除／送出／不可逆操作語意，嚴禁外部 Agent 自動代為重試或修改。",
                "",
            ]
        )

    if bundle.get("staleness_warning"):
        lines.extend(
            [
                f"> ⏱️ **截圖時效警示（`staleness_warning: true`）**：`last_error.png` 距今約 `{bundle.get('screenshot_age_sec')}s`（超過 120 秒），現場畫面可能已過期，請先確認實機狀態。",
                "",
            ]
        )

    lines.extend(
        [
            "## 1. 事件摘要與時效性",
            f"- **Bundle ID**：`{bundle.get('bundle_id')}`",
            f"- **工作流**：`{bundle.get('workflow')}`（來源：`{bundle.get('workflow_path')}`）",
            f"- **失敗步驟索引 (`step_idx`)**：`{bundle.get('step_idx')}`",
            f"- **失敗動作類型**：`{action.get('type', 'unknown')}`（標籤：`{action.get('label', '-')}`）",
            f"- **風險等級 (`risk_level`)**：`{risk_level}`"
            + (" — **僅人工，禁 AI 代行**" if risk_level == "destructive" else ""),
            f"- **失敗時間 (`failure_time`)**：`{bundle.get('failure_time')}`",
            f"- **截圖時間 (`screenshot_time`)**：`{bundle.get('screenshot_time')}`（年齡：`{bundle.get('screenshot_age_sec')}s`，過期警示：`{bundle.get('staleness_warning')}`）",
            f"- **錯誤訊息**：`{bundle.get('last_error')}`",
            "",
            "## 2. 模板健康度與 PII 保護裁切",
            f"- **預期模板**：`{artifacts.get('expected_template') or '無'}`（原檔名：`{artifacts.get('expected_template_name') or '無'}`）",
            f"- **匹配分數 (`match_score`)**：`{score}` → {tpl_health}",
            f"- **目標裁切圖 (`target_crop.png`)**：`{artifacts.get('target_crop') or '無'}`（裁剪框：`{crop_box}`；**全螢幕圖已排除：`full_screen_embedded=false`**）",
            "",
            "## 3. 失敗模式分類",
            f"- **分類代碼**：`{mode_code}`",
            f"- **判讀說明**：{mode_desc}",
            "",
            "## 4. 歸一化座標建議（座標契約）",
            f"- **Profile 版次**：`{prof_ver}`（logical `{prof.logical_w}x{prof.logical_h}`、dpi_scale `{prof.dpi_scale}`、origin_correction `({prof.origin_dx}, {prof.origin_dy})`）",
        ]
    )

    if x_norm is not None and y_norm is not None and landed_logical is not None and landed_physical is not None:
        lines.extend(
            [
                f"- **建議目標中心（歸一化，相對 `last_error.png` 全圖 0–1）**：`x_norm={x_norm:.6f}`, `y_norm={y_norm:.6f}`",
                "- **落地換算公式**：`logical = norm × coord_profile.logical.{w,h}`（實體點擊再由 `coord_convert.to_physical` 套用 `origin_correction`）",
                f"- **對應邏輯座標預覽**：`{landed_logical}`",
                f"- **對應實體桌面座標預覽**：`{landed_physical}`",
            ]
        )
    else:
        lines.append("- 無可用截圖或步驟座標，略過歸一化座標預覽。")

    lines.extend(["", "## 5. 建議人工檢查與調整欄位"])
    for item in advice_items:
        lines.append(f"- {item}")

    logs_tail = bundle.get("logs_tail") or []
    lines.extend(["", "## 6. 引擎日誌尾段（最多 20 行）", "```text"])
    lines.extend([str(line) for line in logs_tail] if logs_tail else ["(無日誌)"])
    lines.append("```")
    lines.append("")

    report_path = bdir / "report.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")

    summary = {
        "report_path": str(report_path.resolve()),
        "failure_mode": mode_code,
        "risk_level": risk_level,
        "x_norm": x_norm,
        "y_norm": y_norm,
        "landed_logical": list(landed_logical) if landed_logical else None,
        "landed_physical": list(landed_physical) if landed_physical else None,
        "staleness_warning": bool(bundle.get("staleness_warning")),
    }
    return report_path, summary


# ---------------------------------------------------------------------------
# 引擎輪詢與單次監看週期（--poll-once）
# ---------------------------------------------------------------------------


def fetch_engine_status(engine_url: str, *, timeout: float = 5.0) -> dict[str, Any]:
    """呼叫引擎 `GET /api/replay/status` 並回傳 JSON 物件。"""
    url = f"{engine_url.rstrip('/')}/api/replay/status"
    resp = requests.get(url, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        raise ValueError(f"/api/replay/status 回傳格式非 JSON 物件：{type(data).__name__}")
    return data


def _download_error_screenshot_to(
    engine_url: str,
    dst_path: Path,
    *,
    timeout: float = 5.0,
) -> Path | None:
    """從引擎 `/api/replay/last-error-image` 暫存擷取截圖供裁剪（僅寫入暫存檔，用後即刪）。"""
    url = f"{engine_url.rstrip('/')}/api/replay/last-error-image"
    try:
        resp = requests.get(url, timeout=timeout)
        if resp.status_code == 200 and resp.content:
            dst_path.write_bytes(resp.content)
            return dst_path
    except Exception:
        return None
    return None


def _load_state(state_path: Path) -> dict[str, Any]:
    """讀取去重狀態檔（記錄上次已處理的 finished_at 與 last_error）。"""
    if state_path.is_file():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_state(state_path: Path, state: Mapping[str, Any]) -> None:
    """更新去重狀態檔。"""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(dict(state), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def poll_once(
    *,
    engine_url: str = DEFAULT_ENGINE_URL,
    out_base_dir: str | Path = DEFAULT_BUNDLE_BASE,
    telemetry_path: str | Path = DEFAULT_TELEMETRY_PATH,
    profile: ProfileInput = None,
    last_error_png: str | Path | None = None,
    workflow_dirs: Sequence[str | Path] = (),
    templates_dirs: Sequence[str | Path] = (),
    state_path: str | Path | None = None,
    force: bool = False,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """執行一次引擎狀態輪詢；若偵測到剛結束且 last_error 非空，組救護包、寫報告並追加 telemetry。"""
    status = fetch_engine_status(engine_url, timeout=timeout)
    running = bool(status.get("running", False))
    last_error = status.get("last_error")
    finished_at = status.get("finished_at")

    st_file = Path(state_path) if state_path is not None else (Path(out_base_dir) / ".ai_handoff_state.json")
    prev_state = _load_state(st_file)

    # 引擎執行中或無錯誤時不觸發救護包
    if running or not last_error:
        _save_state(
            st_file,
            {
                "last_seen_running": running,
                "last_handled_finished_at": prev_state.get("last_handled_finished_at"),
                "last_handled_error": prev_state.get("last_handled_error"),
            },
        )
        return {
            "ok": True,
            "triggered": False,
            "reason": "running" if running else "no_error",
            "running": running,
            "last_error": last_error,
        }

    # 去重：避免 cron 重複對同一筆已處理失敗建立重複救護包
    if (
        not force
        and prev_state.get("last_handled_error") == last_error
        and prev_state.get("last_handled_finished_at") == finished_at
        and not prev_state.get("last_seen_running", False)
    ):
        return {
            "ok": True,
            "triggered": False,
            "reason": "already_handled",
            "last_error": last_error,
            "finished_at": finished_at,
        }

    ctx = parse_engine_status_context(status)
    failure_dt = (
        datetime.fromtimestamp(float(finished_at), tz=timezone.utc)
        if isinstance(finished_at, (int, float))
        else datetime.now(timezone.utc)
    )

    # 優先使用指定／本機 last_error.png；否則於暫存目錄透過 REST 抓取後裁剪並自動清除暫存全圖
    local_shot = resolve_last_error_screenshot(last_error_png)
    with tempfile.TemporaryDirectory(prefix="ai_handoff_shot_") as tmp_dir:
        shot_to_use = local_shot
        if shot_to_use is None and status.get("has_error_screenshot"):
            shot_to_use = _download_error_screenshot_to(
                engine_url, Path(tmp_dir) / "last_error.png", timeout=timeout
            )

        bundle_dir, bundle = build_handoff_bundle(
            workflow=ctx["workflow"],
            last_error_png=shot_to_use,
            out_base_dir=out_base_dir,
            workflow_dirs=workflow_dirs,
            templates_dirs=templates_dirs,
            step_idx=ctx["step_idx"],
            match_score=ctx["match_score"],
            last_error_msg=ctx["last_error"],
            logs=ctx["logs"],
            failure_time=failure_dt,
            profile=profile,
        )

    report_path, report_summary = generate_report_md(bundle_dir, profile=profile)

    # 依序追加 telemetry.jsonl（append-only：先記 formed，再記 rescue_attempt）
    ts_now = _utc_now_iso()
    risk_level = bundle["risk_level"]
    outcome = (
        "manual_only_destructive"
        if risk_level == "destructive"
        else ("stale_screenshot" if bundle["staleness_warning"] else "report_ready")
    )
    append_telemetry(
        telemetry_path,
        {
            "ts": ts_now,
            "event": "formed",
            "workflow": bundle["workflow"],
            "step_idx": bundle["step_idx"],
            "match_score": bundle["match_score"],
            "risk_level": risk_level,
            "handoff_triggered": True,
            "outcome": "bundle_formed",
            "notes": f"bundle={bundle_dir.name}",
        },
    )
    rescue_rec = append_telemetry(
        telemetry_path,
        {
            "ts": ts_now,
            "event": "rescue_attempt",
            "workflow": bundle["workflow"],
            "step_idx": bundle["step_idx"],
            "match_score": bundle["match_score"],
            "risk_level": risk_level,
            "handoff_triggered": True,
            "outcome": outcome,
            "notes": f"mode={report_summary['failure_mode']}; report={report_path.name}",
        },
    )

    _save_state(
        st_file,
        {
            "last_seen_running": False,
            "last_handled_finished_at": finished_at,
            "last_handled_error": last_error,
            "last_bundle_dir": str(bundle_dir.resolve()),
        },
    )

    return {
        "ok": True,
        "triggered": True,
        "bundle_dir": str(bundle_dir.resolve()),
        "report_path": str(report_path.resolve()),
        "risk_level": risk_level,
        "failure_mode": report_summary["failure_mode"],
        "staleness_warning": bundle["staleness_warning"],
        "telemetry": rescue_rec,
    }


def _build_parser() -> argparse.ArgumentParser:
    """建立 ai_handoff_rescue.py CLI 解析器。"""
    ap = argparse.ArgumentParser(
        prog="ai_handoff_rescue.py",
        description="0-tokens M1' 層 A 救援監看器（唯讀診斷報告 + append-only telemetry.jsonl）",
    )
    ap.add_argument(
        "--poll-once",
        action="store_true",
        help="輪詢一次引擎 /api/replay/status；偵測失敗時組救護包、寫 report.md 並追加 telemetry.jsonl",
    )
    ap.add_argument(
        "--from-bundle",
        default=None,
        help="離線模式：直接讀取既有救護包目錄並重新產生 report.md",
    )
    ap.add_argument(
        "--engine",
        default=DEFAULT_ENGINE_URL,
        help=f"0-tokens 引擎 REST 網址（預設 {DEFAULT_ENGINE_URL}）",
    )
    ap.add_argument(
        "--out",
        default=str(DEFAULT_BUNDLE_BASE),
        help="救護包輸出根目錄（預設 handoff_bundle）",
    )
    ap.add_argument(
        "--telemetry",
        default=str(DEFAULT_TELEMETRY_PATH),
        help="telemetry.jsonl 路徑（append-only，預設 telemetry.jsonl）",
    )
    ap.add_argument("--profile", default=None, help="coord_profile.json 路徑（預設 scripts/coord_profile.json）")
    ap.add_argument("--last-error", default=None, help="選填：指定本機 last_error.png 路徑")
    ap.add_argument("--workflow-dir", action="append", default=[], help="選填：額外工作流 JSON 搜尋目錄")
    ap.add_argument("--templates-dir", action="append", default=[], help="選填：額外模板 PNG 搜尋目錄")
    ap.add_argument("--force", action="store_true", help="忽略去重狀態，強制對當前失敗事件重新組包")
    ap.add_argument("--timeout", type=float, default=5.0, help="HTTP 輪詢逾時秒數（預設 5.0）")
    ap.add_argument("--json", dest="as_json", action="store_true", help="輸出 JSON 結果")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 主入口。"""
    args = _build_parser().parse_args(argv)
    try:
        if args.from_bundle:
            report_path, summary = generate_report_md(args.from_bundle, profile=args.profile)
            payload = {"ok": True, **summary}
            if args.as_json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"已產生診斷報告：{report_path}")
            return 0

        if args.poll_once:
            res = poll_once(
                engine_url=args.engine,
                out_base_dir=args.out,
                telemetry_path=args.telemetry,
                profile=args.profile,
                last_error_png=args.last_error,
                workflow_dirs=args.workflow_dir,
                templates_dirs=args.templates_dir,
                force=args.force,
                timeout=args.timeout,
            )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            elif res["triggered"]:
                print(
                    f"[ai_handoff] 已組包並產生報告：{res['report_path']} "
                    f"(mode={res['failure_mode']}, risk={res['risk_level']})"
                )
            else:
                print(f"[ai_handoff] 無新失敗事件（reason={res['reason']}）")
            return 0

        _build_parser().print_help()
        return 2
    except Exception as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"錯誤：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
