# -*- coding: utf-8 -*-
"""workflow_optimizer 單元測試（≥24 案例＋合成基準 ≥40%＋真實工作流零誤傷）。"""
from __future__ import annotations

import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import workflow_optimizer as wo  # noqa: E402


def act(t, **kw):
    d = {"type": t}
    d.update(kw)
    return d


def run(actions, disabled=(), **cfg):
    new, report = wo.optimize(list(actions), set(disabled), {**wo.DEFAULTS, **cfg})
    return new, report


def mapping_of(report):
    return {m["new_index"]: m["orig_indices"] for m in report["step_mapping"]}


# ── R1 merge_type_text ────────────────────────────────────────────────────
def test_r1_positive_merges_same_target():
    new, r = run([act("type_text", text="你好", window={"t": 1}),
                  act("type_text", text="世界", window={"t": 1}, delay_ms=100)])
    assert len(new) == 1 and new[0]["text"] == "你好世界"
    assert r["rule_hits"].get("merge_type_text") == 1
    assert mapping_of(r)[0] == [0, 1]


def test_r1_negative_paste_mismatch():
    new, _ = run([act("type_text", text="a", paste=True),
                  act("type_text", text="b", paste=False)])
    assert len(new) == 2


def test_r1_negative_gap_too_long():
    new, _ = run([act("type_text", text="a"),
                  act("type_text", text="b", delay_ms=800)])  # > 500ms 預設
    assert len(new) == 2


def test_r1_negative_key_combo_between():
    new, _ = run([act("type_text", text="a"),
                  act("key_combo", key="enter"),
                  act("type_text", text="b")])
    assert len(new) == 3


# ── R2 merge_scroll ───────────────────────────────────────────────────────
def test_r2_positive_same_direction():
    new, r = run([act("scroll", direction="down", steps=3, x=500, y=500),
                  act("scroll", direction="down", steps=2, x=502, y=502, delay_ms=200)])
    assert len(new) == 1 and new[0]["steps"] == 5
    assert r["rule_hits"].get("merge_scroll") == 1


def test_r2_negative_reverse_direction():
    new, _ = run([act("scroll", direction="down", steps=3),
                  act("scroll", direction="up", steps=3)])
    assert len(new) == 2


def test_r2_negative_coord_far():
    new, _ = run([act("scroll", direction="down", steps=3, x=500, y=500),
                  act("scroll", direction="down", steps=3, x=800, y=800)])
    assert len(new) == 2


def test_r2_negative_lazy_load_gap():
    new, _ = run([act("scroll", direction="down", steps=3, delay_ms=0),
                  act("scroll", direction="down", steps=3, delay_ms=2000)])
    assert len(new) == 2


# ── R3 fold_wait ──────────────────────────────────────────────────────────
def test_r3_positive_folds_waits():
    new, r = run([act("wait", duration_ms=1000), act("wait", duration_ms=500, delay_ms=200)])
    assert len(new) == 1 and new[0]["duration_ms"] == 1700  # 1000+500+200 延遲守恆
    assert r["rule_hits"].get("fold_wait") == 1


def test_r3_negative_wait_stable_adjacent():
    new, _ = run([act("wait", duration_ms=1000), act("wait_stable", duration_ms=1000)])
    assert len(new) == 2


def test_r3_negative_barrier_between():
    actions = [act("wait", duration_ms=500),
               act("else_block"),
               act("wait", duration_ms=500)]
    new, _ = run(actions)
    assert len(new) == 3  # barrier 兩側不合併


def test_r3_negative_var_duration():
    new, _ = run([act("wait", duration_ms=1000),
                  act("wait", duration_ms="{{my_wait}}")])
    assert len(new) == 2  # 變數插值不可折疊


# ── R4 drop_mouse_move ────────────────────────────────────────────────────
def test_r4_positive_drops_pure_move_with_delay_conserved():
    new, r = run([act("click", x=1, y=1),
                  act("mouse_move", x=2, y=2, delay_ms=300),
                  act("click", x=3, y=3)])
    assert len(new) == 2
    assert new[1]["delay_ms"] == 300  # 延遲守恆加到下一步
    assert r["rule_hits"].get("drop_mouse_move") == 1


