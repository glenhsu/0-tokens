#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""workflow_optimizer.py — 0-tokens 工作流純規則壓縮器（優化管線 Stage 1，spec v1.0 T2）

原則：零誤傷優先於高壓縮率。原檔零污染（唯讀），輸出 <原名>.opt.json（純 v2 Schema）
與獨立報告 <原名>.opt.report.json（step_mapping/dropped_steps/統計）。
規則順序固定 R4 → R1 → R2 → R3 → R5；控制流 Barrier 絕不跨界合併。
依賴：純 stdlib。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import sys
import time
from typing import Any

# ---------------------------------------------------------------------------
# 常數
# ---------------------------------------------------------------------------
CONTROL_FLOW_TYPES = {"if_block", "elif_block", "else_block", "while_block",
                      "repeat_block", "end_block", "loop_control"}
RULE_ORDER = ["drop_mouse_move", "merge_type_text", "merge_scroll", "fold_wait", "dedup_idempotent"]
RULE_NAMES = {"merge_type_text": "R1 連續文字輸入合併",
              "merge_scroll": "R2 相鄰同向捲動累加",
              "fold_wait": "R3 相鄰固定等待折疊",
              "drop_mouse_move": "R4 純滑鼠移動剔除",
              "dedup_idempotent": "R5 白名單冪等去重"}
DEFAULTS = dict(max_type_gap_ms=500, max_scroll_gap_ms=1000,
                scroll_coord_tolerance=10, max_merged_scroll_steps=50)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _win(a: dict) -> Any:
    return json.dumps(a.get("window"), ensure_ascii=False, sort_keys=True)


def _paste(a: dict) -> bool:
    return bool(a.get("paste", False))


def _coord(a: dict) -> tuple[float, float] | None:
    if "x" in a and "y" in a:
        return (float(a["x"]), float(a["y"]))
    return None


def _delay(a: dict) -> int:
    return int(a.get("delay_ms", 0) or 0)


def _set_delay(a: dict, v: int) -> None:
    if v:
        a["delay_ms"] = int(v)
    else:
        a.pop("delay_ms", None)


# ---------------------------------------------------------------------------
# Slot 模型
# ---------------------------------------------------------------------------
class Slot:
    """一個輸出槽位：聚合若干原步驟索引，最終產出一個動作。"""

    def __init__(self, idx: int, action: dict) -> None:
        self.orig_indices: list[int] = [idx]
        self.action: dict = action
        self.is_barrier: bool = False            # 泛用 barrier（控制流/goto 目標/skip_next/停用）
        self.barrier_control: bool = False       # 嚴格隔離：控制流／skip_next 保護／停用步
        self.barrier_gototarget: bool = False    # 索引錨定：goto 目標（可吸收右側、不可被併入左側）
        self.rules: list[str] = []               # 本槽經歷的合併規則

    @property
    def first(self) -> dict:
        return self.action

    def clone_action(self) -> dict:
        return copy.deepcopy(self.action)


def build_slots(actions: list[dict]) -> list[Slot]:
    """建立槽位並標記 barrier（控制流／goto_step 目標／skip_next 保護／enabled=false）。"""
    slots = [Slot(i, copy.deepcopy(a)) for i, a in enumerate(actions)]
    n = len(actions)

    def is_barrier_action(a: dict) -> bool:
        return (a.get("type") in CONTROL_FLOW_TYPES
                or a.get("enabled") is False)

    for i, a in enumerate(actions):
        if is_barrier_action(a):
            slots[i].is_barrier = True
            slots[i].barrier_control = True
        if a.get("type") == "if_image":
            for key in ("goto_step", "else_goto_step"):
                t = a.get(key)
                if isinstance(t, int) and 0 <= t < n:
                    slots[t].is_barrier = True
                    slots[t].barrier_gototarget = True  # 索引錨定（非嚴格隔離）
            for key in ("on_match", "on_else"):
                if a.get(key) == "skip_next" and i + 1 < n:
                    slots[i + 1].is_barrier = True
                    slots[i + 1].barrier_control = True
    return slots


