#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""template_health_cron.py — 0-tokens 模板健康日報（spec v1.0 T3）

唯讀診斷：不刪、不移動、不改寫任何模板 PNG 或工作流 JSON。
以 importlib 精準載入 scripts/check_templates.py（絕不誤載根目錄同名座標檢查器）。
鎖屏/黑屏熔斷：screen_stddev < 5.0 → ABORTED_INVALID_SCREEN（清空建議，exit 4）。
依賴：stdlib；影像計算委派 check_templates（cv2+numpy）；截圖可選 mss。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from typing import Any
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# 常數
# ---------------------------------------------------------------------------
SCREEN_STDDEV_MIN = 5.0        # 鎖屏/黑屏熔斷門檻
TPL_STDDEV_DISABLE = 2.0       # 偏白/低鑑別度停用門檻
WHITE_RATIO_DISABLE = 0.90     # 高白像素比停用門檻
MAX_SCORE_RESNIP = 0.75        # 重剪建議門檻
MARGIN_DISABLE = 0.05          # 鑑別度不足門檻
STALE_SCREEN_SEC = 24 * 3600   # 截圖過期警示

EXIT_OK = 0
EXIT_ABNORMAL = 1
EXIT_INPUT = 2
EXIT_ABORTED_SCREEN = 4

ST_EXIT = "ABORTED_INVALID_SCREEN"