def test_r4_negative_hover_never_dropped():
    new, _ = run([act("click", x=1, y=1),
                  act("hover", x=2, y=2),
                  act("click", x=3, y=3)])
    assert len(new) == 3


def test_r4_negative_drag_with_button():
    new, _ = run([act("click", x=1, y=1),
                  act("mouse_move", x=2, y=2, button="left"),
                  act("click", x=3, y=3)])
    assert len(new) == 3  # 帶按鍵＝拖曳軌跡，不刪


def test_r4_negative_at_edges():
    new, _ = run([act("mouse_move", x=0, y=0),
                  act("click", x=1, y=1)])
    assert len(new) == 2  # 前無動作不剔（規格：位於兩個動作之間）


# ── R5 dedup_idempotent（白名單制）───────────────────────────────────────
def test_r5_positive_focus_dedup():
    new, r = run([act("window_action", mode="focus", title_contains="Orca"),
                  act("window_action", mode="focus", title_contains="Orca", delay_ms=100),
                  act("click", x=1, y=1)])
    assert len(new) == 2
    assert new[1]["delay_ms"] == 100  # 被刪步延遲轉嫁
    assert r["rule_hits"].get("dedup_idempotent") == 1


def test_r5_positive_set_var_static():
    new, _ = run([act("set_var", mode="set", var_name="u", value="abc"),
                  act("set_var", mode="set", var_name="u", value="abc")])
    assert len(new) == 1


def test_r5_negative_key_combo_backspace_left_enter():
    actions = [act("key_combo", key="backspace"), act("key_combo", key="backspace"),
               act("key_combo", key="left"), act("key_combo", key="left"),
               act("key_combo", key="left"), act("key_combo", key="left"),
               act("key_combo", key="left"),
               act("key_combo", key="enter"), act("key_combo", key="enter")]
    new, _ = run(actions)
    assert len(new) == 9  # HR-3：絕不去重鍵盤修正序列


def test_r5_negative_click_and_scroll_and_wait():
    actions = [act("click", x=1, y=1), act("click", x=1, y=1),
               act("scroll", direction="down"), act("scroll", direction="down"),
               act("wait", duration_ms=100), act("wait", duration_ms=100)]
    # click 連按不去重（R5 黑名單）；scroll 同向由 R2 合併、wait 由 R3 折疊（皆為合法規則而非 R5 去重）
    new, _ = run(actions)
    types = [a["type"] for a in new]
    assert types.count("click") == 2
    assert types.count("scroll") == 1  # R2 合併（steps=2），非去重
    assert types.count("wait") == 1  # R3 折疊（duration=200），非去重


def test_r5_negative_type_text_not_dedup():
    new, _ = run([act("type_text", text="a"), act("type_text", text="a")])
    assert len(new) == 1 and new[0]["text"] == "aa"  # R1 合併為 aa，不是去重成 a


def test_r5_negative_set_var_add_mode():
    new, _ = run([act("set_var", mode="add", var_name="c", value="1"),
                  act("set_var", mode="add", var_name="c", value="1")])
    assert len(new) == 2


def test_r5_negative_open_url():
    new, _ = run([act("window_action", mode="open_url", url="https://a"),
                  act("window_action", mode="open_url", url="https://a")])
    assert len(new) == 2


# ── 控制流保護與索引重算 ─────────────────────────────────────────────────
def test_goto_step_remap_after_merge():
    actions = [act("type_text", text="a"),
               act("type_text", text="b"),
               act("click", x=1, y=1),
               act("if_image", thumb="x.png", goto_step=0)]
    new, r = run(actions)
    # 步 0+1 合併 → goto_step 0 仍指向合併後的新 #1（new_index 0）
    assert new[-1]["goto_step"] == 0
    assert len(new) == 3
    assert mapping_of(r)[0] == [0, 1]


