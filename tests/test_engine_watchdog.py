# -*- coding: utf-8 -*-
"""engine_watchdog 單元測試（注入式假體，WSL 可跑；Windows 實機演練另行執行）。"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import engine_watchdog as ew  # noqa: E402
import pytest  # noqa: E402


# ---------------------------------------------------------------------------
# 假體
# ---------------------------------------------------------------------------
class FakeHttp:
    """腳本化探針：按 URL 關鍵字依序回應。"""

    def __init__(self) -> None:
        self.script: dict[str, list[tuple[int, dict | None]]] = {}
        self.calls: list[str] = []

    def queue(self, keyword: str, responses: list[tuple[int, dict | None]]) -> None:
        self.script[keyword] = list(responses)

    def get_json(self, url: str, timeout: float) -> tuple[int, dict | None]:
        self.calls.append(url)
        for kw, resp in self.script.items():
            if kw in url:
                if resp:
                    return resp.pop(0)
                return 0, None
        return 0, None


class FakeOps:
    def __init__(self, procs: list[ew.ProcessInfo], port_owner: int | None = None) -> None:
        self.procs = list(procs)
        self._port_owner = port_owner
        self.killed: list[int] = []
        self.launched: list[list[str]] = []
        self.locked = False
        self.lock_available = True

    def list_engine_processes(self) -> list[ew.ProcessInfo]:
        return list(self.procs)

    def port_owner_pid(self, port: int) -> int | None:
        return self._port_owner

    def wait_port_free(self, port: int, timeout: float) -> bool:
        self._port_owner = None
        return True

    def kill_tree(self, pid: int) -> bool:
        self.killed.append(pid)
        self.procs = [p for p in self.procs if p.pid != pid]
        return True

    def launch_detached(self, cmd: list[str], cwd: str) -> int:
        self.launched.append(cmd)
        return 99999

    def acquire_lock(self, lock_path: str) -> bool:
        if not self.lock_available:
            return False
        self.locked = True
        return True

    def release_lock(self) -> None:
        self.locked = False


def make_args(tmp_path, **over):
    d = dict(exe=os.path.join(str(tmp_path), "0-Tokens.exe"),
             host="0.0.0.0", probe_host="127.0.0.1", port=8791,
             daemon=False, once=True, interval=60.0, fail_threshold=2,
             http_timeout=0.1, revive_wait_sec=2.5, cooldown_sec=30.0,
             max_revives_per_hour=5, confirm_retry_sec=0.0, reset_circuit=False,
             state_file=str(tmp_path / "watchdog_state.json"),
             telemetry_file=str(tmp_path / "engine_watchdog_telemetry.jsonl"),
             lock_file=str(tmp_path / "watchdog.lock"),
             allow_non_windows=True)
    d.update(over)
    # 建立假 exe 檔（resolve_exe 需要 os.path.isfile 通過）
    os.makedirs(os.path.dirname(d["exe"]), exist_ok=True)
    if not os.path.exists(d["exe"]):
        with open(d["exe"], "wb") as f:
            f.write(b"MZ-fake-engine")
    return argparse_ns(d)


def argparse_ns(d: dict):
    class NS:
        def __getitem__(self, k):
            return getattr(self, k)
    ns = NS()
    for k, v in d.items():
        setattr(ns, k, v)
    return ns


def studio(pid=100, port=8791, creation="2026-12-23T10:00:00"):
    return ew.ProcessInfo(pid=pid, name="0-Tokens.exe",
                          exe_path="",  # 空路徑 → path_ok 寬鬆分支（exe 對齊由 Windows 實機測試覆蓋）
                          cmdline=f"0-Tokens.exe --host 0.0.0.0 --port {port} --no-browser",
                          creation_date=creation)


def mcp(pid=200):
    return ew.ProcessInfo(pid=pid, name="0-Tokens.exe",
                          exe_path="",
                          cmdline="0-Tokens.exe --mcp", creation_date="2026-12-23T09:00:00")


OK_BODY = {"running": False, "state": "saved", "session_id": "s1", "action_count": 3}


def healthy_http():
    h = FakeHttp()
    h.queue("record/status", [(200, OK_BODY)])
    h.queue("replay/status", [(200, {"running": False, "logs": ["[INFO] 重播完成", "私密prompt=abc"]})])
    return h


def dead_http(replay_running=False):
    h = FakeHttp()
    h.queue("record/status", [(0, None)])
    h.queue("replay/status", [(200, {"running": replay_running})] if replay_running else [(0, None)])
    return h


# ---------------------------------------------------------------------------
# 測試
# ---------------------------------------------------------------------------
def test_01_classify_keeps_mcp_replay_and_fails_closed(tmp_path):
    procs = [studio(100), mcp(200), mcp(201),
             ew.ProcessInfo(pid=300, name="0-Tokens.exe", cmdline="")]  # 空命令列
    targets, protected, uninspectable = ew.classify_processes(procs, 8791, "C:\\x\\0-Tokens.exe")
    assert [t.pid for t in targets] == [100]
    assert protected == [200, 201]
    assert uninspectable == [300]


def test_02_port_conflict_no_kill(tmp_path):
    ops = FakeOps([studio(100), mcp(200)], port_owner=555)  # 非引擎行程佔 port
    http = dead_http()
    code, result = ew.run_once(make_args(tmp_path, fail_threshold=1), ops, http)
    assert code == ew.EX_FAIL and result["status"] == "port_conflict"
    assert ops.killed == []  # 不殺無關行程
    lines = open(make_args(tmp_path)["telemetry_file"], encoding="utf-8").read().splitlines()
    assert any(json.loads(l)["event"] == "engine_port_conflict" for l in lines)


def test_03_two_failures_across_once_calls_trigger_revive(tmp_path):
    ops = FakeOps([studio(100), mcp(200)])
    # 第 1 次 --once：probe_failed（未達閾值）
    code1, r1 = ew.run_once(make_args(tmp_path), ops, dead_http())
    assert code1 == ew.EX_OK and r1["status"] == "probe_failed"
    assert r1["consecutive_failures"] == 1
    assert ops.killed == []
    # 第 2 次 --once：達閾值 → 復活（探針先死兩次、revive 驗證回 200）
    http2 = dead_http()
    http2.queue("record/status", [(200, OK_BODY)])  # revive 驗證用（queue 順序：先 replay 後 record）
    http2.script["replay/status"] = [(0, None)]     # revive 前的次探針
    # queue 順序：probe record(0) → probe replay(0) → probe_failed → revive 輪詢 record(200)
    http2.script["record/status"] = [(0, None), (200, OK_BODY)]
    code2, r2 = ew.run_once(make_args(tmp_path), ops, http2)
    assert code2 == ew.EX_REVIVED and r2["status"] == "revived"
    assert ops.killed == [100] and ops.launched
    assert r2["mcp_intact"] is True
    tl = [json.loads(l) for l in open(make_args(tmp_path)["telemetry_file"], encoding="utf-8")]
    assert [e["event"] for e in tl] == ["engine_death", "engine_revived"]
    for e in tl:
        assert all(k in e for k in ("ts", "event", "port", "pid_before", "uptime_sec",
                                    "mcp_pids_before", "mcp_pids_after", "mcp_intact", "detail"))


def test_04_degraded_busy_no_failure_count(tmp_path):
    ops = FakeOps([studio(100), mcp(200)])
    http = FakeHttp()
    http.queue("record/status", [(0, None)])
    http.queue("replay/status", [(200, {"running": True})])  # 重播中
    code, r = ew.run_once(make_args(tmp_path), ops, http)
    assert code == ew.EX_OK and r["status"] == "degraded_busy"
    assert ops.killed == []
    state = json.load(open(make_args(tmp_path)["state_file"], encoding="utf-8"))
    assert state["consecutive_failures"] == 0  # 不累計


def test_05_circuit_breaker_and_reset(tmp_path):
    a = make_args(tmp_path, max_revives_per_hour=2, fail_threshold=1)
    ops = FakeOps([studio(100), mcp(200)])
    state = ew.load_state(a["state_file"])
    state.revive_timestamps_1h = [ __import__("time").time() - 90, __import__("time").time() - 80]  # 老於冷卻、落在 1h 窗內
    ew.save_state(a["state_file"], state)
    http = dead_http()
    http.queue("record/status", [(200, OK_BODY)])
    http.script["replay/status"] = [(0, None)]
    http.script["record/status"] = [(0, None), (0, None), (200, OK_BODY)]
    code, r = ew.run_once(a, ops, http)
    assert code == ew.EX_CIRCUIT and r["status"] == "circuit_open"
    assert ops.launched == []  # 熔斷不啟動
    # reset
    ew_run_reset(a["state_file"])


def ew_run_reset(state_file):
    st = ew.load_state(state_file)
    st.circuit_open = False
    st.revive_timestamps_1h = []
    ew.save_state(state_file, st)
    assert ew.load_state(state_file).circuit_open is False


def test_06_lock_skips(tmp_path):
    a = make_args(tmp_path)
    ops = FakeOps([studio(100)], )
    ops.lock_available = False  # 模擬已被佔用
    code, r = ew.run_once(a, ops, healthy_http())
    assert code == ew.EX_OK and r["status"] == "skipped_locked"


def test_07_telemetry_is_separate_file_and_append_only(tmp_path):
    a = make_args(tmp_path)
    ops = FakeOps([studio(100), mcp(200)])
    # 預寫一行舊遙測
    with open(a["telemetry_file"], "w", encoding="utf-8") as f:
        f.write('{"old": true}\n')
    code, _ = ew.run_once(a, ops, dead_http())
    code2, _ = ew.run_once(a, ops, dead_http())
    lines = open(a["telemetry_file"], encoding="utf-8").read().splitlines()
    assert json.loads(lines[0]) == {"old": True}  # append-only 未破壞
    assert len(lines) == 3
    assert not os.path.exists(os.path.join(os.path.dirname(a["telemetry_file"]), "telemetry.jsonl"))


def test_08_pid_reuse_protected(tmp_path):
    ops = FakeOps([studio(100, creation="2026-12-23T10:00:00"), mcp(200)])
    # 終止前二次核驗：fresh 查詢回 CreationDate 不同 → 視為 PID 復用 → 跳過
    class ReuseOps(FakeOps):
        """模擬 PID 復用：第一次列舉回原始 CreationDate，之後回「復用後新行程」的日期。"""

        def __init__(self, procs):
            super().__init__(procs)
            self._calls = 0

        def list_engine_processes(self):
            self._calls += 1
            base = super().list_engine_processes()
            if self._calls <= 3:
                return base  # death 盤點（2 次）＋目標建立（1 次）：原始；複查（第 4 次）起已復用
            out = []
            for p in base:
                q = ew.ProcessInfo(**{**p.__dict__})
                if q.pid == 100:
                    q.creation_date = "2026-12-23T23:59:00"  # 復用後新行程
                out.append(q)
            return out
    reuse_ops = ReuseOps([studio(100), mcp(200)])
    code, r = ew.run_once(make_args(tmp_path, fail_threshold=1), reuse_ops, dead_http())
    assert reuse_ops.killed == [] and reuse_ops.launched == []  # F-2：PID 復用 → 不殺不啟動
    assert r["status"] == "revive_failed"


def test_09_cooldown_blocks_second_revive(tmp_path):
    a = make_args(tmp_path, cooldown_sec=30.0, fail_threshold=1)
    ops = FakeOps([studio(100), mcp(200)])
    http = dead_http()
    http.queue("record/status", [(200, OK_BODY)])
    http.script["replay/status"] = [(0, None)]
    http.script["record/status"] = [(0, None), (0, None), (200, OK_BODY)]
    code1, r1 = ew.run_once(a, ops, http)  # revived
    assert code1 == ew.EX_REVIVED
    # 立刻再死一次 → cooldown_active
    ops.procs = [studio(101), mcp(200)]
    http2 = dead_http()
    http2.queue("record/status", [(200, OK_BODY)])
    http2.script["replay/status"] = [(0, None)]
    http2.script["record/status"] = [(0, None), (0, None), (200, OK_BODY)]
    code2, r2 = ew.run_once(a, ops, http2)
    assert code2 == ew.EX_OK and r2["status"] == "cooldown_active"


def test_10_resolve_exe_order(tmp_path, monkeypatch):
    fake_exe = tmp_path / "engine.exe"
    fake_exe.write_bytes(b"x")
    monkeypatch.setenv("ZERO_TOKENS_EXE", str(fake_exe))
    assert ew.resolve_exe(argparse_ns({"exe": None})) == str(fake_exe)
    monkeypatch.delenv("ZERO_TOKENS_EXE")
    monkeypatch.setattr(ew, "DEFAULT_EXE", str(fake_exe))
    assert ew.resolve_exe(argparse_ns({"exe": None})) == str(fake_exe)
    monkeypatch.setattr(ew, "DEFAULT_EXE", str(tmp_path / "none.exe"))
    assert ew.resolve_exe(argparse_ns({"exe": None})) == ""


def test_11_sanitize_logs_masks_prompt_body():
    logs = ["[STEP] #3 click 複製鈕", "我的私密提示詞機密內容完全不該出現" + "x" * 200, "[INFO] 完成"]
    out = ew.sanitize_logs(logs)
    assert out[0].startswith("[STEP]")
    assert "私密" not in out[1]  # 無前綴 → 只留末 120 字且截斷
    assert out[2] == "[INFO] 完成"


def test_12_healthy_path_resets_and_snapshots(tmp_path):
    a = make_args(tmp_path)
    ops = FakeOps([studio(100), mcp(200)])
    code, r = ew.run_once(a, ops, healthy_http())
    assert code == ew.EX_OK and r["status"] == "healthy"
    state = json.load(open(a["state_file"], encoding="utf-8"))
    assert state["consecutive_failures"] == 0
    assert state["last_healthy_snapshot"]["replay_running"] is False
    assert state["last_healthy_snapshot"]["replay_last_logs"][0].startswith("[INFO]")
