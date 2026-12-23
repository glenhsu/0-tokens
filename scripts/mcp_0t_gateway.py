#!/usr/bin/env python3
"""0-tokens W1 Day 5：極簡 stdio JSON-RPC 2.0 MCP 閘道伺服器（6 工具，全部先過 PolicyGate）。

設計鐵律：
  1. 純 Python 3.10+ 標準函式庫 ＋ requests 實作 MCP stdio JSON-RPC 2.0（不引重依賴）
  2. MCP 只是 PolicyGate 後面的呼叫器：每個工具呼叫皆先經過 `policy_gate.PolicyGate.evaluate()`
  3. 嚴格維持「原工作流 JSON 零污染」；`recovery.propose` 只寫出候選提案檔，絕不自動執行或覆寫工作流
  4. Recovery 相關操作（`recovery.inspect`、`recovery.propose`）以 append-only 追加寫入 `telemetry.jsonl`

提供 6 個工具：
  - `workflow.check`    ：呼叫 coord_convert.check_workflow（=--check-workflow）
  - `workflow.run`      ：先過 --check-workflow 預檢與 PolicyGate，再呼叫引擎 POST /api/replay/start
  - `workflow.status`   ：查詢引擎 GET /api/replay/status
  - `workflow.stop`     ：過 PolicyGate 審計後呼叫引擎 POST /api/replay/stop
  - `recovery.inspect`  ：讀取最新 handoff_bundle 的 bundle.json 與 report.md，記 recovery_inspected
  - `recovery.propose`  ：產生候選修復提案檔（只提案不執行），記 recovery_proposed
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, TextIO
import uuid

import requests

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from action_verifier import (  # noqa: E402
    STATUS_REJECTED,
    STATUS_UNCERTAIN,
    STATUS_VERIFIED,
    VerificationResult,
)
from ai_handoff_rescue import (  # noqa: E402
    DEFAULT_ENGINE_URL,
    DEFAULT_TELEMETRY_PATH,
    append_telemetry,
    norm_to_logical,
    norm_to_physical,
)
from coord_convert import (  # noqa: E402
    DEFAULT_PROFILE_PATH,
    ProfileInput,
    check_workflow,
)
from handoff_bundle import DEFAULT_BUNDLE_BASE, infer_risk_level  # noqa: E402
from policy_gate import PolicyGate  # noqa: E402

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "0-tokens-w1-gateway", "version": "1.0.0"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_gate_verification(
    action_id: str,
    status: str,
    reason: str,
    *,
    method: str = "precondition",
    target_name: str | None = None,
    target_role: str | None = None,
) -> VerificationResult:
    """建立送交 PolicyGate 之標準 VerificationResult。"""
    return VerificationResult(
        action_id=action_id,
        target={"name": target_name, "role": target_role},
        predicted_point=None,
        status=status,  # type: ignore[arg-type]
        actual_element=None,
        matched=(status == STATUS_VERIFIED),
        confidence=1.0 if status == STATUS_VERIFIED else 0.0,
        reason=reason,
        method=method,
        ts=_utc_now_iso(),
    )


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "workflow.check",
        "description": "Preflight 檢查工作流 JSON 與固定 coord_profile.json 是否一致（同 coord_convert.py --check-workflow）。",
        "inputSchema": {
            "type": "object",
            "required": ["workflow_path"],
            "properties": {
                "workflow_path": {"type": "string", "description": "工作流 JSON 檔案路徑"},
                "profile_path": {"type": "string", "description": "選填：自訂 coord_profile.json 路徑"},
            },
        },
    },
    {
        "name": "workflow.run",
        "description": "經 Preflight 驗證與 PolicyGate 審查後呼叫引擎執行工作流；含 destructive 步驟須提供綁定 action_id 的 approval_token。",
        "inputSchema": {
            "type": "object",
            "required": ["workflow_path"],
            "properties": {
                "workflow_path": {"type": "string", "description": "工作流 JSON 檔案路徑"},
                "variables": {"type": "object", "description": "覆寫工作流變數（key-value）"},
                "action_id": {"type": "string", "description": "選填：動作唯一 ID（搭配 destructive approval_token 綁定）"},
                "approval_token": {"type": "string", "description": "選填：人工核准 Token（destructive 動作必填）"},
            },
        },
    },
    {
        "name": "workflow.status",
        "description": "查詢 0-tokens 引擎目前重播狀態（GET /api/replay/status）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "workflow.stop",
        "description": "經 PolicyGate 記錄後通知引擎停止目前重播（POST /api/replay/stop）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action_id": {"type": "string", "description": "選填：動作識別碼"},
            },
        },
    },
    {
        "name": "recovery.inspect",
        "description": "讀取最新（或指定）handoff_bundle 內之 bundle.json 與 report.md，並追加 recovery_inspected 遙測事件。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bundle_id": {"type": "string", "description": "選填：指定救護包目錄名；省略時讀最新一包"},
            },
        },
    },
    {
        "name": "recovery.propose",
        "description": "依救護包產出候選修復提案 JSON（嚴格只提案不執行、不修改原工作流 JSON），並追加 recovery_proposed 遙測事件。",
        "inputSchema": {
            "type": "object",
            "required": ["summary"],
            "properties": {
                "bundle_id": {"type": "string", "description": "選填：目標救護包目錄名；省略時取最新一包"},
                "summary": {"type": "string", "description": "候選調整摘要說明"},
                "suggested_changes": {"type": "object", "description": "選填：建議調整參數（如 similarity、timeout_sec、x_norm/y_norm）"},
                "x_norm": {"type": "number", "description": "選填：歸一化建議 X（0–1），自動預覽 logical/physical"},
                "y_norm": {"type": "number", "description": "選填：歸一化建議 Y（0–1），自動預覽 logical/physical"},
            },
        },
    },
]


class ZeroTokensMCPGateway:
    """位於 PolicyGate 之後的 0-tokens 6 工具 MCP 閘道。"""

    def __init__(
        self,
        *,
        engine_url: str = DEFAULT_ENGINE_URL,
        bundle_base_dir: str | Path = DEFAULT_BUNDLE_BASE,
        telemetry_path: str | Path = DEFAULT_TELEMETRY_PATH,
        profile: ProfileInput = None,
        policy_gate: PolicyGate | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.engine_url = engine_url.rstrip("/")
        self.bundle_base_dir = Path(bundle_base_dir)
        self.telemetry_path = Path(telemetry_path)
        self.profile = profile if profile is not None else DEFAULT_PROFILE_PATH
        self.policy_gate = policy_gate or PolicyGate()
        self.timeout = float(timeout)

    def _find_bundle_dir(self, bundle_id: str | None = None) -> Path | None:
        if not self.bundle_base_dir.is_dir():
            return None
        if bundle_id:
            cand = self.bundle_base_dir / bundle_id
            return cand if (cand / "bundle.json").is_file() else None
        candidates = [
            p
            for p in sorted(self.bundle_base_dir.iterdir(), key=lambda x: x.name, reverse=True)
            if p.is_dir() and (p / "bundle.json").is_file()
        ]
        return candidates[0] if candidates else None

    @staticmethod
    def _workflow_max_risk(workflow_path: Path) -> tuple[str, str]:
        """唯讀掃描工作流 JSON 推斷最高風險等級（read < write < destructive），預設至少 write。"""
        data = json.loads(workflow_path.read_text(encoding="utf-8"))
        wf_name = str(data.get("name") or workflow_path.stem)
        order = {"read": 0, "write": 1, "destructive": 2}
        highest = "write"
        for act in data.get("actions") or []:
            if isinstance(act, Mapping):
                lvl = infer_risk_level(act)
                if order[lvl] > order[highest]:
                    highest = lvl
        return wf_name, highest

    # ------------------------------------------------------------------
    # 6 個受 PolicyGate 保護之工具實作
    # ------------------------------------------------------------------

    def tool_workflow_check(self, args: Mapping[str, Any]) -> dict[str, Any]:
        wf_path = str(args.get("workflow_path") or "").strip()
        prof_path = args.get("profile_path") or self.profile
        aid = f"wf_check_{uuid.uuid4().hex[:8]}"

        v_status = STATUS_VERIFIED if wf_path and Path(wf_path).is_file() else STATUS_REJECTED
        ver = _make_gate_verification(
            aid,
            v_status,
            "工作流檔案存在" if v_status == STATUS_VERIFIED else f"找不到工作流檔案：{wf_path}",
            target_name=wf_path or None,
        )
        out = self.policy_gate.execute_guarded(
            action_id=aid,
            action={"type": "workflow_check", "label": wf_path},
            risk_level="read",
            verification=ver,
            executor=lambda: check_workflow(wf_path, profile=prof_path),
            workflow=wf_path or "unknown",
        )
        if not out["executed"]:
            return {"ok": False, "blocked": True, "policy": out["decision"]}
        return {"ok": out["result"]["ok"], "policy": out["decision"], "check": out["result"]}

    def tool_workflow_run(self, args: Mapping[str, Any]) -> dict[str, Any]:
        wf_path_str = str(args.get("workflow_path") or "").strip()
        variables = args.get("variables") if isinstance(args.get("variables"), Mapping) else {}
        aid = str(args.get("action_id") or f"wf_run_{uuid.uuid4().hex[:8]}")
        approval_token = args.get("approval_token")

        wf_path = Path(wf_path_str)
        if not wf_path_str or not wf_path.is_file():
            ver = _make_gate_verification(aid, STATUS_REJECTED, f"找不到工作流檔案：{wf_path_str}")
            dec = self.policy_gate.evaluate(
                action_id=aid,
                risk_level="write",
                verification=ver,
                workflow=wf_path_str or "unknown",
            )
            return {"ok": False, "blocked": True, "policy": dec.to_dict()}

        # 1. 強制先過 --check-workflow Preflight
        preflight = check_workflow(wf_path, profile=self.profile)
        wf_name, risk_level = self._workflow_max_risk(wf_path)
        if not preflight["ok"]:
            ver = _make_gate_verification(
                aid,
                STATUS_REJECTED,
                "Preflight 座標檢查未通過，禁止執行工作流",
                target_name=wf_name,
            )
            dec = self.policy_gate.evaluate(
                action_id=aid,
                risk_level=risk_level,
                verification=ver,
                approval_token=approval_token if isinstance(approval_token, str) else None,
                workflow=wf_name,
            )
            return {"ok": False, "blocked": True, "preflight": preflight, "policy": dec.to_dict()}

        # 2. Preflight 通過 → 送交 PolicyGate（write 需審計、destructive 需綁定 action_id 的 Token）
        ver_ok = _make_gate_verification(
            aid, STATUS_VERIFIED, "Preflight 座標預檢通過", target_name=wf_name
        )

        def _invoke_engine() -> dict[str, Any]:
            resp = requests.post(
                f"{self.engine_url}/api/replay/start",
                json={"saved": wf_path.name, "workflow_path": str(wf_path.resolve()), "variables": dict(variables)},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            return resp.json()

        out = self.policy_gate.execute_guarded(
            action_id=aid,
            action={"type": "workflow_run", "label": wf_name},
            risk_level=risk_level,
            verification=ver_ok,
            approval_token=approval_token if isinstance(approval_token, str) else None,
            executor=_invoke_engine,
            workflow=wf_name,
        )
        if not out["executed"]:
            return {"ok": False, "blocked": True, "preflight": preflight, "policy": out["decision"]}
        return {"ok": True, "preflight": preflight, "policy": out["decision"], "engine": out["result"]}

    def tool_workflow_status(self, _args: Mapping[str, Any]) -> dict[str, Any]:
        aid = f"wf_status_{uuid.uuid4().hex[:8]}"
        ver = _make_gate_verification(aid, STATUS_VERIFIED, "唯讀查詢引擎狀態", target_name="engine_status")

        def _query() -> dict[str, Any]:
            resp = requests.get(f"{self.engine_url}/api/replay/status", timeout=self.timeout)
            resp.raise_for_status()
            return resp.json()

        out = self.policy_gate.execute_guarded(
            action_id=aid,
            action={"type": "workflow_status"},
            risk_level="read",
            verification=ver,
            executor=_query,
            workflow="engine",
        )
        return {"ok": True, "policy": out["decision"], "status": out["result"]}

    def tool_workflow_stop(self, args: Mapping[str, Any]) -> dict[str, Any]:
        aid = str(args.get("action_id") or f"wf_stop_{uuid.uuid4().hex[:8]}")
        ver = _make_gate_verification(aid, STATUS_VERIFIED, "停止重播請求已驗證", target_name="engine_stop")

        def _stop() -> dict[str, Any]:
            resp = requests.post(f"{self.engine_url}/api/replay/stop", timeout=self.timeout)
            resp.raise_for_status()
            return resp.json()

        out = self.policy_gate.execute_guarded(
            action_id=aid,
            action={"type": "workflow_stop"},
            risk_level="write",
            verification=ver,
            executor=_stop,
            workflow="engine",
        )
        return {"ok": True, "policy": out["decision"], "engine": out["result"]}

    def tool_recovery_inspect(self, args: Mapping[str, Any]) -> dict[str, Any]:
        bundle_id = args.get("bundle_id")
        bdir = self._find_bundle_dir(str(bundle_id) if bundle_id else None)
        aid = f"rec_inspect_{uuid.uuid4().hex[:8]}"

        if bdir is None:
            ver = _make_gate_verification(aid, STATUS_REJECTED, "找不到可用的 handoff_bundle")
            dec = self.policy_gate.evaluate(action_id=aid, risk_level="read", verification=ver)
            return {"ok": False, "blocked": True, "policy": dec.to_dict(), "error": "尚無任何救護包"}

        ver = _make_gate_verification(aid, STATUS_VERIFIED, f"已定位救護包 {bdir.name}", target_name=bdir.name)

        def _read_bundle() -> dict[str, Any]:
            bundle = json.loads((bdir / "bundle.json").read_text(encoding="utf-8"))
            report_file = bdir / "report.md"
            report_md = report_file.read_text(encoding="utf-8") if report_file.is_file() else None
            append_telemetry(
                self.telemetry_path,
                {
                    "ts": _utc_now_iso(),
                    "event": "recovery_inspected",
                    "workflow": str(bundle.get("workflow") or "unknown"),
                    "step_idx": bundle.get("step_idx"),
                    "match_score": bundle.get("match_score"),
                    "risk_level": str(bundle.get("risk_level") or "read"),
                    "handoff_triggered": True,
                    "outcome": "inspected",
                    "notes": f"bundle={bdir.name}",
                },
            )
            return {"bundle_dir": str(bdir.resolve()), "bundle": bundle, "report_md": report_md}

        out = self.policy_gate.execute_guarded(
            action_id=aid,
            action={"type": "recovery_inspect"},
            risk_level="read",
            verification=ver,
            executor=_read_bundle,
            workflow=bdir.name,
        )
        return {"ok": True, "policy": out["decision"], **out["result"]}

    def tool_recovery_propose(self, args: Mapping[str, Any]) -> dict[str, Any]:
        """僅寫出候選提案檔（只提案、絕不自動執行、絕不改寫原工作流 JSON）。"""
        summary = str(args.get("summary") or "").strip()
        bundle_id = args.get("bundle_id")
        suggested_changes = (
            dict(args["suggested_changes"])
            if isinstance(args.get("suggested_changes"), Mapping)
            else {}
        )
        aid = f"rec_propose_{uuid.uuid4().hex[:8]}"

        if not summary:
            ver = _make_gate_verification(aid, STATUS_UNCERTAIN, "缺少提案摘要 summary")
            dec = self.policy_gate.evaluate(action_id=aid, risk_level="write", verification=ver)
            return {"ok": False, "blocked": True, "policy": dec.to_dict(), "error": "summary 為必填"}

        bdir = self._find_bundle_dir(str(bundle_id) if bundle_id else None)
        bundle: dict[str, Any] = {}
        if bdir is not None:
            bundle = json.loads((bdir / "bundle.json").read_text(encoding="utf-8"))

        wf_name = str(bundle.get("workflow") or "unknown_workflow")
        bundle_risk = str(bundle.get("risk_level") or "read")
        ver = _make_gate_verification(
            aid, STATUS_VERIFIED, "候選提案僅寫出提案檔，不修改原工作流亦不執行", target_name=wf_name
        )

        # 若附帶歸一化建議座標，透過 coord_convert 換算預覽
        coord_preview: dict[str, Any] | None = None
        if isinstance(args.get("x_norm"), (int, float)) and isinstance(args.get("y_norm"), (int, float)):
            xn, yn = float(args["x_norm"]), float(args["y_norm"])
            lx, ly = norm_to_logical(xn, yn, profile=self.profile)
            px, py = norm_to_physical(xn, yn, profile=self.profile)
            coord_preview = {
                "x_norm": xn,
                "y_norm": yn,
                "logical": [lx, ly],
                "physical": [px, py],
            }

        def _write_proposal_only() -> dict[str, Any]:
            proposal_id = f"prop_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:6]}"
            proposals_dir = (bdir / "proposals") if bdir is not None else (self.bundle_base_dir / "proposals")
            proposals_dir.mkdir(parents=True, exist_ok=True)
            proposal_path = proposals_dir / f"{proposal_id}.json"

            proposal_doc = {
                "proposal_id": proposal_id,
                "ts": _utc_now_iso(),
                "mode": "proposal_only",
                "executed": False,
                "workflow_modified": False,
                "workflow": wf_name,
                "bundle_id": bdir.name if bdir is not None else None,
                "step_idx": bundle.get("step_idx"),
                "bundle_risk_level": bundle_risk,
                "manual_only": bundle_risk == "destructive",
                "summary": summary,
                "suggested_changes": suggested_changes,
                "coordinate_preview": coord_preview,
            }
            proposal_path.write_text(
                json.dumps(proposal_doc, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            append_telemetry(
                self.telemetry_path,
                {
                    "ts": _utc_now_iso(),
                    "event": "recovery_proposed",
                    "workflow": wf_name,
                    "step_idx": bundle.get("step_idx"),
                    "match_score": bundle.get("match_score"),
                    "risk_level": bundle_risk if bundle_risk in ("read", "write", "destructive") else "write",
                    "handoff_triggered": True,
                    "outcome": "proposal_written_not_executed",
                    "notes": f"proposal={proposal_id}; summary={summary[:80]}",
                },
            )
            return {"proposal_path": str(proposal_path.resolve()), "proposal": proposal_doc}

        # 寫出提案本身為唯讀原工作流的 write 審計動作（絕不執行工作流）
        out = self.policy_gate.execute_guarded(
            action_id=aid,
            action={"type": "recovery_propose", "label": summary},
            risk_level="write",
            verification=ver,
            executor=_write_proposal_only,
            workflow=wf_name,
            step_idx=bundle.get("step_idx"),
        )
        return {"ok": True, "executed_workflow": False, "policy": out["decision"], **out["result"]}

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """依工具名稱分派至對應處理函式。"""
        args = arguments or {}
        dispatch = {
            "workflow.check": self.tool_workflow_check,
            "workflow.run": self.tool_workflow_run,
            "workflow.status": self.tool_workflow_status,
            "workflow.stop": self.tool_workflow_stop,
            "recovery.inspect": self.tool_recovery_inspect,
            "recovery.propose": self.tool_recovery_propose,
        }
        handler = dispatch.get(name)
        if handler is None:
            raise KeyError(f"未知的 MCP 工具：{name!r}")
        return handler(args)

    # ------------------------------------------------------------------
    # stdio JSON-RPC 2.0 協定處理
    # ------------------------------------------------------------------

    def handle_jsonrpc(self, msg: Mapping[str, Any]) -> dict[str, Any] | None:
        """處理單筆 JSON-RPC 2.0 請求，通知訊息回傳 None。"""
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), Mapping) else {}

        # Notification（無 id）不回傳內容
        if method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": SERVER_INFO,
                    },
                }

            if method == "ping":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}

            if method == "tools/list":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"tools": TOOL_DEFINITIONS},
                }

            if method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments") if isinstance(params.get("arguments"), Mapping) else {}
                res = self.call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}
                        ],
                        "isError": not bool(res.get("ok", False)),
                    },
                }

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except KeyError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
        """啟動 stdio 行式 JSON-RPC 2.0 MCP 迴圈。"""
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err, ensure_ascii=False) + "\n")
                out_stream.flush()
                continue
            reply = self.handle_jsonrpc(msg)
            if reply is not None:
                out_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
                out_stream.flush()
        return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="0-tokens W1 stdio JSON-RPC MCP 閘道（6 工具）")
    ap.add_argument("--engine", default=DEFAULT_ENGINE_URL, help="0-tokens 引擎 REST URL")
    ap.add_argument("--bundles", default=str(DEFAULT_BUNDLE_BASE), help="handoff_bundle 目錄")
    ap.add_argument("--telemetry", default=str(DEFAULT_TELEMETRY_PATH), help="telemetry.jsonl 路徑")
    ap.add_argument("--profile", default=None, help="coord_profile.json 路徑")
    args = ap.parse_args(argv)

    gw = ZeroTokensMCPGateway(
        engine_url=args.engine,
        bundle_base_dir=args.bundles,
        telemetry_path=args.telemetry,
        profile=args.profile,
    )
    return gw.serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
