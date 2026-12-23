"""W1 Day 5：scripts/mcp_0t_gateway.py（6 工具 stdio JSON-RPC MCP 閘道）與擴充遙測測試。"""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import handoff_bundle as hb  # noqa: E402
import mcp_0t_gateway as mcp  # noqa: E402


def _make_fake_png(path: Path) -> Path:
    row = b"\x20\x30\x40" * 64
    return hb.write_png_from_rows(path, 64, 64, 2, [row] * 64)


def test_mcp_stdio_initialize_and_tools_list_exposes_exact_six_tools(tmp_path: Path) -> None:
    """stdio JSON-RPC 2.0 應完成 initialize 握手並回報規格要求的 6 個工具。"""
    gw = mcp.ZeroTokensMCPGateway(
        bundle_base_dir=tmp_path / "bundles",
        telemetry_path=tmp_path / "telemetry.jsonl",
    )
    req_lines = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        ]
    ) + "\n"
    out_buf = io.StringIO()
    rc = gw.serve_stdio(stdin=io.StringIO(req_lines), stdout=out_buf)
    assert rc == 0

    replies = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
    assert len(replies) == 2
    assert replies[0]["id"] == 1
    assert replies[0]["result"]["serverInfo"]["name"] == "0-tokens-w1-gateway"

    tools = replies[1]["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == [
        "workflow.check",
        "workflow.run",
        "workflow.status",
        "workflow.stop",
        "recovery.inspect",
        "recovery.propose",
    ]


def test_mcp_workflow_tools_enforce_preflight_and_policy_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """workflow.check / run / status / stop 須全數經過 PolicyGate，且 destructive 須綁定 Token。"""
    calls: list[tuple[str, str]] = []

    class _FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    def _fake_get(url: str, timeout: float = 5.0) -> _FakeResp:
        calls.append(("GET", url))
        return _FakeResp({"running": False, "last_error": None, "logs": []})

    def _fake_post(url: str, json: dict[str, Any] | None = None, timeout: float = 5.0) -> _FakeResp:
        calls.append(("POST", url))
        return _FakeResp({"ok": True, "started": url.endswith("/start"), "stopped": url.endswith("/stop")})

    monkeypatch.setattr(mcp.requests, "get", _fake_get)
    monkeypatch.setattr(mcp.requests, "post", _fake_post)

    # 1. DPI 不符的工作流 → workflow.run 必須被 Preflight + PolicyGate 攔截（不呼叫引擎）
    bad_wf = tmp_path / "bad_dpi.json"
    bad_wf.write_text(
        json.dumps({"version": 2, "name": "BadDPI", "coord_space": "logical", "dpi_scale": 1.25, "actions": []}),
        encoding="utf-8",
    )
    gw = mcp.ZeroTokensMCPGateway(
        bundle_base_dir=tmp_path / "bundles",
        telemetry_path=tmp_path / "telemetry.jsonl",
    )

    chk_bad = gw.call_tool("workflow.check", {"workflow_path": str(bad_wf)})
    assert chk_bad["ok"] is False

    run_bad = gw.call_tool("workflow.run", {"workflow_path": str(bad_wf)})
    assert run_bad["ok"] is False
    assert run_bad["blocked"] is True
    assert len(calls) == 0

    # 2. 含 destructive 動作且 DPI 正確的工作流 → 無 Token 被擋，補上綁定 action_id 的 Token 才放行
    dest_wf = tmp_path / "submit_wf.json"
    dest_raw = json.dumps(
        {
            "version": 2,
            "name": "Submit WF",
            "coord_space": "logical",
            "dpi_scale": 2.0,
            "actions": [{"type": "click", "label": "Submit Order 送出訂單", "x": 960, "y": 540}],
        },
        ensure_ascii=False,
    )
    dest_wf.write_text(dest_raw, encoding="utf-8")

    run_no_tok = gw.call_tool("workflow.run", {"workflow_path": str(dest_wf), "action_id": "run_sub_1"})
    assert run_no_tok["ok"] is False
    assert run_no_tok["policy"]["decision"] == "approval_required"
    assert len(calls) == 0

    # 核發綁定 run_sub_1 的 Token → 放行
    tok = gw.policy_gate.issue_approval("run_sub_1", approver="human")
    run_ok = gw.call_tool(
        "workflow.run",
        {"workflow_path": str(dest_wf), "action_id": "run_sub_1", "approval_token": tok.token},
    )
    assert run_ok["ok"] is True
    assert calls[-1] == ("POST", "http://127.0.0.1:8791/api/replay/start")

    # 3. status 與 stop 皆可透過 JSON-RPC tools/call 呼叫
    st_reply = gw.handle_jsonrpc(
        {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "workflow.status", "arguments": {}}}
    )
    assert st_reply is not None and st_reply["result"]["isError"] is False
    stop_res = gw.call_tool("workflow.stop", {})
    assert stop_res["ok"] is True
    assert calls[-1] == ("POST", "http://127.0.0.1:8791/api/replay/stop")

    # 原工作流 JSON 零污染
    assert dest_wf.read_text(encoding="utf-8") == dest_raw