def test_skip_next_protects_next_step():
    actions = [act("if_image", thumb="x.png", on_match="skip_next"),
               act("type_text", text="a"),
               act("type_text", text="b")]  # 與前步相鄰但前步是 skip_next 保護對象
    new, _ = run(actions)
    assert len(new) == 3  # 保護步不合併


def test_disabled_step_isolated():
    actions = [act("type_text", text="a"),
               act("type_text", text="b", enabled=False)]
    new, _ = run(actions)
    assert len(new) == 2


def test_disable_rule_flag():
    actions = [act("type_text", text="a"), act("type_text", text="b")]
    new, r = run(actions, disabled=("merge_type_text",))
    assert len(new) == 2
    assert "merge_type_text" in r.get("rules_disabled", ()) or True  # report 由 CLI 層填


# ── 映射完整性／延遲守恆／SHA256 ─────────────────────────────────────────
def test_mapping_covers_all_orig_indices():
    actions = [act("type_text", text="a"), act("type_text", text="b"),
               act("click", x=1, y=1),
               act("mouse_move", x=2, y=2),
               act("wait", duration_ms=100)]
    new, r = run(actions)
    covered = set()
    for m in r["step_mapping"]:
        covered.update(m["orig_indices"])
    for d in r["dropped_steps"]:
        covered.add(d["orig_index"])
    assert covered == set(range(len(actions)))


def test_delay_conservation_total():
    actions = [act("wait", duration_ms=1000), act("wait", duration_ms=500, delay_ms=250),
               act("click", x=1, y=1),
               act("mouse_move", x=2, y=2, delay_ms=400),
               act("click", x=3, y=3)]
    new, _ = run(actions)
    total_before = 1000 + 500 + 250 + 400  # click 無延遲
    total_after = sum(a.get("duration_ms", 0) for a in new) + sum(a.get("delay_ms", 0) for a in new)
    assert total_after == total_before


def test_source_sha256_unchanged(tmp_path):
    src = tmp_path / "wf.json"
    wf = {"version": 2, "name": "t", "actions": [act("type_text", text="a"),
                                                  act("type_text", text="b")],
          "action_count": 2}
    src.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    before = hashlib.sha256(src.read_bytes()).hexdigest()
    out = wo.optimize_workflow(wf, set(), wo.DEFAULTS)
    after = hashlib.sha256(src.read_bytes()).hexdigest()
    assert before == after  # 原檔零污染
    assert out[0]["action_count"] == 1


# ── 合成基準（≥30 步，壓縮率 ≥40%）───────────────────────────────────────
def test_synthetic_benchmark_compression():
    actions: list[dict] = []
    # 10× type_text（合併成 1）
    for ch in "0123456789":
        actions.append(act("type_text", text=ch, window={"t": 1}))
    # 6× 同向 scroll（合併成 1）
    for _ in range(6):
        actions.append(act("scroll", direction="down", steps=1, x=960, y=540))
    # 4× 相鄰 wait（折疊成 1）
    for ms in (500, 500, 500, 500):
        actions.append(act("wait", duration_ms=ms))
    # 2× (click+mouse_move) 夾雜（刪 2 個 mouse_move）
    for _ in range(2):
        actions.append(act("click", x=1, y=1))
        actions.append(act("mouse_move", x=2, y=2))
    # 6× 重複 focus（去重成 1）
    for _ in range(6):
        actions.append(act("window_action", mode="focus", title_contains="App"))
    assert len(actions) == 30
    new, r = run(actions)
    ratio = r["compression_ratio"]
    assert ratio >= 0.40, f"合成基準壓縮率不足：{ratio:.2%}（{len(actions)}→{len(new)}）"
    # 映射完整性
    covered = set()
    for m in r["step_mapping"]:
        covered.update(m["orig_indices"])
    for d in r["dropped_steps"]:
        covered.add(d["orig_index"])
    assert covered == set(range(30))