def adjacent_ok(slots: list[Slot], i: int) -> bool:
    """槽位 i 與 i+1 之間是否允許合併。

    - 嚴格 barrier（控制流/skip_next/停用）：任一側即禁
    - goto 目標錨定：作為「右側被吸收」時禁（索引會位移）；作為「左側吸收者」時允許（索引不動）
    """
    if not (0 <= i < len(slots) - 1):
        return False
    left, right = slots[i], slots[i + 1]
    if left.barrier_control or right.barrier_control:
        return False
    if right.barrier_gototarget:
        return False
    return True


# ---------------------------------------------------------------------------
# 五條規則（輸入 slots；回傳本趟觸發次數與刪減步數）
# ---------------------------------------------------------------------------
def rule_drop_mouse_move(slots: list[Slot], cfg: dict, hits: dict) -> None:
    removed = 0
    i = 0
    while i < len(slots):
        s = slots[i]
        a = s.action
        if (i == 0 or s.is_barrier or s.action.get("type") != "mouse_move"
                or len(s.orig_indices) != 1
                or (a.get("button") not in (None, "", "none"))
                or a.get("hold_ms")):
            i += 1
            continue
        # 剔除：delay_ms 守恆 → 加到緊接下一步（若存在且非 barrier）
        delay = _delay(a)
        if i + 1 < len(slots):
            _set_delay(slots[i + 1].action, _delay(slots[i + 1].action) + delay)
        slots.pop(i)
        removed += 1
        hits["drop_mouse_move"] = hits.get("drop_mouse_move", 0) + 1
        # 不前進 i（同位置續掃）
    _ = removed  # 報告以 hits 為準


def rule_merge_type_text(slots: list[Slot], cfg: dict, hits: dict) -> None:
    i = 0
    while i < len(slots) - 1:
        a, b = slots[i].action, slots[i + 1].action
        if (adjacent_ok(slots, i)
                and a.get("type") == "type_text" and b.get("type") == "type_text"
                and a.get("enabled") == b.get("enabled")
                and _win(a) == _win(b)
                and _paste(a) == _paste(b)
                and "{{_clipboard}}" not in str(a.get("text", ""))
                and "{{_clipboard}}" not in str(b.get("text", ""))
                and _delay(b) <= cfg["max_type_gap_ms"]):
            merged = copy.deepcopy(a)
            merged["text"] = str(a.get("text", "")) + str(b.get("text", ""))
            _set_delay(merged, _delay(a))  # 保留首步延遲（b.delay_ms ≤ gap 視為節奏，不累加）
            ns = Slot(slots[i].orig_indices[0], merged)
            ns.orig_indices = slots[i].orig_indices + slots[i + 1].orig_indices
            ns.rules = slots[i].rules + slots[i + 1].rules + ["merge_type_text"]
            ns.is_barrier = slots[i].is_barrier              # P0-4：錨定/控制流旗標隨首步繼承
            ns.barrier_gototarget = slots[i].barrier_gototarget
            ns.barrier_control = slots[i].barrier_control
            slots[i] = ns
            slots.pop(i + 1)
            hits["merge_type_text"] = hits.get("merge_type_text", 0) + 1
        else:
            i += 1