# ---------------------------------------------------------------------------
# 精準載入 scripts/check_templates.py（HR-1 核銷：禁止裸 import）
# ---------------------------------------------------------------------------
def load_check_templates(repo_root: str):
    """以檔案路徑載入 scripts/check_templates.py 模組。"""
    path = os.path.join(repo_root, "scripts", "check_templates.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("check_templates_scripts", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["check_templates_scripts"] = mod
    spec.loader.exec_module(mod)
    return mod


def repo_root_from_engine_dir(engine_dir: str) -> str:
    """定位 repo 根：優先本檔案所在 repo（P0-3.3：cron 從任意目錄呼叫皆可），次由引擎目錄反推。"""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isfile(os.path.join(here, "scripts", "check_templates.py")):
        return here
    cand = os.path.dirname(os.path.abspath(engine_dir))
    if os.path.isfile(os.path.join(cand, "scripts", "check_templates.py")):
        return cand
    return os.path.abspath(os.getcwd())


# ---------------------------------------------------------------------------
# 截圖取得（記憶體優先，零暫存檔）
# ---------------------------------------------------------------------------
def capture_screen_numpy() -> tuple[Any | None, str]:
    """mss 擷取主螢幕 → numpy BGR array（零暫存檔）。失敗回 (None, reason)。"""
    try:
        import mss
        import numpy as np
        with mss.mss() as sct:
            shot = sct.grab(sct.monitors[1])
            arr = np.array(shot)          # BGRA
            return arr[:, :, :3].copy(), "mss"
    except ImportError:
        return None, "mss 未安裝"
    except Exception as exc:
        return None, f"mss 擷取失敗：{exc}"


def load_screenshot(args, engine_dir: str) -> tuple[Any | None, str, str]:
    """依優先序取得截圖 numpy 陣列。回 (array, source_desc, stale_note)。"""
    if getattr(args, "screenshot", None):
        import numpy as np
        img = _imread(args.screenshot)
        stale = ""
        mtime = os.path.getmtime(args.screenshot)
        if time.time() - mtime > STALE_SCREEN_SEC:
            stale = "⚠️ STALE_SCREENSHOT（截圖已逾 24h）"
        if img is None:
            return None, f"截圖讀取失敗：{args.screenshot}", stale
        return img, f"檔案 {args.screenshot}", stale
    if getattr(args, "capture", False):
        img, reason = capture_screen_numpy()
        if img is not None:
            return img, "mss 即時擷取", ""
        if getattr(args, "fallback_screenshot", None):
            img2 = _imread(args.fallback_screenshot)
            if img2 is not None:
                return img2, f"回退 {args.fallback_screenshot}（{reason}）", ""
        return None, reason, ""
    if getattr(args, "fallback_screenshot", None):
        img = _imread(args.fallback_screenshot)
        if img is not None:
            return img, f"回退 {args.fallback_screenshot}", ""
    return None, "未指定截圖來源（--screenshot／--capture／--fallback-screenshot）", ""


def _imread(path: str):
    """中文路徑安全讀圖（np.fromfile + imdecode；委派 ct._imread_unicode 若可用）。"""
    try:
        import cv2
        import numpy as np
        data = np.fromfile(path, dtype=np.uint8)  # P0-3.2：Windows 中文路徑 cv2.imread 會回 None
        return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 模板掃描與分級
# ---------------------------------------------------------------------------
def scan_template_dirs(engine_dir: str, extra: list[str]) -> list[str]:
    """掃描目錄（防 /api/sessions 改名漏掃：session_* 與 sess_* 都掃）。"""
    dirs = [os.path.join(engine_dir, "templates"),
            os.path.join(engine_dir, "recordings")]  # recordings 下遞迴 session_*/sess_*/templates
    out: list[str] = []
    for d in list(dirs) + list(extra or []):
        if not os.path.isdir(d):
            continue
        if d.endswith("recordings"):
            for sub in os.listdir(d):
                subp = os.path.join(d, sub)
                tp = os.path.join(subp, "templates")
                if os.path.isdir(tp) and (sub.startswith("session_") or sub.startswith("sess_")):
                    out.append(tp)
        else:
            out.append(d)
    # 去重保序
    seen, uniq = set(), []
    for d in out:
        if d not in seen:
            seen.add(d)
            uniq.append(d)
    return uniq


def grade_template(check_result: dict, tpl_stddev: float, white_ratio: float) -> str:
    """風險分級：🔴 停用 / 🟡 重剪 / 🟢 健康 / ⚪ 略過／🟦 靜態通過（無截圖）。

    P0-3.1：margin/max「缺失」與「實測 0」必須區分——無截圖時僅依靜態自檢，
    絕不把健康模板誤判為 DISABLE（margin 預設 0 的陷阱）。
    """
    if check_result.get("status") == "SKIPPED":
        return "SKIPPED"
    mx = check_result.get("max")
    margin = check_result.get("margin")
    if (tpl_stddev < TPL_STDDEV_DISABLE or white_ratio > WHITE_RATIO_DISABLE):
        return "DISABLE_RECOMMENDED"
    if mx is None or margin is None:
        return "STATIC_OK"  # 無實測分數：靜態自檢通過，不套分數門檻
    if margin < MARGIN_DISABLE:
        return "DISABLE_RECOMMENDED"
    if float(mx) < MAX_SCORE_RESNIP:
        return "RESNIP_RECOMMENDED"
    return "OK"


def build_reverse_index(engine_dir: str) -> tuple[dict, list[dict]]:
    """工作流引用反查：template -> [workflow#step]；並偵測斷鏈。"""
    index: dict[str, list[str]] = {}
    missing: list[dict] = []
    wf_dir = os.path.join(engine_dir, "saved_workflows")
    if not os.path.isdir(wf_dir):
        return index, missing
    known_files: set[str] = set()
    for d in scan_template_dirs(engine_dir, []):
        for f in os.listdir(d):
            known_files.add(f)
    for name in sorted(os.listdir(wf_dir)):
        if not name.endswith(".json") or name.endswith(".opt.json") or name == "latest.json":
            continue
        path = os.path.join(wf_dir, name)
        try:
            wf = json.load(open(path, encoding="utf-8"))
        except Exception:
            continue
        wf_name = wf.get("name") or os.path.splitext(name)[0]
        source_session = wf.get("source_session") or ""
        for i, a in enumerate(wf.get("actions", [])):
            for key in ("thumb", "template_path"):
                t = a.get(key)
                if not t:
                    continue
                base = os.path.basename(str(t))
                index.setdefault(base, []).append(f"{wf_name}#step{i}")
                m = _check_ref(str(t), engine_dir, known_files, source_session)
                if m:
                    m.update({"template": base, "workflow": wf_name, "step_idx": i,
                              "field": key, "alt_index": None,
                              "workflow_file": name, "raw_ref": str(t)})
                    missing.append(m)
            for j, alt in enumerate(a.get("alt_templates", []) or []):
                base = os.path.basename(str(alt))
                index.setdefault(base, []).append(f"{wf_name}#step{i}(alt)")
                m = _check_ref(str(alt), engine_dir, known_files, source_session)
                if m:
                    m.update({"template": base, "workflow": wf_name, "step_idx": i,
                              "field": "alt_templates", "alt_index": j,
                              "workflow_file": name, "raw_ref": str(alt)})
                    missing.append(m)
    return index, missing


def _check_ref(ref: str, engine_dir: str, known_files: set[str],
               source_session: str) -> dict | None:
    """斷鏈判定（對齊 engine/replay_actions.py resolve_single_template，P2-HR-2）。

    顯式路徑（含分隔符）→ 驗實體存在，not isfile 即斷鏈（即使他目錄有同名——防 shadowing）；
    裸檔名 → templates/ 或 recordings/<source_session>/templates/ 或 session_*/sess_*/templates/ 可解析者 OK。
    """
    s = ref  # 保留原字串（POSIX 測試環境下 replace 反斜線會毀掉合法路徑）
    if "/" in s or "\\" in s:
        resolved = s if os.path.isabs(s) or (len(s) > 1 and s[1] == ":") else os.path.join(engine_dir, s)
        if len(s) > 1 and s[1] == ":" and not os.path.isabs(resolved):
            resolved = s  # Windows 風格絕對路徑在 POSIX 測試環境無法驗實體 → 走原字串
        if os.path.isfile(resolved) and os.path.getsize(resolved) > 0:
            return None
        return {"reason": "explicit_path_not_found"}
        if os.path.isfile(resolved) and os.path.getsize(resolved) > 0:
            return None
        return {"reason": "explicit_path_not_found"}
    # 裸檔名
    cand = [os.path.join(engine_dir, "templates", s)]
    if source_session:
        cand.append(os.path.join(engine_dir, "recordings", source_session, "templates", s))
    for d in scan_template_dirs(engine_dir, []):
        cand.append(os.path.join(d, s))
    for c in cand:
        if os.path.isfile(c) and os.path.getsize(c) > 0:
            return None
    if base_ok := (s in known_files):
        # 同名檔存在但裸檔名無法被引擎自動解析路徑（僅 sess_* 目錄）→ 標記
        return {"reason": "unresolved_basename"}
    return {"reason": "explicit_path_not_found"}


def engine_death_summary(telemetry_path: str) -> str | None:
    """唯讀統計過去 24h 引擎死亡/復活次數（檔案不存在則優雅略過）。"""
    if not os.path.isfile(telemetry_path):
        return None
    cutoff = time.time() - 24 * 3600
    deaths = revives = 0
    try:
        with open(telemetry_path, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                ts = e.get("ts", "")
                try:
                    t = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
                except Exception:
                    continue
                if t < cutoff:
                    continue
                if e.get("event") == "engine_death":
                    deaths += 1
                elif e.get("event") == "engine_revived":
                    revives += 1
    except OSError:
        return None
    return f"過去 24h：引擎死亡 {deaths} 次／復活 {revives} 次"


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def run_report(args) -> tuple[int, dict]:
    engine_dir = os.path.abspath(args.engine_dir)
    if not os.path.isdir(engine_dir):
        return EXIT_INPUT, {"error": f"引擎目錄不存在：{engine_dir}"}

    ct = load_check_templates(repo_root_from_engine_dir(engine_dir))
    if ct is None:
        return EXIT_INPUT, {"error": "無法載入 scripts/check_templates.py（HR-1：禁止誤載根目錄同名檔）"}

    # 截圖
    img, source_desc, stale_note = load_screenshot(args, engine_dir)
    screen_stddev = None
    if img is not None:
        import numpy as np
        gray = img if img.ndim == 2 else img.mean(axis=2)
        screen_stddev = float(gray.std())

    # 鎖屏/黑屏熔斷（防全軍覆沒誤判）
    if screen_stddev is not None and screen_stddev < SCREEN_STDDEV_MIN:
        return EXIT_ABORTED_SCREEN, {
            "status": ST_EXIT,
            "screen_stddev": round(screen_stddev, 2),
            "note": "疑似鎖屏/黑屏，已清空所有停用建議（防假陽性）",
            "recommendations": []}

    # 模板掃描
    tpl_dirs = scan_template_dirs(engine_dir, args.templates_dir or [])
    all_templates: list[tuple[str, str]] = []
    for d in tpl_dirs:
        for f in sorted(os.listdir(d)):
            if f.lower().endswith(".png"):
                all_templates.append((f, d))

    # 截圖不足（無法做匹配分數）→ 只做靜態自檢
    rows: list[dict] = []
    recommendations: list[dict] = []
    for fname, tdir in all_templates:
        tpath = os.path.join(tdir, fname)
        static = ct.static_template_check(tpath) if hasattr(ct, "static_template_check") else None
        if static is None:
            # 退路：自行以 cv2 計算 stddev 與 white_ratio（F-1：中文路徑安全讀圖）
            import numpy as np
            m = _imread(tpath)
            if m is None:
                rows.append({"template": fname, "dir": tdir, "status": "SKIPPED"})
                continue
            gray = m.mean(axis=2) if m.ndim == 3 else m
            static = {"stddev": float(gray.std()),
                      "white_ratio": float((gray > 240).mean()),
                      "size": [m.shape[1], m.shape[0]]}
        entry = {"template": fname, "dir": os.path.relpath(tdir, engine_dir),
                 "stddev": round(static.get("stddev", 0), 2),
                 "white%": round(static.get("white_ratio", 0) * 100, 1),
                 "size": static.get("size")}
        # 若有截圖與匹配分數（check_templates.analyze：screen 在前、tpl 在後，回 4-tuple）
        if img is not None and hasattr(ct, "analyze"):
            try:
                tpl_img = _imread(tpath)
                if tpl_img is not None:
                    mx, _center, second, margin = ct.analyze(img, tpl_img)
                    entry.update({"max": round(float(mx), 3),
                                  "2nd": round(float(second), 3),
                                  "margin": round(float(margin), 3)})
            except Exception:
                pass
        score_probe = {"max": entry.get("max"), "margin": entry.get("margin")}
        entry["status"] = grade_template(score_probe, entry["stddev"], entry.get("white%", 0) / 100)
        rows.append(entry)
        if entry["status"] == "DISABLE_RECOMMENDED":
            recommendations.append({"severity": "🔴 停用建議", "template": fname,
                                    "reason": f"stddev={entry['stddev']} / white={entry['white%']}% / margin={entry.get('margin')}",
                                    "affected": build_reverse_index(engine_dir)[0].get(fname, [])})
        elif entry["status"] == "RESNIP_RECOMMENDED":
            recommendations.append({"severity": "🟡 重剪建議", "template": fname,
                                    "reason": f"max={entry.get('max')} < {MAX_SCORE_RESNIP}",
                                    "affected": build_reverse_index(engine_dir)[0].get(fname, [])})

    rev_index, missing = build_reverse_index(engine_dir)
    watchdog_note = engine_death_summary(args.watchdog_telemetry or "") if args.watchdog_telemetry else None

    summary = {"engine_dir": engine_dir,
               "screenshot_source": source_desc,
               "screen_stddev": round(screen_stddev, 2) if screen_stddev is not None else None,
               "coord_profile": "v1（scripts/coord_profile.json）",
               "total": len(rows),
               "disable_recommended": sum(1 for r in rows if r["status"] == "DISABLE_RECOMMENDED"),
               "resnip_recommended": sum(1 for r in rows if r["status"] == "RESNIP_RECOMMENDED"),
               "ok": sum(1 for r in rows if r["status"] == "OK"),
               "missing_refs": len(missing),
               "watchdog_24h": watchdog_note,
               "stale_note": stale_note}
    return (EXIT_OK if summary["disable_recommended"] == 0 and summary["resnip_recommended"] == 0
            else EXIT_ABNORMAL), {"summary": summary, "rows": rows,
                                  "recommendations": recommendations, "missing": missing}


def write_markdown(path: str, result: dict) -> None:
    s = result["summary"]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    L = ["# 模板健康日報", "",
         f"- 執行時間：{time.strftime('%Y-%m-%d %H:%M:%S')}",
         f"- 截圖來源：{s['screenshot_source']}（stddev={s['screen_stddev']}）{s.get('stale_note', '')}",
         f"- 座標 profile：{s['coord_profile']}",
         f"- 模板：總計 {s['total']}｜🔴 停用建議 {s['disable_recommended']}｜"
         f"🟡 重剪 {s['resnip_recommended']}｜🟢 健康 {s['ok']}｜斷鏈 {s['missing_refs']}"]
    if s.get("watchdog_24h"):
        L.append(f"- 引擎健康（T1 接線）：{s['watchdog_24h']}")
    L.append("")
    if result["recommendations"]:
        L.append("## 行動建議")
        for rec in result["recommendations"]:
            L.append(f"- **{rec['severity']}** `{rec['template']}`：{rec['reason']}"
                     f"｜受影響：{', '.join(rec['affected']) or '（無引用）'}")
        L.append("")
    if result["missing"]:
        L.append("## 斷鏈模板（引用存在、檔案遺失）")
        for m in result["missing"]:
            L.append(f"- `{m['template']}` ← {m['workflow']}#step{m['step_idx']}（欄位 {m['field']}）")
        L.append("")
    L.append("## 全量明細")
    L.append("| 模板 | 目錄 | stddev | white% | max | margin | 狀態 |")
    L.append("|---|---|---|---|---|---|---|")
    for r in result["rows"]:
        L.append(f"| {r['template']} | {r['dir']} | {r.get('stddev','-')} | {r.get('white%','-')} |"
                 f" {r.get('max','-')} | {r.get('margin','-')} | {r['status']} |")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="0-tokens 模板健康日報（唯讀診斷，絕不改動模板/工作流）")
    ap.add_argument("--engine-dir", default=os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")),
                                                         "Desktop", "0-Tokens-Portable"))
    ap.add_argument("--screenshot", default=None, help="指定既有截圖（離線/測試模式）")
    ap.add_argument("--capture", action="store_true", help="即時 mss 擷取（記憶體內，零暫存檔）")
    ap.add_argument("--fallback-screenshot", default=None, help="回退截圖（如 recordings/last_error.png）")
    ap.add_argument("--templates-dir", action="append", default=[], help="額外模板目錄（可重複）")
    ap.add_argument("--watchdog-telemetry", default=None, help="T1 遙測檔（可選，日報附掛 24h 統計）")
    ap.add_argument("--out", default=None, help="日報輸出路徑（預設 reports/template_health_<date>.md）")
    ap.add_argument("--json-out", default=None, help="JSON 摘要輸出（可選）")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code, result = run_report(args)
    if code == EXIT_INPUT:
        print(json.dumps(result, ensure_ascii=False))
        return EXIT_INPUT
    date = time.strftime("%Y-%m-%d")
    out_path = args.out or os.path.join(args.engine_dir, "reports", f"template_health_{date}.md")
    if code == EXIT_ABORTED_SCREEN:
        print(json.dumps(result, ensure_ascii=False))
        return EXIT_ABORTED_SCREEN
    write_markdown(out_path, result)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in result.items() if k != "rows"}, f, ensure_ascii=False, indent=1)
    print(json.dumps({"ok": True, "report": out_path, "summary": result["summary"]},
                     ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
