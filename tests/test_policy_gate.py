"""W1 Day 4：scripts/policy_gate.py 單元測試。"""

from __future__ import annotations

import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import action_verifier as av  # noqa: E402
import policy_gate as pg  # noqa: E402


def _make_ver(status: str, action_id: str = "act_1") -> av.VerificationResult:
    return av.VerificationResult(
        action_id=action_id,
        target={"name": "OK", "role": "Button"},
        predicted_point=None,
        status=status,  # type: ignore[arg-type]
        actual_element=None,
        matched=(status == av.STATUS_VERIFIED),
        confidence=1.0 if status == av.STATUS_VERIFIED else 0.0,
        reason=f"status={status}",
        method="target",
        ts="2026-12-23T11:00:00Z",
    )


def test_read_write_destructive_policy_matrix(tmp_path: Path) -> None:
    """read 驗證過自動放行；write 放行並寫審計；destructive 無 Token 必須擋下。"""
    audit_file = tmp_path / "policy_audit.jsonl"
    gate = pg.PolicyGate(audit_log_path=audit_file)

    # 1. read + verified → 自動放行
    d_read = gate.evaluate(
        action_id="act_read",
        action={"type": "hover", "label": "預覽選單"},
        verification=_make_ver(av.STATUS_VERIFIED, "act_read"),
    )
    assert d_read.allowed is True
    assert d_read.decision == "allow"
    assert d_read.handoff_required is False

    # 2. write + verified → 放行並記錄審計
    d_write = gate.evaluate(
        action_id="act_write",
        action={"type": "type_text", "text": "hello"},
        verification=_make_ver(av.STATUS_VERIFIED, "act_write"),
        workflow="Gemini 查詢",
        step_idx=2,
    )
    assert d_write.allowed is True
    assert d_write.decision == "allow_with_audit"
    assert d_write.audit_required is True
    assert audit_file.is_file()
    rows = [json.loads(ln) for ln in audit_file.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["action_id"] == "act_write"

    # 3. destructive + verified 但無 Approval Token → 阻斷並要求人工核准
    d_dest = gate.evaluate(
        action_id="act_delete",
        action={"type": "click", "label": "Delete Account 刪除帳號"},
        verification=_make_ver(av.STATUS_VERIFIED, "act_delete"),
    )
    assert d_dest.allowed is False
    assert d_dest.decision == "approval_required"
    assert d_dest.handoff_required is True


def test_approval_token_strictly_bound_to_action_id_and_single_use() -> None:
    """批准動作 A 的 Approval Token 絕不可拿去執行動作 B，且單次核銷後不得重放。"""
    gate = pg.PolicyGate()
    tok_a = gate.issue_approval("act_A", approver="glenhsu", reason="人工核准送出")

    # 1. 拿 A 的 Token 去執行 B → 必須拒絕
    d_cross = gate.evaluate(
        action_id="act_B",
        action={"type": "click", "label": "Submit Payment"},
        verification=_make_ver(av.STATUS_VERIFIED, "act_B"),
        approval_token=tok_a.token,
    )
    assert d_cross.allowed is False
    assert d_cross.decision == "denied_invalid_token"
    assert "act_A" in d_cross.reason and "act_B" in d_cross.reason

    # 2. 拿 A 的 Token 執行 A → 放行並核銷
    d_ok = gate.evaluate(
        action_id="act_A",
        action={"type": "click", "label": "Submit Order"},
        verification=_make_ver(av.STATUS_VERIFIED, "act_A"),
        approval_token=tok_a.token,
    )
    assert d_ok.allowed is True
    assert d_ok.decision == "allow_approved"

    # 3. 重放同一 Token → 必須拒絕
    d_replay = gate.evaluate(
        action_id="act_A",
        action={"type": "click", "label": "Submit Order"},
        verification=_make_ver(av.STATUS_VERIFIED, "act_A"),
        approval_token=tok_a.token,
    )
    assert d_replay.allowed is False
    assert d_replay.decision == "denied_invalid_token"


def test_rejected_and_uncertain_never_execute_and_force_handoff() -> None:
    """驗證狀態為 rejected 或 uncertain 時，即使給了 Approval Token 也絕不呼叫 executor。"""
    gate = pg.PolicyGate()
    called = False

    def _side_effect() -> str:
        nonlocal called
        called = True
        return "SHOULD_NOT_RUN"

    # uncertain + read → 阻斷，必須走 ai_handoff
    out_unc = gate.execute_guarded(
        action_id="act_unc",
        action={"type": "click", "label": "一般按鈕"},
        verification=_make_ver(av.STATUS_UNCERTAIN, "act_unc"),
        executor=_side_effect,
    )
    assert out_unc["executed"] is False
    assert out_unc["decision"]["handoff_required"] is True
    assert called is False

    # rejected + destructive + 合法 Token → 仍然阻斷（驗證優先於核准）
    tok = gate.issue_approval("act_rej")
    out_rej = gate.execute_guarded(
        action_id="act_rej",
        action={"type": "click", "label": "Delete All"},
        verification=_make_ver(av.STATUS_REJECTED, "act_rej"),
        approval_token=tok.token,
        executor=_side_effect,
    )
    assert out_rej["executed"] is False
    assert out_rej["decision"]["decision"] == "handoff_required"
    assert called is False