def rule_merge_scroll(slots: list[Slot], cfg: dict, hits: dict) -> None:
    i = 0
    while i < len(slots) - 1:
        a, b = slots[i].action, slots[i + 1].action
        ca, cb = _coord(a), _coord(b)
        dist = (math.hypot(ca[0] - cb[0], ca[1] - cb[1])
                if (ca and cb) else 0.0)
        both_absent = ca is None and cb is None
        if (adjacent_ok(slots, i)
                and a.get("type") == "scroll" and b.get("type") == "scroll"
                and a.get("enabled") == b.get("enabled")
                and a.get("direction") == b.get("direction")
                and _win(a) == _win(b)
                and (both_absent or (ca and cb and dist <= cfg["scroll_coord_tolerance"]))
                and _delay(b) <= cfg["max_scroll_gap_ms"]
                and int(a.get("steps", 1)) + int(b.get("steps", 1)) <= cfg["max_merged_scroll_steps"]):
            merged = copy.deepcopy(a)
            merged["steps"] = int(a.get("steps", 1)) + int(b.get("steps", 1))
            _set_delay(merged, _delay(a))
            ns = Slot(slots[i].orig_indices[0], merged)
            ns.orig_indices = slots[i].orig_indices + slots[i + 1].orig_indices
            ns.rules = slots[i].rules + slots[i + 1].rules + ["merge_scroll"]
            ns.is_barrier = slots[i].is_barrier              # P0-4：錨定/控制流旗標隨首步繼承
            ns.barrier_gototarget = slots[i].barrier_gototarget
            ns.barrier_control = slots[i].barrier_control
            slots[i] = ns
            slots.pop(i + 1)
            hits["merge_scroll"] = hits.get("merge_scroll", 0) + 1
        else:
            i += 1


def rule_fold_wait(slots: list[Slot], cfg: dict, hits: dict) -> None:
    i = 0
    while i < len(slots) - 1:
        a, b = slots[i].action, slots[i + 1].action
        da, db = a.get("duration_ms"), b.get("duration_ms")
        if (adjacent_ok(slots, i)
                and a.get("type") == "wait" and b.get("type") == "wait"
                and a.get("enabled") == b.get("enabled")
                and isinstance(da, (int, float)) and isinstance(db, (int, float))):
            merged = copy.deepcopy(a)
            merged["duration_ms"] = int(da + db + _delay(b))  # 延遲守恆
            _set_delay(merged, _delay(a))
            ns = Slot(slots[i].orig_indices[0], merged)
            ns.orig_indices = slots[i].orig_indices + slots[i + 1].orig_indices
            ns.rules = slots[i].rules + slots[i + 1].rules + ["fold_wait"]
            ns.is_barrier = slots[i].is_barrier              # P0-4：錨定/控制流旗標隨首步繼承
            ns.barrier_gototarget = slots[i].barrier_gototarget
            ns.barrier_control = slots[i].barrier_control
            slots[i] = ns
            slots.pop(i + 1)
            hits["fold_wait"] = hits.get("fold_wait", 0) + 1
        else:
            i += 1


def _idempotent_whitelist(a: dict) -> bool:
    """R5 白名單：僅 window_action(focus) 與靜態 set_var(set)。"""
    if a.get("type") == "window_action" and a.get("mode") == "focus":
        return True
    if (a.get("type") == "set_var" and a.get("mode") == "set"
            and "{{_clipboard}}" not in str(a.get("value", ""))):
        return True
    return False


def _same_ignoring_label_delay(a: dict, b: dict) -> bool:
    """忽略 label 與 delay_ms 後逐鍵相等。"""
    ka = {k: v for k, v in a.items() if k not in ("label", "delay_ms")}
    kb = {k: v for k, v in b.items() if k not in ("label", "delay_ms")}
    return json.dumps(ka, ensure_ascii=False, sort_keys=True) == json.dumps(kb, ensure_ascii=False, sort_keys=True)


def rule_dedup_idempotent(slots: list[Slot], cfg: dict, hits: dict) -> None:
    i = 0
    while i < len(slots) - 1:
        a, b = slots[i].action, slots[i + 1].action
        if (adjacent_ok(slots, i)
                and _idempotent_whitelist(a)
                and a.get("enabled") == b.get("enabled")
                and _same_ignoring_label_delay(a, b)):
            # 保留首步；被移除步的 delay_ms 加到下一步（若無下一步則累加於保留步）
            delay = _delay(b)
            if i + 2 < len(slots):
                _set_delay(slots[i + 2].action, _delay(slots[i + 2].action) + delay)
            else:
                _set_delay(a, _delay(a) + delay)
            slots[i].orig_indices = slots[i].orig_indices + slots[i + 1].orig_indices
            slots[i].rules = slots[i].rules + slots[i + 1].rules + ["dedup_idempotent"]
            slots.pop(i + 1)
            hits["dedup_idempotent"] = hits.get("dedup_idempotent", 0) + 1
        else:
            i += 1