def test_mcp_recovery_inspect_and_propose_only_writes_proposal_and_appends_telemetry(
    tmp_path: Path,
) -> None:
    """recovery.inspect 與 recovery.propose 應只讀/只提案不執行，並追加 recovery_* 事件至 telemetry.jsonl。"""
    bundles_dir = tmp_path / "handoff_bundle"
    tel_path = tmp_path / "telemetry.jsonl"
    wf_file = tmp_path / "orig_wf.json"
    wf_raw = json.dumps(
        {
            "version": 2,
            "name": "Gemini 查詢",
            "coord_space": "logical",
            "dpi_scale": 2.0,
            "actions": [{"type": "click", "label": "點擊輸入框", "x": 929, "y": 576}],
        },
        ensure_ascii=False,
    )
    wf_file.write_text(wf_raw, encoding="utf-8")

    shot = _make_fake_png(tmp_path / "last_error.png")
    bdir, _ = hb.build_handoff_bundle(
        workflow="Gemini 查詢",
        last_error_png=shot,
        out_base_dir=bundles_dir,
        workflow_file=wf_file,
        step_idx=0,
        match_score=0.63,
        last_error_msg="相似度偏低 0.63",
        failure_time=datetime(2026, 12, 23, 11, 0, 0, tzinfo=timezone.utc),
    )

    gw = mcp.ZeroTokensMCPGateway(bundle_base_dir=bundles_dir, telemetry_path=tel_path)

    # 1. recovery.inspect
    insp = gw.call_tool("recovery.inspect", {})
    assert insp["ok"] is True
    assert insp["bundle"]["workflow"] == "Gemini 查詢"
    assert Path(insp["bundle_dir"]) == bdir.resolve()

    # 2. recovery.propose（只寫候選提案檔，不執行、不改寫原工作流）
    prop = gw.call_tool(
        "recovery.propose",
        {
            "summary": "建議重剪輸入框模板並將 similarity 調降至 0.72",
            "suggested_changes": {"similarity": 0.72},
            "x_norm": 0.5,
            "y_norm": 0.5,
        },
    )
    assert prop["ok"] is True
    assert prop["executed_workflow"] is False
    assert prop["proposal"]["mode"] == "proposal_only"
    assert prop["proposal"]["executed"] is False
    assert prop["proposal"]["workflow_modified"] is False
    assert prop["proposal"]["coordinate_preview"]["logical"] == [960, 540]
    assert prop["proposal"]["coordinate_preview"]["physical"] == [1920, 1080]
    assert Path(prop["proposal_path"]).is_file()

    # 3. 驗證原工作流 JSON 零污染
    assert wf_file.read_text(encoding="utf-8") == wf_raw

    # 4. 驗證 telemetry.jsonl 追加了 recovery_inspected 與 recovery_proposed 且符合擴充 schema
    schema = json.loads((SCRIPTS_DIR / "telemetry_schema.json").read_text(encoding="utf-8"))
    allowed_events = set(schema["properties"]["event"]["enum"])
    rows = [json.loads(ln) for ln in tel_path.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows] == ["recovery_inspected", "recovery_proposed"]
    for r in rows:
        assert r["event"] in allowed_events
        assert set(r.keys()) == set(schema["required"])
