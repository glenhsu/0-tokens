# -*- coding: utf-8 -*-
"""crash_probe 單元測試（≥12 案例，全離線注入；spec-phase2 §3 驗收）。"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import crash_probe as cp  # noqa: E402
import pytest  # noqa: E402

# ---------------------------------------------------------------------------
# 樣本 XML（語言無關：EventData 具名欄位）
# ---------------------------------------------------------------------------
XML_1000 = (
    '<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">'
    '<System><EventID>1000</EventID><EventRecordID>9001</EventRecordID>'
    '<TimeCreated SystemTime="2026-12-23T10:00:00.000Z"/>'
    '<Provider Name="Application Error"/></System><EventData>'
    "<Data Name='AppName'>0-Tokens.exe</Data><Data Name='AppVersion'>1.0.0.0</Data>"
    "<Data Name='ModuleName'>tcl86t.dll</Data><Data Name='ModuleVersion'>8.6.2.12</Data>"
    "<Data Name='ExceptionCode'>0x80000003</Data><Data Name='FaultingOffset'>0x00000000000f8bbd</Data>"
    "<Data Name='ProcessId'>0x1d3c</Data><Data Name='AppPath'>C:\\x\\0-Tokens.exe</Data>"
    "<Data Name='IntegratorReportId'>aaaa-bbbb</Data></EventData></Event>")

XML_1001 = (
    '<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">'
    '<System><EventID>1001</EventID><EventRecordID>9002</EventRecordID>'
    '<TimeCreated SystemTime="2026-12-23T10:00:05.000Z"/>'
    '<Provider Name="Windows Error Reporting"/></System><EventData>'
    "<Data Name='EventName'>APPCRASH</Data><Data Name='Bucket'>2197308031912109629</Data>"
    "<Data Name='HashedBucket'>abc123</Data><Data Name='P1'>0-Tokens.exe</Data>"
    "<Data Name='P4'>tcl86t.dll</Data><Data Name='P7'>0x80000003</Data>"
    "<Data Name='P8'>0x00000000000f8bbd</Data><Data Name='ReportId'>aaaa-bbbb</Data>"
    "<Data Name='AttachedFiles'>\\\\?\\C:\\ProgramData\\..\\dump.mdmp</Data></EventData></Event>")

XML_1002 = (
    '<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">'
    '<System><EventID>1002</EventID><EventRecordID>9003</EventRecordID>'
    '<TimeCreated SystemTime="2026-12-23T10:00:10.000Z"/>'
    '<Provider Name="Application Hang"/></System><EventData>'
    "<Data Name='AppName'>0-Tokens.exe</Data><Data Name='ProcessId'>7484</Data></EventData></Event>")


def ev(xml, rid=None):
    e = cp.parse_event_xml(xml)
    return e


class FakeEventLog:
    """腳本化 Event Log 假體。"""

    def __init__(self, events=None, fail=False):
        self.events = events or []
        self.fail = fail

    def read(self, log_name, ids, start, end):
        if self.fail:
            raise OSError("eventlog down")
        return [e for e in self.events if e["event_id"] in ids]


class FakeSystemLog:
    def __init__(self, events=None):
        self.events = events or []

    def read(self, ids, start, end):
        return [e for e in self.events if e["event_id"] in ids]


class FakeWer:
    def __init__(self, reports=None):
        self.reports = reports or []

    def scan(self, start, end):
        return self.reports


class FakeProcs:
    def __init__(self, instances=None):
        self.instances = instances or []

    def snapshot(self):
        return "2026-12-23T10:01:00Z", self.instances


def readers(events=None, system=None, wer=None, procs=None, ev_fail=False):
    # wer 參數：已具 scan() 的 reader 實例直接用；否則視為 reports 資料建 FakeWer
    wer_reader = wer if (wer is not None and hasattr(wer, "scan")) else FakeWer(wer or [])
    return {"eventlog": FakeEventLog(events, fail=ev_fail),
            "system": FakeSystemLog(system or []),
            "wer": wer_reader,
            "processes": FakeProcs(procs or [])}


def diagnose_now(events, **kw):
    anchor = cp.parse_iso_z("2026-12-23T10:00:00Z")
    tmp = kw.pop("tmp_path")
    r = readers(events=events, **kw)
    pkg = cp.diagnose(anchor, None, "eventlog_orphan", r,
                      str(tmp / "eng"), str(tmp / "diag"))
    return pkg


# ---------------------------------------------------------------------------
# 測試
# ---------------------------------------------------------------------------
def test_01_parse_1000(tmp_path):
    e = ev(XML_1000)
    d = e["data"]
    assert e["event_id"] == 1000 and e["record_id"] == 9001
    assert d["ModuleName"] == "tcl86t.dll"
    assert cp._to_int(d["ProcessId"]) == 7484  # 0x1d3c hex → int
    assert cp.norm_exc(d["ExceptionCode"]) == "0x80000003"


def test_02_parse_1001(tmp_path):
    e = ev(XML_1001)
    d = e["data"]
    assert d["EventName"] == "APPCRASH" and d["Bucket"] == "2197308031912109629"
    assert d["P4"] == "tcl86t.dll" and d["P7"] == "0x80000003"
    assert d["ReportId"] == "aaaa-bbbb"
    assert d["AttachedFiles"].endswith("dump.mdmp")  # has_mdmp 線索


def test_03_parse_1002(tmp_path):
    e = ev(XML_1002)
    sig = cp._sig_from_1002(e["data"], e.get("unnamed", []))
    assert sig["event_name"] == "APPHANG" and sig["app_name"] == "0-Tokens.exe"
    assert sig["process_id_int"] == 7484


def test_04_reportid_dedup(tmp_path):
    """一次崩潰 = 3 筆事件（1000 + 2×1001）→ 去重後 1 簽章（P2-HR-5）。"""
    sigs = cp.build_signatures([ev(XML_1000), ev(XML_1001), ev(XML_1001)])
    assert len(sigs) == 1
    assert sigs[0]["report_id"] == "aaaa-bbbb"
    assert sigs[0]["signature_key"] == "tcl86t.dll|0x80000003|0x00000000000f8bbd"


def test_05_wer_utf16_and_denied(tmp_path):
    """Report.wer UTF-16LE BOM＋Sig[N] 解析；PermissionError 優雅降級。"""
    p = tmp_path / "Report.wer"
    body = ("EventType=APPCRASH\r\nFriendlyEventName=已停止運作\r\n"
            "Sig[3].Name=例外狀況代碼\r\nSig[3].Value=0xc0000005\r\n"
            "Sig[4].Name=錯誤模組名稱\r\nSig[4].Value=tcl86t.dll\r\n")
    p.write_bytes(body.encode("utf-16"))
    info = cp.parse_wer_file(str(p))
    assert info["event_type"] == "APPCRASH"
    assert info["sig"]["錯誤模組名稱"] == "tcl86t.dll"
    # PermissionError 降級：WerReader.scan 內部捕捉（模擬）
    class DeniedWer(cp.WindowsWerReader):
        def scan(self, start, end):
            out = []
            for base in self.DIRS:
                out.append({"dir": base, "access_denied": True})
            return out
    pkg = diagnose_now([ev(XML_1000)], tmp_path=tmp_path, wer=DeniedWer())
    assert pkg["wer"]["access_denied_count"] >= 1


def test_06_system_log_and_stdout(tmp_path):
    eng = tmp_path / "eng"
    (eng / "logs").mkdir(parents=True)
    (eng / "logs" / "studio_stdout.log").write_text(
        "[INFO] 起\n私密query=不該留\nTraceback (most recent call last):", encoding="utf-8")
    tail = cp.read_stdout_tail(str(eng))
    assert tail["has_python_traceback"] is True
    assert "query=" in tail["lines"][1] and "不該留" not in tail["lines"][1]  # 脫敏
    oom = [{"event_id": 2004, "time": "2026-12-23T10:00:00Z", "data": {"m": "OOM"},
            "provider": "Resource-Exhaustion", "record_id": 1, "unnamed": []}]
    pkg = diagnose_now([], tmp_path=tmp_path, system=oom)  # 無 Appcrash → OOM 歸因
    assert pkg["attribution_status"] == "attributed_oom_or_system"


def test_07_pid_roles(tmp_path):
    ctx = {"pid_before": 7452, "mcp_pids_before": [16604]}
    assert cp.pid_match_role({"process_id_int": 7452}, ctx) == "exact_studio"
    assert cp.pid_match_role({"process_id_int": 16604}, ctx) == "mcp_process"
    assert cp.pid_match_role({"process_id_int": None}, ctx) == "unknown_pid_before_null"
    assert cp.pid_match_role({"process_id_int": 1}, ctx) == "mismatch"
    assert cp.pid_match_role({"process_id_int": 1}, None) == "not_applicable"


def test_08_death_clustering(tmp_path):
    """3 分鐘 3 筆 engine_death（≤120s）→ 聚類為單一調查（P2-HR-8）。"""
    deaths = [{"ts": "2026-12-23T10:00:00Z"}, {"ts": "2026-12-23T10:00:50Z"},
              {"ts": "2026-12-23T10:02:00Z"}]
    clusters = cp.cluster_deaths(deaths, set())
    assert len(clusters) == 1
    assert clusters[0]["death_events_count"] == 3
    # 間隔 >120s → 兩叢集
    deaths2 = [{"ts": "2026-12-23T10:00:00Z"}, {"ts": "2026-12-23T10:05:00Z"}]
    assert len(cp.cluster_deaths(deaths2, set())) == 2


def test_09_idempotent_and_reportid_dedup_across_sources(tmp_path):
    """二次 --once 不重複產包；watchdog 已處理之 ReportId 孤立掃描跳過。"""
    tmp = tmp_path
    eng = tmp / "eng"
    (eng / "logs").mkdir(parents=True)
    tl = eng / "logs" / "engine_watchdog_telemetry.jsonl"
    tl.write_text(json.dumps({"event": "engine_death", "ts": "2026-12-23T10:00:00Z"}) + "\n",
                  encoding="utf-8")
    args = cp.build_parser().parse_args([
        "--once", "--engine-dir", str(eng), "--allow-non-windows"])
    cp.default_paths(args)
    class NoLock:
        def acquire(self): return True
        def release(self): pass
    class TraceWer:
        def scan(self, start, end): return []
    r = readers(events=[ev(XML_1000), ev(XML_1001)],
                wer=TraceWer(), procs=[{"pid": 7452, "role": "studio"}])
    code1, res1 = cp.run_once(args, r, NoLock())
    assert res1["new_diagnoses"] >= 1
    code2, res2 = cp.run_once(args, r, NoLock())  # 冪等
    assert res2["new_diagnoses"] == 0


def test_10_lock_conflict_and_corrupt_state(tmp_path):
    args = cp.build_parser().parse_args(["--once", "--engine-dir", str(tmp_path),
                                         "--allow-non-windows"])
    cp.default_paths(args)
    class BusyLock:
        def acquire(self): return False
        def release(self): pass
    code, res = cp.run_once(args, readers(), BusyLock())
    assert code == 0 and res["status"] == "skipped_locked"
    # 損毀狀態檔 → .corrupt 備份重置
    bad = tmp_path / "logs" / "crash_probe_state.json"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("{broken", encoding="utf-8")
    st = cp.load_state(str(bad))
    assert "processed_death_ts" in st
    assert os.path.exists(str(bad) + ".corrupt")


def test_11_degraded_sources(tmp_path):
    """EventLog 拋錯仍產出診斷包（degraded_sources 記錄）。"""
    pkg = diagnose_now([], tmp_path=tmp_path, ev_fail=True)
    assert any(s.startswith("eventlog") for s in pkg["degraded_sources"])
    assert pkg["attribution_status"] == "unattributed_external_or_clean_exit"


def test_12_report_top3_and_safe_names(tmp_path):
    out = tmp_path / "diag"
    out.mkdir(parents=True)
    anchor = cp.parse_iso_z("2026-12-23T10:00:00Z")
    r = readers(events=[ev(XML_1000), ev(XML_1001)],
                procs=[{"pid": 7452, "role": "studio"}])
    pkg = cp.diagnose(anchor, None, "eventlog_orphan", r, str(tmp_path), str(out))
    md = cp.build_report(str(out), days=7)
    assert "tcl86t.dll|0x80000003|0x00000000000f8bbd" in md  # 真實簽章
    assert "1." in md and "Top 3" in md
    assert ":" not in pkg["_file"].split("_")[0]  # 檔名無冒號（P2-HR-4）
    assert pkg["attribution_status"] == "attributed_appcrash"