RULE_FUNCS = {"drop_mouse_move": rule_drop_mouse_move,
              "merge_type_text": rule_merge_type_text,
              "merge_scroll": rule_merge_scroll,
              "fold_wait": rule_fold_wait,
              "dedup_idempotent": rule_dedup_idempotent}


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def optimize(actions: list[dict], disabled: set[str], cfg: dict) -> tuple[list[dict], dict]:
    """壓縮主流程。回 (新 actions, report)。"""
    hits: dict[str, int] = {}
    slots = build_slots(actions)
    orig = len(actions)

    for rule in RULE_ORDER:
        if rule in disabled:
            continue
        RULE_FUNCS[rule](slots, cfg, hits)

    # 重建 actions＋映射（每個原索引必落入恰好一槽：mapping 或 dropped）
    new_actions: list[dict] = []
    step_mapping: list[dict] = []
    dropped: list[dict] = []
    old_to_new: dict[int, int] = {}
    removed_orig: set[int] = set()

    # 被丟棄的原索引＝曾出現在多槽 orig_indices 中但不在最終動作者：
    # R1/R2/R3/R5 保留首步行動（其餘 orig 併入同槽）；R4 直接刪除。
    # 統一原則：槽內行動以「保留行動」為主，其他 orig_indices 視為 absorbed。
    for new_idx, s in enumerate(slots):
        new_actions.append(s.action)
        for oi in s.orig_indices:
            old_to_new[oi] = new_idx

    # 標記被刪除者：R4/R5 的被移除行動已不在 slots（R4 pop 掉、R5 併入首步但 orig_indices 保留）
    # → 對每槽：orig_indices 中僅「代表行動」真正輸出；其餘為 absorbed（非 dropped）。
    # R4 刪除的槽整個消失 → orig 不在 old_to_new → dropped。
    for new_idx, s in enumerate(slots):
        rules_applied = sorted(set(s.rules))
        first, last = s.orig_indices[0], s.orig_indices[-1]
        step_mapping.append({
            "new_index": new_idx, "new_step": new_idx + 1,
            "orig_indices": list(s.orig_indices),
            "orig_range": f"#{first + 1}-{last + 1}" if len(s.orig_indices) > 1 else f"#{first + 1}",
            "action_type": s.action.get("type"),
            "rules_applied": rules_applied,
        })

    # dropped：原索引不出現在 any slot
    covered = set(old_to_new.keys())
    for oi in range(orig):
        if oi not in covered:
            dropped.append({"orig_index": oi, "orig_step": oi + 1,
                            "reason_rule": "drop_mouse_move",
                            "absorbed_into": None})

    # goto_step 重算（old_index → new_index；無法唯一映射則回退原值並記錄 barrier）
    barriers_respected: list[str] = []
    for new_idx, a in enumerate(new_actions):
        for key in ("goto_step", "else_goto_step"):
            t = a.get(key)
            if isinstance(t, int) and t in old_to_new:
                a[key] = old_to_new[t]
            elif isinstance(t, int):
                barriers_respected.append(f"goto_step 目標 #{t + 1} 已被移除，保留原值待人工確認")

    removed = orig - len(new_actions)
    report = {
        "orig_step_count": orig,
        "opt_step_count": len(new_actions),
        "removed_steps": removed,
        "compression_ratio": round((orig - len(new_actions)) / orig, 4) if orig else 0.0,
        "rule_hits": hits,
        "barriers_respected": barriers_respected,
        "step_mapping": step_mapping,
        "dropped_steps": dropped,
    }
    return new_actions, report


