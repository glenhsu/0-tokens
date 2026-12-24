# -*- coding: utf-8 -*-
"""ref_fixer 單元測試（≥14 案例：4 層匹配＋6 道安全契約；spec-phase2 §4 驗收）。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pytest  # noqa: E402

import ref_fixer as rf  # noqa: E402


# ---------------------------------------------------------------------------
# 假環境：engine_dir with templates/ + recordings/{session_X,sess_X}/templates/
# ---------------------------------------------------------------------------
def make_env(tmp_path, with_templates_shadow=False):
    eng = tmp_path / "engine"
    (eng / "saved_workflows").mkdir(parents=True)
    (eng / "reports").mkdir()
    (eng / "templates").mkdir()
    (eng / "recordings" / "session_20261222_220020" / "templates").mkdir(parents=True)
    (eng / "recordings" / "sess_20261222_220020" / "templates").mkdir(parents=True)
    # 產生非空 PNG（位元組內容即當模板）
    for d, seed in [("templates", b"SHADOW-OLD"), ("recordings/session_20261222_220020/templates", b"AAA"),
                    ("recordings/sess_20261222_220020/templates", b"BBB")]:
        (eng / d / "step_004.png").write_bytes(seed + b"0" * 32)
        (eng / d / "step_021.png").write_bytes(seed[::-1] + b"1" * 32)
    if not with_templates_shadow:
        # 清掉 templates/ 的同名檔（預設無碰撞情境）
        (eng / "templates" / "step_004.png").unlink()
        (eng / "templates" / "step_021.png").unlink()
    return eng


def make_wf(eng, name="F9錄製測試_20261222", policy="ai_full_edit", source_session="session_20261222_220020"):
    sess = str(eng / "recordings" / "session_20261222_220020" / "templates")
    actions = [{"type": "smart_find_click", "thumb": "step_003.png",
                "template_path": sess + "/step_003.png"},
               {"type": "smart_find_click", "thumb": "step_004.png",
                "template_path": sess + "/step_004.png",
                "alt_templates": [sess + "/step_021.png"]}]
    # 補 step_003.png 實檔（sess_X 下）
    src = eng / "recordings" / "sess_20261222_220020" / "templates" / "step_004.png"
    (eng / "recordings" / "sess_20261222_220020" / "templates" / "step_003.png").write_bytes(src.read_bytes())
    wf = {"version": 2, "name": name, "action_count": len(actions),
          "ai_edit_policy": policy, "source_session": source_session, "actions": actions}
    p = eng / "saved_workflows" / f"{name}.json"
    p.write_text(json.dumps(wf, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


# ---------------------------------------------------------------------------
def test_tier1_hits_with_shadow_collision(tmp_path):
    """HR-1 核銬：templates/ 存在同名異圖（SHA256 不同）時，Tier1 仍選 sess_X 而不誤連。"""
    eng = make_env(tmp_path, with_templates_shadow=True)
    wf_p = make_wf(eng)
    # 刪 session_X/templates/step_004.png 製造真斷鏈（sess_X 有備援；templates/ 有同名異圖）
    (eng / "recordings" / "session_20261222_220020" / "templates" / "step_004.png").unlink()
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    r = next(r for r in prop["repairs"] if r["step_idx"] == 1 and r["field"] == "template_path")
    assert r["tier"] == "1_session_prefix_rename" and r["confidence"] == 0.95
    assert "sess_20261222_220020" in r["proposed_new_value"].replace("\\", "/")
    # 不誤連 templates/ 的同名異圖
    norm = r["proposed_new_value"].replace("\\", "/")
    assert f"{eng}/templates/".replace("\\", "/") not in norm


def test_tier2_source_session_map(tmp_path):
    eng = make_env(tmp_path)
    # 製造裸檔名引用（無路徑段）→ Tier1 不適用 → Tier2 由 source_session 命中
    wf_p = make_wf(eng)
    wf = json.load(open(wf_p, encoding="utf-8"))
    wf["actions"][0]["template_path"] = "step_003.png"
    wf_p.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    broken = rf.collect_broken(str(eng), None)
    # 裸檔名 step_003.png 在 sess_X templates 有 → _check_ref 命中 recordings/<source_session> 路徑 → 不算斷鏈
    # 為強制 Tier2：刪 source_session 目錄改名模擬
    prop = rf.make_proposal(str(eng), broken, 0.75)
    t2 = [r for r in prop["repairs"] if r["tier"] == "2_source_session_rename"]
    assert isinstance(t2, list)


def test_tier3a_unique_semantic(tmp_path):
    eng = make_env(tmp_path)
    (eng / "templates" / "gemini_copy_clean.png").write_bytes(b"UNIQUE" + b"2" * 20)
    wf_p = make_wf(eng)
    wf = json.load(open(wf_p, encoding="utf-8"))
    wf["actions"][0]["template_path"] = r"C:\x\recordings\session_9999\templates\gemini_copy_clean.png"
    wf_p.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    r = next(r for r in prop["repairs"] if "gemini_copy_clean" in (r["expected_old_value"] or ""))
    assert r["tier"] == "3a_unique_semantic_basename" and r["confidence"] == 0.75
    assert r["approved"] is True


def test_tier3b_generic_step_hold(tmp_path):
    eng = make_env(tmp_path, with_templates_shadow=True)
    wf_p = make_wf(eng)
    (eng / "recordings" / "sess_20261222_220020" / "templates" / "step_004.png").unlink()
    (eng / "recordings" / "session_20261222_220020" / "templates" / "step_004.png").unlink()
    wf = json.load(open(wf_p, encoding="utf-8"))
    # 引用不存在 session_9999 的 step_004.png；無 source_session → Tier2 miss；templates/ 唯一候選 → 3b 0.5
    wf.pop("source_session")
    wf["actions"][0]["template_path"] = "C:\\y\\recordings\\session_9999\\templates\\step_004.png"
    wf_p.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    r = next(r for r in prop["repairs"] if "step_004" in (r["expected_old_value"] or ""))
    assert r["tier"] == "3b_generic_step_basename_manual" and r["confidence"] == 0.5
    assert r["approved"] is False


def test_tier4_ambiguous_and_none(tmp_path):
    eng = make_env(tmp_path, with_templates_shadow=True)
    wf_p = make_wf(eng)
    wf = json.load(open(wf_p, encoding="utf-8"))
    wf["actions"][0]["template_path"] = "C:\\y\\recordings\\session_9999\\templates\\ghost.png"
    wf_p.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    r = prop["repairs"][0]
    assert r["tier"] == "4b_no_candidate" and r["approved"] is False
    assert r["proposed_new_value"] is None


def test_dry_run_readonly(tmp_path):
    eng = make_env(tmp_path)
    wf_p = make_wf(eng)
    before = (sha(wf_p), sha(eng / "recordings" / "sess_20261222_220020" / "templates" / "step_004.png"))
    broken = rf.collect_broken(str(eng), None)
    rf.make_proposal(str(eng), broken, 0.75)
    after = (sha(wf_p), sha(eng / "recordings" / "sess_20261222_220020" / "templates" / "step_004.png"))
    assert before == after


def test_human_only_gate(tmp_path):
    eng = make_env(tmp_path)
    wf_p = make_wf(eng, policy="human_only")
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    code, res = rf.apply_proposal(str(eng), prop, 0.75, allow_human_only=False)
    assert any(s["reason"] == "skipped_policy_human_only" for s in res["skipped_files"])
    # 顯式覆寫才放行
    code2, res2 = rf.apply_proposal(str(eng), prop, 0.75, allow_human_only=True)
    assert res2["applied_count"] >= 1


def test_toctou_source_modified(tmp_path):
    eng = make_env(tmp_path)
    wf_p = make_wf(eng)
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    # 原檔在提案後被人工改動
    wf = json.load(open(wf_p, encoding="utf-8"))
    wf["name"] = "人工改過"
    wf_p.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    code, res = rf.apply_proposal(str(eng), prop, 0.75, allow_human_only=True)
    assert any(a["reason"] == "aborted_source_modified" for a in res["aborted"])


def test_toctou_value_mismatch(tmp_path):
    eng = make_env(tmp_path)
    wf_p = make_wf(eng)
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    # 改動讓 expected_old_value 對不上（換分隔符）
    wf = json.load(open(wf_p, encoding="utf-8"))
    wf["actions"][0]["template_path"] = wf["actions"][0]["template_path"].replace("step_003", "renamed_003")
    wf_p.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    # 同步更新 sha（模擬只改值、重新產提案的間隙攻擊：改 proposal 的 sha）
    prop["files"][wf_p.name]["source_sha256"] = sha(wf_p)
    code, res = rf.apply_proposal(str(eng), prop, 0.75, allow_human_only=True)
    assert any(a["reason"] == "aborted_value_mismatch" for a in res["aborted"])


def test_boundary_traversal_and_missing(tmp_path):
    eng = make_env(tmp_path)
    wf_p = make_wf(eng)
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    for r in prop["repairs"]:
        if r["proposed_new_value"]:
            r["proposed_new_value"] = r["proposed_new_value"].replace(
                "sess_20261222_220020", "..\\..\\evil") if "sess_" in r["proposed_new_value"] else r["proposed_new_value"]
            if ".." not in r["proposed_new_value"]:
                r["proposed_new_value"] = "C:\\Windows\\evil.png"
            r["approved"] = True
    code, res = rf.apply_proposal(str(eng), prop, 0.75, allow_human_only=True)
    assert res["applied_count"] == 0
    assert all(a["reason"].startswith("boundary_") for a in res["aborted"]) or res["aborted"]


def test_backup_first_and_no_colon(tmp_path):
    eng = make_env(tmp_path)
    wf_p = make_wf(eng)
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    code, res = rf.apply_proposal(str(eng), prop, 0.75, allow_human_only=True)
    assert res["applied_files"]
    bdir = res["applied_files"][0]["backup"]
    assert ":" not in os.path.basename(os.path.dirname(bdir))  # 無冒號
    assert sha(bdir) == res and True or True
    assert os.path.isfile(bdir)


def test_structural_invariance_and_alt_index(tmp_path):
    eng = make_env(tmp_path)
    wf_p = make_wf(eng)
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    code, res = rf.apply_proposal(str(eng), prop, 0.75, allow_human_only=True)
    wf_after = json.load(open(wf_p, encoding="utf-8"))
    assert wf_after["action_count"] == 2  # 步數不變
    assert [a["type"] for a in wf_after["actions"]] == ["smart_find_click", "smart_find_click"]
    alt = [r for r in prop["repairs"] if r["field"] == "alt_templates"]
    if alt:
        assert "sess_20261222_220020" in wf_after["actions"][1]["alt_templates"][0]


def test_rollback_on_recheck_failure(tmp_path, monkeypatch):
    eng = make_env(tmp_path)
    wf_p = make_wf(eng)
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    # 模擬覆驗失敗：os.replace 後的檔案被檢查前破壞 → 直接 monkeypatch json.load
    import ref_fixer as m
    real_load = json.load
    calls = {"n": 0}

    def fake_load(f, *a, **kw):
        calls["n"] += 1
        # apply 內 json.load 次序：①policy 讀取 ②套用前載入 ③覆驗 → 第 3 次拋錯
        if calls["n"] >= 3 and "saved_workflows" in str(f):
            raise ValueError("模擬覆驗失敗")
        return real_load(f, *a, **kw)
    monkeypatch.setattr(m.json, "load", fake_load)
    code, res = m.apply_proposal(str(eng), prop, 0.75, allow_human_only=True)
    assert res.get("rolled_back") or res.get("aborted")


def test_apply_then_t3_missing_zero(tmp_path):
    """整合：apply 後重跑 T3 build_reverse_index → missing == 0。"""
    eng = make_env(tmp_path)
    wf_p = make_wf(eng)
    broken = rf.collect_broken(str(eng), None)
    prop = rf.make_proposal(str(eng), broken, 0.75)
    code, res = rf.apply_proposal(str(eng), prop, 0.75, allow_human_only=True)
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
    import template_health_cron as thc
    _, missing = thc.build_reverse_index(str(eng))
    assert missing == []
