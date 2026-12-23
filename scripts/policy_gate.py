#!/usr/bin/env python3
"""0-tokens W1 Day 4：風險政策閘門（Policy Gate）與 action_id 綁定 Approval Token。

政策矩陣：
  - `read`        ：驗證通過（status == verified）即自動放行執行
  - `write`       ：驗證通過才放行，並強制寫入審計／遙測紀錄
  - `destructive` ：驗證通過後仍須持有綁定同一 `action_id` 之人工 Approval Token 方可放行

安全鐵律：
  1. Approval Token 透過 HMAC-SHA256 與 `action_id` 及一次性 nonce 嚴格綁定，
     核准動作 A 的 Token 絕不可拿去執行動作 B，且單次核銷不可重放。
  2. 任何驗證未通過（`rejected` 或 `uncertain`）皆強制回傳 `handoff_required=True`
     並導向 `ai_handoff`，絕不得默默執行或降級放行。
  3. ESC 緊急停止與真人滑鼠暫停屬底層引擎能力，已記錄於 `docs/third_party_evaluation.md`
     之引擎層 Backlog（ENG-BL-01 / ENG-BL-02），不於此層重複實作。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import sys
import time
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from action_verifier import (  # noqa: E402
    STATUS_REJECTED,
    STATUS_UNCERTAIN,
    STATUS_VERIFIED,
    VerificationResult,
)
from handoff_bundle import infer_risk_level  # noqa: E402


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ApprovalToken:
    """綁定單一 action_id 之人工作業核准憑證。"""

    token: str
    action_id: str
    approver: str
    issued_at: float
    expires_at: float
    nonce: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "action_id": self.action_id,
            "approver": self.approver,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "nonce": self.nonce,
            "reason": self.reason,
        }


class ApprovalTokenManager:
    """核發並驗證與 action_id 嚴格綁定之一次性 Approval Token。"""

    def __init__(self, secret_key: bytes | None = None) -> None:
        self._secret = secret_key if secret_key is not None else secrets.token_bytes(32)
        self._consumed_nonces: set[str] = set()

    def _sign(self, action_id: str, approver: str, expires_at: int, nonce: str) -> str:
        payload = f"{action_id}|{approver}|{expires_at}|{nonce}".encode("utf-8")
        return hmac.new(self._secret, payload, hashlib.sha256).hexdigest()

    def issue(
        self,
        action_id: str,
        *,
        approver: str = "human",
        ttl_sec: float = 300.0,
        reason: str = "",
        now_ts: float | None = None,
    ) -> ApprovalToken:
        """針對特定 action_id 核發有時效性之人工核准 Token。"""
        aid = action_id.strip()
        if not aid:
            raise ValueError("action_id 不可為空")
        if ttl_sec <= 0:
            raise ValueError("ttl_sec 必須大於 0")
        now = float(time.time() if now_ts is None else now_ts)
        exp = int(now + ttl_sec)
        nonce = secrets.token_hex(12)
        sig = self._sign(aid, approver, exp, nonce)
        token_str = f"v1.{aid}.{approver}.{exp}.{nonce}.{sig}"
        return ApprovalToken(
            token=token_str,
            action_id=aid,
            approver=approver,
            issued_at=now,
            expires_at=float(exp),
            nonce=nonce,
            reason=reason,
        )

    def verify(
        self,
        token_str: str | None,
        expected_action_id: str,
        *,
        consume: bool = True,
        now_ts: float | None = None,
    ) -> tuple[bool, str]:
        """驗證 Token 是否合法、未過期、未被重放，且嚴格綁定 expected_action_id。"""
        if not token_str or not isinstance(token_str, str):
            return False, "缺少人工 Approval Token"
        parts = token_str.split(".")
        if len(parts) != 6 or parts[0] != "v1":
            return False, "Approval Token 格式錯誤"

        _, tok_aid, approver, exp_str, nonce, sig = parts
        try:
            exp = int(exp_str)
        except ValueError:
            return False, "Approval Token 到期時間格式錯誤"

        # 嚴格綁定檢查：批准 A 動作的 Token 絕不可拿去執行 B
        if tok_aid != expected_action_id:
            return (
                False,
                f"Approval Token 綁定不符：Token 僅授權 {tok_aid!r}，不可用於 {expected_action_id!r}",
            )

        expected_sig = self._sign(tok_aid, approver, exp, nonce)
        if not hmac.compare_digest(sig, expected_sig):
            return False, "Approval Token 簽章驗證失敗"

        now = float(time.time() if now_ts is None else now_ts)
        if now > exp:
            return False, "Approval Token 已過期"

        if nonce in self._consumed_nonces:
            return False, "Approval Token 已被核銷，禁止重複使用"

        if consume:
            self._consumed_nonces.add(nonce)
        return True, f"已由 {approver} 核准動作 {expected_action_id}"


@dataclass(frozen=True)
class PolicyDecision:
    """政策閘門判定結果。"""

    action_id: str
    risk_level: str
    verification_status: str
    allowed: bool
    decision: str
    audit_required: bool
    handoff_required: bool
    reason: str
    ts: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "risk_level": self.risk_level,
            "verification_status": self.verification_status,
            "allowed": self.allowed,
            "decision": self.decision,
            "audit_required": self.audit_required,
            "handoff_required": self.handoff_required,
            "reason": self.reason,
            "ts": self.ts,
        }


class PolicyGate:
    """0-tokens W1 統一動作政策閘門（結合 VerificationResult、risk_level 與 Approval Token）。"""

    def __init__(
        self,
        token_manager: ApprovalTokenManager | None = None,
        *,
        audit_log_path: str | Path | None = None,
    ) -> None:
        self.tokens = token_manager or ApprovalTokenManager()
        self._audit_log_path = Path(audit_log_path) if audit_log_path is not None else None
        self.audit_records: list[dict[str, Any]] = []

    def issue_approval(
        self,
        action_id: str,
        *,
        approver: str = "human",
        ttl_sec: float = 300.0,
        reason: str = "",
    ) -> ApprovalToken:
        """核發綁定指定 action_id 的人工 Approval Token。"""
        return self.tokens.issue(action_id, approver=approver, ttl_sec=ttl_sec, reason=reason)

    def _record_audit(self, decision: PolicyDecision, workflow: str, step_idx: int | None) -> None:
        rec = {
            **decision.to_dict(),
            "workflow": workflow,
            "step_idx": step_idx,
        }
        self.audit_records.append(rec)
        if self._audit_log_path is not None:
            self._audit_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._audit_log_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")

    @staticmethod
    def _extract_verification_status(
        verification: VerificationResult | Mapping[str, Any] | None,
    ) -> str:
        if verification is None:
            return STATUS_UNCERTAIN
        if isinstance(verification, VerificationResult):
            return verification.status
        st = str(verification.get("status") or STATUS_UNCERTAIN)
        return st if st in (STATUS_VERIFIED, STATUS_REJECTED, STATUS_UNCERTAIN) else STATUS_UNCERTAIN

    def evaluate(
        self,
        *,
        action_id: str,
        action: Mapping[str, Any] | None = None,
        verification: VerificationResult | Mapping[str, Any] | None = None,
        risk_level: str | None = None,
        approval_token: str | None = None,
        workflow: str = "unknown",
        step_idx: int | None = None,
        consume_token: bool = True,
    ) -> PolicyDecision:
        """評估單一動作是否允許執行。

        規則優先順序：
          1. 驗證未通過（rejected / uncertain）→ 一律阻斷並要求進入 ai_handoff
          2. risk_level == read → 自動放行
          3. risk_level == write → 放行並記錄審計
          4. risk_level == destructive → 必驗綁定 action_id 之人工 Approval Token
        """
        aid = action_id.strip()
        if not aid:
            raise ValueError("action_id 不可為空")

        resolved_risk = risk_level or infer_risk_level(action)
        if resolved_risk not in ("read", "write", "destructive"):
            raise ValueError(f"不合法的 risk_level：{resolved_risk!r}")

        v_status = self._extract_verification_status(verification)
        ts = _utc_now_iso()

        # 第一道鐵律：rejected 或 uncertain 一律擋下，強制進 ai_handoff，絕不默默執行
        if v_status != STATUS_VERIFIED:
            dec = PolicyDecision(
                action_id=aid,
                risk_level=resolved_risk,
                verification_status=v_status,
                allowed=False,
                decision="handoff_required",
                audit_required=True,
                handoff_required=True,
                reason=f"動作驗證狀態為 {v_status}（非 verified），禁止自動執行並轉送 ai_handoff",
                ts=ts,
            )
            self._record_audit(dec, workflow, step_idx)
            return dec

        # 第二道：read 驗證通過即自動執行
        if resolved_risk == "read":
            return PolicyDecision(
                action_id=aid,
                risk_level="read",
                verification_status=v_status,
                allowed=True,
                decision="allow",
                audit_required=False,
                handoff_required=False,
                reason="read 動作已通過驗證，自動放行",
                ts=ts,
            )

        # 第三道：write 驗證通過且寫入審計紀錄
        if resolved_risk == "write":
            dec = PolicyDecision(
                action_id=aid,
                risk_level="write",
                verification_status=v_status,
                allowed=True,
                decision="allow_with_audit",
                audit_required=True,
                handoff_required=False,
                reason="write 動作已通過驗證並完成審計記錄，放行執行",
                ts=ts,
            )
            self._record_audit(dec, workflow, step_idx)
            return dec

        # 第四道：destructive 必須持有與 action_id 綁定之有效人工 Approval Token
        if not approval_token:
            dec = PolicyDecision(
                action_id=aid,
                risk_level="destructive",
                verification_status=v_status,
                allowed=False,
                decision="approval_required",
                audit_required=True,
                handoff_required=True,
                reason="destructive 動作必須取得綁定本 action_id 的人工 Approval Token，禁止自動執行",
                ts=ts,
            )
            self._record_audit(dec, workflow, step_idx)
            return dec

        ok, msg = self.tokens.verify(approval_token, aid, consume=consume_token)
        if not ok:
            dec = PolicyDecision(
                action_id=aid,
                risk_level="destructive",
                verification_status=v_status,
                allowed=False,
                decision="denied_invalid_token",
                audit_required=True,
                handoff_required=True,
                reason=f"destructive 動作核准失敗：{msg}",
                ts=ts,
            )
            self._record_audit(dec, workflow, step_idx)
            return dec

        dec = PolicyDecision(
            action_id=aid,
            risk_level="destructive",
            verification_status=v_status,
            allowed=True,
            decision="allow_approved",
            audit_required=True,
            handoff_required=False,
            reason=f"destructive 動作驗證通過且人工 Token 核驗成功（{msg}）",
            ts=ts,
        )
        self._record_audit(dec, workflow, step_idx)
        return dec

    def execute_guarded(
        self,
        *,
        action_id: str,
        action: Mapping[str, Any] | None,
        verification: VerificationResult | Mapping[str, Any] | None,
        executor: Callable[[], Any],
        risk_level: str | None = None,
        approval_token: str | None = None,
        workflow: str = "unknown",
        step_idx: int | None = None,
    ) -> dict[str, Any]:
        """先過政策閘門再決定是否呼叫 executor；未核准或未通過驗證時絕不呼叫 executor。"""
        dec = self.evaluate(
            action_id=action_id,
            action=action,
            verification=verification,
            risk_level=risk_level,
            approval_token=approval_token,
            workflow=workflow,
            step_idx=step_idx,
        )
        if not dec.allowed:
            return {"executed": False, "decision": dec.to_dict(), "result": None}
        return {"executed": True, "decision": dec.to_dict(), "result": executor()}