def optimize_workflow(wf: dict, disabled: set[str], cfg: dict) -> tuple[dict, dict]:
    """對整份工作流做壓縮；回 (優化後工作流, report)。"""
    actions = wf.get("actions", [])
    new_actions, report = optimize(actions, disabled, cfg)
    out = copy.deepcopy(wf)
    out["actions"] = new_actions
    out["action_count"] = len(new_actions)
    return out, report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="0-tokens 工作流純規則壓縮器（Stage 1，零誤傷優先）")
    ap.add_argument("input", help="工作流 JSON 路徑")
    ap.add_argument("--out", default=None, help="輸出路徑（預設 <原名>.opt.json）")
    ap.add_argument("--report", default=None, help="報告路徑（預設 <原名>.opt.report.json）")
    ap.add_argument("--disable", action="append", default=[], metavar="RULE",
                    choices=RULE_ORDER, help="停用某規則（可重複）")
    ap.add_argument("--dry-run", action="store_true", help="只產報告不寫 .opt.json")
    ap.add_argument("--format", choices=["json", "md"], default="json", help="報告格式")
    ap.add_argument("--max-type-gap-ms", type=int, default=DEFAULTS["max_type_gap_ms"])
    ap.add_argument("--max-scroll-gap-ms", type=int, default=DEFAULTS["max_scroll_gap_ms"])
    ap.add_argument("--scroll-coord-tolerance", type=float, default=DEFAULTS["scroll_coord_tolerance"])
    return ap


def report_markdown(src: str, report: dict) -> str:
    lines = [f"# 壓縮報告：{os.path.basename(src)}",
             f"- 原步驟：{report['orig_step_count']} → 優化後：{report['opt_step_count']}"
             f"（壓縮率 {report['compression_ratio']:.2%}）",
             f"- 規則命中：{json.dumps(report['rule_hits'], ensure_ascii=False)}"]
    if report["barriers_respected"]:
        lines.append(f"- Barrier 保護：{len(report['barriers_respected'])} 項")
    lines.append("")
    lines.append("| 新步驟 | 原步驟 | 類型 | 規則 |")
    lines.append("|---|---|---|---|")
    for m in report["step_mapping"]:
        lines.append(f"| #{m['new_step']} | {m['orig_range']} | {m['action_type']} |"
                     f" {','.join(m['rules_applied']) or '-'} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    src = args.input
    if not os.path.isfile(src):
        print(json.dumps({"ok": False, "error": f"找不到輸入檔：{src}"}, ensure_ascii=False))
        return 2
    with open(src, "r", encoding="utf-8") as f:
        wf = json.load(f)
    cfg = dict(DEFAULTS)
    cfg["max_type_gap_ms"] = args.max_type_gap_ms
    cfg["max_scroll_gap_ms"] = args.max_scroll_gap_ms
    cfg["scroll_coord_tolerance"] = args.scroll_coord_tolerance

    out_wf, report = optimize_workflow(wf, set(args.disable), cfg)
    report.update({"source_file": os.path.abspath(src),
                   "source_sha256": sha256_file(src),
                   "rules_enabled": [r for r in RULE_ORDER if r not in args.disable],
                   "rules_disabled": list(args.disable),
                   "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})

    base, _ = os.path.splitext(src)
    out_path = args.out or f"{base}.opt.json"
    report_path = args.report or f"{base}.opt.report.json"
    if not args.dry_run:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out_wf, f, ensure_ascii=False, indent=1)
    if args.format == "md":
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(report_markdown(src, report))
    else:
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps({"ok": True, "orig": report["orig_step_count"],
                      "opt": report["opt_step_count"],
                      "compression_ratio": report["compression_ratio"],
                      "out": out_path if not args.dry_run else None,
                      "report": report_path}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
