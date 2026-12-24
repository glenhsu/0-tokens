#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ref_fixer.py — 0-tokens 工作流斷鏈修復提案器（spec-phase2 v1.0 T3'）

--dry-run（預設）：全唯讀，產出人審提案 JSON＋Markdown（4 層反碰撞匹配）。
--apply：六道安全契約（策略閘門/TOCTOU 雜湊鎖/路徑邊界/備份先行/原子寫＋回滾/零刪除）。
只改 saved_workflows/*.json 的 thumb/template_path/alt_templates 欄位值；模板 PNG 一律唯讀。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import sys
import time

STEP_PAT = re.compile(r"^step_\d+\.png$", re.IGNORECASE)
RENAME_SEG = re.compile(r"(recordings[\\/])(session|sess)_([0-9_]+)((?:[\\/].*)$)", re.IGNORECASE)
FIELDS = ("thumb", "template_path", "alt_templates")
EXIT_OK, EXIT_ARGS, EXIT_VERIFY = 0, 1, 2


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_stamp() -> str:
    """Windows 安全無冒號時間戳（P2-HR-4）。"""
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def scan_template_dirs(engine_dir: str) -> list[str]:
    dirs = [os.path.join(engine_dir, "templates")]
    rec = os.path.join(engine_dir, "recordings")
    if os.path.isdir(rec):
        for sub in os.listdir(rec):
            tp = os.path.join(rec, sub, "templates")
            if os.path.isdir(tp):
                dirs.append(tp)
    return [d for d in dirs if os.path.isdir(d)]


def _win_basename(path: str) -> str:
    """跨平台 basename（/ 與 \\ 皆視為分隔符）。"""
    return re.split(r"[\\/]", path or "")[-1]


def is_real_file(p: str) -> bool:
    try:
        return os.path.isfile(p) and os.path.getsize(p) > 0
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 斷鏈掃描（與 template_health_cron._check_ref 同規則；支援舊格式日報回查）
# ---------------------------------------------------------------------------
def collect_broken(engine_dir: str, health_json: str | None) -> list[dict]:
    """收集斷鏈清單：優先吃 T3 日報 missing[]；舊格式（缺 raw_ref）回查補全。"""
    if health_json and os.path.isfile(health_json):
        try:
            data = json.load(open(health_json, encoding="utf-8"))
            missing = data.get("missing", [])
        except Exception:
            missing = []
        # 補全舊格式：缺 raw_ref/workflow_file 時從 saved_workflows 回查
        if missing and not all("raw_ref" in m for m in missing):
            missing = _enrich_from_workflows(engine_dir, missing)
        return missing
    _, missing = _self_scan(engine_dir)
    return missing


def _enrich_from_workflows(engine_dir: str, missing: list[dict]) -> list[dict]:
    _, full = _self_scan(engine_dir)
    key = lambda m: (m.get("workflow"), m.get("step_idx"), m.get("field"),
                     m.get("alt_index"))
    lookup = {key(m): m for m in full}
    out = []
    for m in missing:
        hit = lookup.get(key(m))
        out.append(hit or m)
    return out


def _self_scan(engine_dir: str) -> tuple[dict, list[dict]]:
    """自行掃描 saved_workflows 斷鏈（與 T3 補強版同規則）。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import template_health_cron as thc
    return thc.build_reverse_index(engine_dir)


# ---------------------------------------------------------------------------
# 四層候選匹配（P2-HR-1 反轉後優先級）
# ---------------------------------------------------------------------------
def _swap_session_segment(ref: str, engine_dir: str) -> str | None:
    """Tier 1：recordings/session_X↔sess_X 路徑段精準互換。"""
    m = RENAME_SEG.search(ref)
    if not m:
        return None
    swapped = (ref[:m.start(2)] + ("sess" if m.group(2).lower() == "session" else "session")
               + ref[m.start(2) + len(m.group(2)):])
    cand = swapped if os.path.isabs(swapped) else os.path.join(engine_dir, swapped)
    return cand if is_real_file(cand) else None


def _tier2_source_session(wf: dict, basename: str, engine_dir: str) -> str | None:
    """Tier 2：頂層 source_session 改名映射 → 完整實體路徑。"""
    ss = str(wf.get("source_session") or "")
    m = re.match(r"^(session|sess)_([0-9_]+)$", ss, re.IGNORECASE)
    if not m:
        return None
    swapped = ("sess_" if m.group(1).lower() == "session" else "session_") + m.group(2)
    cand = os.path.join(engine_dir, "recordings", swapped, "templates", basename)
    return cand if is_real_file(cand) else None


def match_tier(raw_ref: str, basename: str, wf: dict, engine_dir: str,
               tpl_dirs: list[str]) -> dict:
    """嚴格依序 4 層；回 proposal repair 欄位（不含識別鍵）。"""
    # Tier 1：session/sess 路徑段互換（0.95）
    hit = _swap_session_segment(raw_ref, engine_dir)
    if hit:
        new_val = hit if os.path.isabs(raw_ref) else os.path.relpath(hit, engine_dir)
        return {"tier": "1_session_prefix_rename", "rule": "session_prefix_rename",
                "confidence": 0.95, "approved": True, "proposed_new_value": new_val,
                "candidates": [hit]}
    # Tier 2：source_session 映射（0.85）
    hit = _tier2_source_session(wf, basename, engine_dir)
    if hit:
        return {"tier": "2_source_session_rename", "rule": "source_session_rename",
                "confidence": 0.85, "approved": True,
                "proposed_new_value": os.path.abspath(hit), "candidates": [hit]}
    # 同 basename 掃描全部目錄
    hits: list[str] = []
    for d in tpl_dirs:
        c = os.path.join(d, basename)
        if is_real_file(c):
            hits.append(os.path.abspath(c))
    uniq = sorted(set(hits))
    if len(uniq) == 1:
        in_templates = os.path.normcase(uniq[0]) == os.path.normcase(
            os.path.abspath(os.path.join(engine_dir, "templates", basename)))
        if not STEP_PAT.match(basename):  # Tier 3a：唯一語意同名（0.75）
            new_val = basename if in_templates else uniq[0]
            return {"tier": "3a_unique_semantic_basename", "rule": "unique_semantic_basename",
                    "confidence": 0.75, "approved": True,
                    "proposed_new_value": new_val, "candidates": uniq}
        # Tier 3b：通用 step_NNN 跨目錄（0.5，須人工）
        return {"tier": "3b_generic_step_basename_manual",
                "rule": "generic_step_basename_manual", "confidence": 0.5,
                "approved": False, "proposed_new_value": None, "candidates": uniq}
    if len(uniq) >= 2:  # Tier 4a：多候選歧義（0.0，強制人工）
        return {"tier": "4a_ambiguous_multiple_candidates",
                "rule": "ambiguous_multiple_candidates", "confidence": 0.0,
                "approved": False, "proposed_new_value": None, "candidates": uniq}
    return {"tier": "4b_no_candidate", "rule": "no_candidate", "confidence": 0.0,
            "approved": False, "proposed_new_value": None, "candidates": []}


# ---------------------------------------------------------------------------
# Dry-run：產提案（全唯讀）
# ---------------------------------------------------------------------------
def make_proposal(engine_dir: str, broken: list[dict],
                  min_confidence: float) -> dict:
    tpl_dirs = scan_template_dirs(engine_dir)
    wf_cache: dict[str, dict] = {}
    files: dict[str, dict] = {}
    repairs: list[dict] = []
    advisory: list[str] = []
    for m in broken:
        wf_file = m.get("workflow_file") or f"{m.get('workflow')}.json"
        wpath = os.path.join(engine_dir, "saved_workflows", wf_file)
        if wf_file not in wf_cache:
            try:
                wf_cache[wf_file] = json.load(open(wpath, encoding="utf-8"))
                files.setdefault(wf_file, {"source_sha256": sha256_file(wpath),
                                           "workflow_name": wf_cache[wf_file].get("name")})
            except Exception:
                wf_cache[wf_file] = {}
        wf = wf_cache.get(wf_file, {})
        raw_ref = m.get("raw_ref") or ""
        basename = _win_basename(raw_ref) if raw_ref else (m.get("template") or "")
        tier = match_tier(raw_ref, basename, wf, engine_dir, tpl_dirs)
        repairs.append({"workflow_file": wf_file, "workflow": m.get("workflow"),
                        "step_idx": m.get("step_idx"), "field": m.get("field"),
                        "alt_index": m.get("alt_index"),
                        "expected_old_value": raw_ref or m.get("template"),
                        "confidence": tier["confidence"], "rule": tier["rule"],
                        "tier": tier["tier"], "approved": tier["approved"],
                        "proposed_new_value": tier["proposed_new_value"],
                        "candidates": tier["candidates"]})
    # advisory：source_session 指向已改名目錄（唯讀提示，不動頂層）
    for wf_file, wf in wf_cache.items():
        ss = str(wf.get("source_session") or "")
        if ss and not is_real_file(os.path.join(engine_dir, "recordings", ss)):
            advisory.append(f"{wf_file}: 頂層 source_session '{ss}' 指向不存在目錄（僅提示，不自動改）")
    return {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "engine_dir": os.path.abspath(engine_dir),
            "min_confidence": min_confidence,
            "files": files, "repairs": repairs, "advisory_notes": advisory}


def proposal_markdown(prop: dict) -> str:
    L = ["# 斷鏈修復提案", "",
         f"- 生成：{prop['generated_at']}｜條目：{len(prop['repairs'])}"
         f"｜門檻：{prop['min_confidence']}"]
    for r in prop["repairs"]:
        L.append(f"- `{r['workflow_file']}`#step{r['step_idx']}"
                 f"{f'[alt {r[chr(97)+chr(108)+chr(116)+chr(95)+chr(105)+chr(110)+chr(100)+chr(101)+chr(120)]}]' if r.get('alt_index') is not None else ''}"
                 f" {r['field']}：{r['tier']}（{r['confidence']}，"
                 f"{'approved' if r['approved'] else 'HOLD'}）")
        if r["proposed_new_value"]:
            L.append(f"  - 新值：`{r['proposed_new_value']}`")
    for a in prop["advisory_notes"]:
        L.append(f"- ⚠️ {a}")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------
# --apply：六道安全契約
# ---------------------------------------------------------------------------
def _check_boundary(new_val: str, engine_dir: str) -> str | None:
    """契約 3：realpath 位於 engine_dir 內且為真實非空檔。回 None=通過，否則錯誤字串。"""
    real_eng = os.path.realpath(engine_dir)
    target = new_val if os.path.isabs(new_val) else os.path.join(engine_dir, new_val)
    real = os.path.realpath(target)
    if not (real == real_eng or real.startswith(real_eng + os.sep)):
        return "path_outside_engine_dir"
    if not is_real_file(real):
        return "target_not_found"
    return None


def _set_action_value(wf: dict, r: dict, new_value: str) -> None:
    a = wf["actions"][r["step_idx"]]
    if r["field"] == "alt_templates":
        a["alt_templates"][r["alt_index"]] = new_value
    else:
        a[r["field"]] = new_value


def _get_action_value(wf: dict, r: dict) -> str | None:
    try:
        a = wf["actions"][r["step_idx"]]
        if r["field"] == "alt_templates":
            return a["alt_templates"][r["alt_index"]]
        return a.get(r["field"])
    except (IndexError, KeyError, TypeError):
        return None


def apply_proposal(engine_dir: str, prop: dict,
                   min_confidence: float, allow_human_only: bool) -> tuple[int, dict]:
    result = {"applied_files": [], "skipped_files": [], "rolled_back": [],
              "aborted": [], "applied_count": 0}
    overall_ok = True
    for wf_file, finfo in prop.get("files", {}).items():
        wpath = os.path.join(engine_dir, "saved_workflows", wf_file)
        if not os.path.isfile(wpath):
            result["aborted"].append({"file": wf_file, "reason": "file_not_found"})
            overall_ok = False
            continue
        repairs = [r for r in prop.get("repairs", []) if r["workflow_file"] == wf_file]
        # 契約 1：ai_edit_policy 策略閘門
        try:
            policy = json.load(open(wpath, encoding="utf-8")).get("ai_edit_policy", "human_only")
        except Exception:
            policy = "human_only"
        if policy == "human_only" and not allow_human_only:
            result["skipped_files"].append({"file": wf_file,
                                            "reason": "skipped_policy_human_only"})
            continue
        # 契約 2a：TOCTOU 雜湊鎖
        try:
            cur_sha = sha256_file(wpath)
        except OSError as exc:
            result["aborted"].append({"file": wf_file, "reason": f"read_failed:{exc}"})
            overall_ok = False
            continue
        if cur_sha != finfo.get("source_sha256"):
            result["aborted"].append({"file": wf_file, "reason": "aborted_source_modified"})
            overall_ok = False
            continue
        wf = json.load(open(wpath, encoding="utf-8"))
        orig_snapshot = copy.deepcopy(wf)
        # 契約 2b：expected_old_value 校驗＋資格過濾＋契約 3：路徑邊界
        usable: list[dict] = []
        for r in repairs:
            if not r.get("approved") or (r.get("confidence") or 0) < min_confidence:
                continue
            if r.get("proposed_new_value") is None:
                continue
            assert isinstance(r["proposed_new_value"], str)
            if _get_action_value(wf, r) != r.get("expected_old_value"):
                result["aborted"].append({"file": wf_file, "reason": "aborted_value_mismatch",
                                          "step_idx": r["step_idx"], "field": r["field"]})
                overall_ok = False
                continue
            err = _check_boundary(r["proposed_new_value"], engine_dir)
            if err:
                result["aborted"].append({"file": wf_file, "reason": f"boundary_{err}",
                                          "step_idx": r["step_idx"]})
                overall_ok = False
                continue
            usable.append(r)
        if not usable:
            if any(r["workflow_file"] == wf_file for r in repairs):
                result["skipped_files"].append({"file": wf_file,
                                                "reason": "no_qualified_repairs"})
            continue
        # 契約 4：備份先行＋SHA256 校驗（無冒號目錄）
        backup_dir = os.path.join(engine_dir, "backups", safe_stamp())
        os.makedirs(backup_dir, exist_ok=True)
        bpath = os.path.join(backup_dir, wf_file)
        try:
            shutil.copy2(wpath, bpath)
            if sha256_file(bpath) != cur_sha:
                raise OSError("backup sha mismatch")
        except Exception as exc:
            result["aborted"].append({"file": wf_file, "reason": f"backup_failed:{exc}"})
            overall_ok = False
            continue
        # 記憶體套用
        expected_actions = [(r["step_idx"], r["field"], r.get("alt_index"),
                             r["proposed_new_value"]) for r in usable]
        for r in usable:
            _set_action_value(wf, r, r["proposed_new_value"])
        # 契約 5：結構不變性驗證
        viol = _structural_violations(orig_snapshot, wf, expected_actions)
        if viol:
            result["aborted"].append({"file": wf_file, "reason": f"structure_{viol}"})
            overall_ok = False
            continue
        tmp = wpath + ".ref_fixer.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(wf, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, wpath)
            # 覆驗：合法 JSON＋全部新路徑存在
            recheck = json.load(open(wpath, encoding="utf-8"))
            for r in usable:
                v = _get_action_value(recheck, r)
                if v != r["proposed_new_value"] or not is_real_file(
                        v if os.path.isabs(v) else os.path.join(engine_dir, v)):
                    raise OSError(f"recheck_failed:{r['step_idx']}")
            result["applied_files"].append({"file": wf_file, "count": len(usable),
                                            "backup": bpath})
            result["applied_count"] += len(usable)
        except Exception as exc:
            # 契約 5：失敗自動回滾
            try:
                shutil.copy2(bpath, tmp)
                os.replace(tmp, wpath)
                result["rolled_back"].append({"file": wf_file, "error": str(exc)[:150]})
            except Exception as exc2:
                result["rolled_back"].append({"file": wf_file, "error": f"{exc} / rollback:{exc2}"})
            overall_ok = False
    return (EXIT_OK if overall_ok and not result["rolled_back"] else EXIT_VERIFY), result


def _structural_violations(before: dict, after: dict,
                           changes: list[tuple]) -> str | None:
    """頂層非 actions 欄位深度相等；actions 長度與 type 序列不變；僅指定點變更。"""
    ka = {k: v for k, v in before.items() if k != "actions"}
    kb = {k: v for k, v in after.items() if k != "actions"}
    if json.dumps(ka, sort_keys=True, ensure_ascii=False) != json.dumps(kb, sort_keys=True, ensure_ascii=False):
        return "top_level_changed"
    if len(before.get("actions", [])) != len(after.get("actions", [])):
        return "actions_len_changed"
    if [a.get("type") for a in before.get("actions", [])] != [a.get("type") for a in after.get("actions", [])]:
        return "action_types_changed"
    allowed = {(s, f, ai) for s, f, ai, _ in changes}
    for i, (ba, aa) in enumerate(zip(before["actions"], after["actions"])):
        diffs = {k for k in set(ba) | set(aa) if json.dumps(ba.get(k), sort_keys=True) != json.dumps(aa.get(k), sort_keys=True)}
        for k in diffs:
            if not any(s == i and f == k for s, f, _ in allowed):
                return f"unexpected_change@step{i}.{k}"
    return None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="工作流斷鏈修復提案器（4 層匹配＋6 道安全契約）")
    ap.add_argument("--engine-dir",
                    default=os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")),
                                         "Desktop", "0-Tokens-Portable"))
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="產提案（預設；全唯讀）")
    mode.add_argument("--apply", action="store_true", help="套用提案（六道契約）")
    ap.add_argument("--proposal", default=None, help="--apply 的提案 JSON 路徑")
    ap.add_argument("--health-json", default=None, help="T3 日報 JSON（含 missing[]）")
    ap.add_argument("--out-proposal", default=None)
    ap.add_argument("--out-md", default=None)
    ap.add_argument("--result-out", default=None)
    ap.add_argument("--min-confidence", type=float, default=0.75)
    ap.add_argument("--allow-human-only", action="store_true",
                    help="顯式覆寫 ai_edit_policy=human_only 的拒改保護")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    engine_dir = os.path.abspath(args.engine_dir)
    if not os.path.isdir(engine_dir):
        print(json.dumps({"ok": False, "error": f"引擎目錄不存在：{engine_dir}"},
                         ensure_ascii=False))
        return EXIT_ARGS
    if args.apply:
        if not args.proposal or not os.path.isfile(args.proposal):
            print(json.dumps({"ok": False, "error": "--apply 需要 --proposal <json>"},
                             ensure_ascii=False))
            return EXIT_ARGS
        prop = json.load(open(args.proposal, encoding="utf-8"))
        code, result = apply_proposal(engine_dir, prop, args.min_confidence,
                                      args.allow_human_only)
        out = args.result_out or os.path.join(
            engine_dir, "reports", f"ref_fixer_apply_{safe_stamp()}.json")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        result["result_file"] = out
        print(json.dumps(result, ensure_ascii=False))
        return code
    # dry-run（預設）
    broken = collect_broken(engine_dir, args.health_json)
    prop = make_proposal(engine_dir, broken, args.min_confidence)
    stamp = safe_stamp()
    out_json = args.out_proposal or os.path.join(
        engine_dir, "reports", f"ref_fixer_proposal_{stamp}.json")
    out_md = args.out_md or out_json.replace(".json", ".md")
    os.makedirs(os.path.dirname(out_json), exist_ok=True)
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(prop, f, ensure_ascii=False, indent=1)
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(proposal_markdown(prop))
    auto = sum(1 for r in prop["repairs"] if r["approved"])
    print(json.dumps({"ok": True, "mode": "dry_run", "broken": len(broken),
                      "auto_approved": auto, "proposal": out_json, "md": out_md},
                     ensure_ascii=False))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
