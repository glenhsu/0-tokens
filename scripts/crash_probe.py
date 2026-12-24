#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""crash_probe.py — 0-Tokens 引擎死因診斷器（spec-phase2 v1.0 T1'）

唯讀收集：watchdog engine_death 聚類關聯 Application Event Log（ID 1000/1001/1002，
XML 結構化解析、語言無關）、WER 簽章（Event 1001 為主來源、磁碟 Report.wer 次來源、
權限不足優雅降級）、System Log（OOM/異常關機）、行程快照、studio_stdout 尾部。
產出無冒號檔名的結構化診斷包與 Top 3 死因匯總報告。全 stdlib（PowerShell 走 subprocess）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from typing import Any, Protocol

SCHEMA_VERSION = 1
CLUSTER_WINDOW_SEC = 120      # 連環 engine_death 聚類窗口
NTSTATUS = {
    "0x80000003": "STATUS_BREAKPOINT (Tcl_Panic / debugbreak)",
    "0xc0000005": "ACCESS_VIOLATION",
    "0xc0000409": "STACK_BUFFER_OVERRUN",
    "0xc00000fd": "STACK_OVERFLOW",
    "0xe06d7363": "CPP_EXCEPTION",
}
STEP_PAT = re.compile(r"^step_\d+\.png$", re.IGNORECASE)
RENAME_PAT = re.compile(r"(?:^|[\\/])recordings[\\/](session|sess)_([0-9_]+)[\\/]", re.IGNORECASE)


def now_utc() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def iso_z(dt: _dt.datetime) -> str:
    return dt.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp_z(dt: _dt.datetime) -> str:
    """Windows 安全無冒號時間戳（P2-HR-4）。"""
    return dt.astimezone(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_iso_z(s: str | None) -> _dt.datetime | None:
    if not s:
        return None
    try:
        return _dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        pass
    m = re.search(r"/Date\((\d+)", str(s))
    if m:
        return _dt.datetime.fromtimestamp(int(m.group(1)) / 1000, _dt.timezone.utc)
    try:
        return _dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def _to_int(s: Any) -> int | None:
    """彈性整數轉換（hex/十進位皆可；失敗回 None）。"""
    if s is None:
        return None
    s = str(s).strip()
    try:
        return int(s, 16) if s.lower().startswith("0x") else int(s)
    except ValueError:
        return None


def norm_exc(code: Any) -> str | None:
    """正規化例外碼；無前綴數字串預設十六進位（NTSTATUS/WER 慣例——
    否則 80000003 會被當十進位轉成 0x04c4b403 的錯誤簽章）。"""
    if code is None:
        return None
    s = str(code).strip()
    try:
        v = int(s, 16)
    except ValueError:
        try:
            v = int(s, 0)
        except ValueError:
            return None
    return f"0x{v & 0xFFFFFFFF:08x}"


# ---------------------------------------------------------------------------
# 可注入抽象介面（單元測試離線注入）
# ---------------------------------------------------------------------------
class EventLogReader(Protocol):
    def read(self, log_name: str, ids: list[int], start: _dt.datetime,
             end: _dt.datetime) -> list[dict]: ...


class SystemLogReader(Protocol):
    def read(self, ids: list[int], start: _dt.datetime,
             end: _dt.datetime) -> list[dict]: ...


class WerReader(Protocol):
    def scan(self, start: _dt.datetime, end: _dt.datetime) -> list[dict]: ...


class ProcessSnapshotter(Protocol):
    def snapshot(self) -> tuple[str, list[dict]]: ...


# ---------------------------------------------------------------------------
# Windows 預設實作
# ---------------------------------------------------------------------------
def _ps_list(cmd: str, timeout: int = 30) -> list[str]:
    """執行 PowerShell 並強制 UTF8，回 stdout 逐行（P2-HR-3 編碼規範）。"""
    full = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$OutputEncoding = [System.Text.Encoding]::UTF8; " + cmd)
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", full],
                       capture_output=True, timeout=timeout)
    out = r.stdout.decode("utf-8", "replace")
    return [l for l in out.splitlines() if l.strip()]


class WindowsEventLogReader:
    """以 Get-WinEvent ... | ToXml() 輸出語言無關 XML，逐行交 ET 解析。"""

    def read(self, log_name: str, ids: list[int], start: _dt.datetime,
             end: _dt.datetime) -> list[dict]:
        id_list = ",".join(str(i) for i in ids)
        s = start.strftime("%Y-%m-%dT%H:%M:%SZ")
        e = end.strftime("%Y-%m-%dT%H:%M:%SZ")
        cmd = (f"Get-WinEvent -FilterHashtable @{{LogName='{log_name}'; Id=@({id_list}); "
               f"StartTime='{s}'; EndTime='{e}'}} -ErrorAction SilentlyContinue "
               f"| ForEach-Object {{ $_.ToXml() }}")
        events: list[dict] = []
        for line in _ps_list(cmd):
            try:
                events.append(parse_event_xml(line))
            except ET.ParseError:
                continue
        return events


class WindowsSystemLogReader:
    """System Log 讀取器（組合式，介面與 EventLogReader 解耦）。"""

    def __init__(self) -> None:
        self._inner = WindowsEventLogReader()

    def read(self, ids: list[int], start: _dt.datetime, end: _dt.datetime) -> list[dict]:
        return self._inner.read("System", ids, start, end)


class WindowsWerReader:
    """WER 磁碟層（次來源）：目錄清單＋Report.wer（UTF-16LE 優先）；拒絕存取即降級。"""

    DIRS = [r"C:\ProgramData\Microsoft\Windows\WER\ReportQueue",
            r"C:\ProgramData\Microsoft\Windows\WER\ReportArchive"]

    def scan(self, start: _dt.datetime, end: _dt.datetime) -> list[dict]:
        out: list[dict] = []
        for base in self.DIRS:
            if not os.path.isdir(base):
                continue
            try:
                for name in os.listdir(base):
                    if "0-tokens" not in name.lower():
                        continue
                    d = os.path.join(base, name)
                    try:
                        mt = _dt.datetime.fromtimestamp(os.path.getmtime(d), _dt.timezone.utc)
                    except OSError:
                        continue
                    if not (start <= mt <= end):
                        continue
                    entry: dict = {"dir": name, "mtime": iso_z(mt)}
                    wer_path = os.path.join(d, "Report.wer")
                    try:
                        if os.path.isfile(wer_path):
                            entry.update(parse_wer_file(wer_path))
                    except PermissionError:
                        entry["access_denied"] = True
                    except Exception as exc:
                        entry["read_error"] = str(exc)[:120]
                    out.append(entry)
            except PermissionError:
                out.append({"dir": base, "access_denied": True})
        return out


class WindowsProcessSnapshotter:
    def snapshot(self) -> tuple[str, list[dict]]:
        cmd = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -like '*0-Tokens*' } "
               "| Select-Object ProcessId,ParentProcessId,Name,CommandLine,CreationDate,"
               "WorkingSetSize,HandleCount,ThreadCount | ConvertTo-Json -Compress -Depth 3")
        try:
            lines = _ps_list(cmd)
            data = json.loads("\n".join(lines)) if lines else []
        except Exception:
            return iso_z(now_utc()), []
        if isinstance(data, dict):
            data = [data]
        inst = []
        for p in data or []:
            cl = (p.get("CommandLine") or "")
            role = "mcp" if "--mcp" in cl else ("replay" if "--replay" in cl
                                                else ("studio" if "--port" in cl else "unknown"))
            inst.append({"pid": p.get("ProcessId"), "role": role,
                         "cmdline": cl[:120], "creation_date": p.get("CreationDate"),
                         "working_set": p.get("WorkingSetSize"),
                         "handles": p.get("HandleCount"), "threads": p.get("ThreadCount")})
        return iso_z(now_utc()), inst


# ---------------------------------------------------------------------------
# XML / WER 解析（平台無關，測試直接打這裡）
# ---------------------------------------------------------------------------
def parse_event_xml(xml_line: str) -> dict:
    root = ET.fromstring(xml_line)
    ns = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
    sys_el = root.find("e:System", ns) if root.tag.startswith("{") else root.find("System")
    if sys_el is None:
        raise ET.ParseError("no System node")
    def _find(el, path):
        prefixed = "e:" + path.replace("/", "/e:")
        return el.find(prefixed, ns) if el is not None else None
    ev_id_el = _find(sys_el, "EventID")
    rec_el = _find(sys_el, "EventRecordID")
    time_el = _find(sys_el, "TimeCreated")
    prov_el = _find(sys_el, "Provider")
    ts = time_el.get("SystemTime") if time_el is not None else None
    data: dict[str, str] = {}
    ev_data = root.find("e:EventData", ns) if root.tag.startswith("{") else root.find("EventData")
    named = []
    for d in (ev_data if ev_data is not None else []):
        name = d.get("Name")
        if name:
            data[name] = (d.text or "")
        else:
            named.append(d.text or "")
    return {"event_id": int(ev_id_el.text) if ev_id_el is not None else None,
            "record_id": int(rec_el.text) if rec_el is not None else None,
            "time": ts, "provider": prov_el.get("Name") if prov_el is not None else None,
            "data": data, "unnamed": named}


def _sig_from_1000(d: dict) -> dict:
    exc = norm_exc(d.get("ExceptionCode"))
    pid = _to_int(d.get("ProcessId"))
    return {"event_name": "APPCRASH", "module_name": d.get("ModuleName") or "",
            "module_version": d.get("ModuleVersion") or "",
            "exception_code": exc,
            "exception_label": NTSTATUS.get(exc or "", exc or ""),
            "faulting_offset": d.get("FaultingOffset") or "",
            "bucket": "", "hashed_bucket": "", "process_id_int": pid,
            "report_id": d.get("IntegratorReportId") or d.get("ReportId") or "",
            "has_mdmp": False}


def _sig_from_1001(d: dict) -> dict:
    p = {f"P{i}": d.get(f"P{i}") for i in range(1, 11) if d.get(f"P{i}")}
    exc = norm_exc(d.get("P7"))
    return {"event_name": d.get("EventName") or "APPCRASH",
            "module_name": d.get("P4") or "", "module_version": d.get("P5") or "",
            "exception_code": exc, "exception_label": NTSTATUS.get(exc or "", exc or ""),
            "faulting_offset": d.get("P8") or "",
            "bucket": d.get("Bucket") or "", "hashed_bucket": d.get("HashedBucket") or "",
            "process_id_int": _to_int(d.get("P1")),
            "report_id": d.get("ReportId") or d.get("IntegratorReportId") or "",
            "has_mdmp": bool(d.get("AttachedFiles"))}


def _sig_from_1002(d: dict, unnamed: list[str]) -> dict:
    vals = {k: v for k, v in d.items()} or {}
    app = vals.get("AppName") or (unnamed[0] if unnamed else "")
    pid = _to_int(vals.get("ProcessId") or (unnamed[1] if len(unnamed) > 1 else None))
    return {"event_name": "APPHANG", "module_name": "", "module_version": "",
            "exception_code": None, "exception_label": "", "faulting_offset": "",
            "bucket": "", "hashed_bucket": "", "process_id_int": pid,
            "report_id": "", "has_mdmp": False, "app_name": app,
            "hang_type": vals.get("HangType") or ""}


def build_signatures(events: list[dict]) -> list[dict]:
    """ID 1000+1001+1002 依 report_id 去重合併（P2-HR-5：一次崩潰一簽章）。"""
    by_key: dict[str, dict] = {}
    for ev in events:
        d, eid, unnamed = ev["data"], ev["event_id"], ev.get("unnamed", [])
        if eid == 1000:
            sig = _sig_from_1000(d)
        elif eid == 1001:
            sig = _sig_from_1001(d)
        elif eid == 1002:
            sig = _sig_from_1002(d, unnamed)
        else:
            continue
        key = sig["report_id"] or f"{sig['event_name']}|{ev['time']}|{sig['module_name']}|{sig['exception_code']}"
        if key in by_key:
            prev = by_key[key]
            for k, v in sig.items():
                if not prev.get(k) and v:
                    prev[k] = v
        else:
            by_key[key] = sig
    out = list(by_key.values())
    for sig in out:
        sig["signature_key"] = (f"{sig['module_name']}|{sig['exception_code'] or '-'}|"
                                f"{sig['faulting_offset'] or '-'}")
    return out


def parse_wer_file(path: str) -> dict:
    """Report.wer 解析：UTF-16LE BOM 優先；Sig[N].Name/Value 轉映射。"""
    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-16") if raw.startswith(b"\xff\xfe") else raw.decode("utf-8", "replace")
    kv: dict[str, str] = {}
    sig: dict[str, str] = {}
    cur_name = None
    for line in text.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.startswith("Sig[") and k.endswith("].Name"):
            cur_name = v.strip()
        elif k.startswith("Sig[") and k.endswith("].Value") and cur_name:
            sig[cur_name] = v.strip()
            cur_name = None
        else:
            kv[k.strip()] = v.strip()
    merged = {**kv, **{"Sig." + k: v for k, v in sig.items()}}
    return {"event_type": kv.get("EventType"),
            "friendly_name": kv.get("FriendlyEventName"),
            "report_identifier": kv.get("ReportIdentifier"),
            "sig": dict(sig),  # Sig[N] 全收（繁中鍵名如「錯誤模組名稱」不可窮舉濾除）
            "app_name": kv.get("NsAppName") or kv.get("AppName")}


# ---------------------------------------------------------------------------
# stdout 尾部（脫敏＋Traceback）
# ---------------------------------------------------------------------------
REDACT_RE = re.compile(r"(query|text|token|prompt)\s*=\S*", re.IGNORECASE)
KEEP_PREFIX = ("[INFO]", "[REPLAY]", "[STEP]", "[ERROR]", "Traceback", "Error:", "Exception:")


def sanitize_line(line: str) -> str:
    line = REDACT_RE.sub(lambda m: m.group(1) + "=[REDACTED]", line)
    if any(p in line for p in KEEP_PREFIX):
        return line[:200]
    return line[-120:]


def read_stdout_tail(engine_dir: str, limit: int = 50) -> dict:
    path = os.path.join(engine_dir, "logs", "studio_stdout.log")
    old = path + ".old"
    lines: list[str] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            cur = f.readlines()
        if len(cur) < 20 and os.path.isfile(old):
            with open(old, "r", encoding="utf-8", errors="replace") as f:
                cur = f.readlines() + cur
        lines = [l.rstrip("\n") for l in cur[-limit:]]
    except OSError:
        pass
    tail = [sanitize_line(l) for l in lines]
    return {"lines": tail,
            "has_python_traceback": any("Traceback" in l for l in lines)}


# ---------------------------------------------------------------------------
# 狀態檔與鎖
# ---------------------------------------------------------------------------
def load_state(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"processed_death_ts": [], "last_event_record_id": 0, "processed_report_ids": []}
    except Exception:
        try:
            os.replace(path, path + ".corrupt")
        except OSError:
            pass
        return {"processed_death_ts": [], "last_event_record_id": 0, "processed_report_ids": []}


def save_state(path: str, st: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    for k in ("processed_death_ts", "processed_report_ids"):
        if len(st.get(k, [])) > 500:
            st[k] = st[k][-500:]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, path)


class FileLock:
    """msvcrt 非阻塞單實例鎖（抽象以便離線測試注入）。"""

    def __init__(self, path: str) -> None:
        self.path = path
        self._fh: Any = None

    def acquire(self) -> bool:
        try:
            import msvcrt
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            self._fh = open(self.path, "a+b")
            msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except (OSError, ValueError, ImportError):
            self._fh = None
            return False

    def release(self) -> None:
        try:
            import msvcrt
            if self._fh:
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                self._fh.close()
        except (OSError, ValueError, ImportError):
            pass
        finally:
            self._fh = None


# ---------------------------------------------------------------------------
# 核心邏輯（平台無關）
# ---------------------------------------------------------------------------
def read_telemetry_deaths(path: str) -> list[dict]:
    out = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if e.get("event") == "engine_death":
                    out.append(e)
    except OSError:
        pass
    return out


def cluster_deaths(deaths: list[dict], processed: set[str]) -> list[dict]:
    """連環死亡聚類：間隔 ≤120s 且中間無 revived → 單一調查（P2-HR-8）。"""
    items = []
    for d in deaths:
        ts = parse_iso_z(d.get("ts"))
        if ts:
            items.append((ts, d))
    items.sort(key=lambda x: x[0])
    clusters: list[dict] = []
    cur: list[tuple[_dt.datetime, dict]] = []
    for ts, d in items:
        key = d.get("ts")
        if key in processed:
            continue
        if cur and (ts - cur[-1][0]).total_seconds() <= CLUSTER_WINDOW_SEC:
            cur.append((ts, d))
        else:
            if cur:
                clusters.append(_mk_cluster(cur))
            cur = [(ts, d)]
    if cur:
        clusters.append(_mk_cluster(cur))
    return clusters


def _mk_cluster(items: list[tuple[_dt.datetime, dict]]) -> dict:
    first = items[0][1]
    last = items[-1][1]
    snap = first.get("last_action") or {}
    return {"death_ts": iso_z(items[0][0]), "death_ts_last": iso_z(items[-1][0]),
            "death_events_count": len(items),
            "pid_before": first.get("pid_before"),
            "uptime_sec": first.get("uptime_sec"),
            "last_action": snap, "mcp_pids_before": first.get("mcp_pids_before") or [],
            "detail": first.get("detail") or "",
            "_all_ts": [d.get("ts") for _, d in items]}


def pid_match_role(sig: dict, ctx: dict | None) -> str:
    if ctx is None:
        return "not_applicable"
    pid = sig.get("process_id_int")
    if pid is None:
        return "unknown_pid_before_null"
    if pid == ctx.get("pid_before"):
        return "exact_studio"
    if pid in (ctx.get("mcp_pids_before") or []):
        return "mcp_process"
    return "mismatch"


def diagnose(anchor_ts: _dt.datetime, ctx: dict | None, source: str,
             readers: dict, engine_dir: str, out_dir: str,
             window_sec: int = 300) -> dict:
    start = anchor_ts - _dt.timedelta(seconds=window_sec)
    end = anchor_ts + _dt.timedelta(seconds=window_sec)
    degraded: list[str] = []

    events: list[dict] = []
    try:
        events = readers["eventlog"].read("Application", [1000, 1001, 1002], start, end)
    except Exception as exc:
        degraded.append(f"eventlog: {exc}"[:150])
    signatures = build_signatures(events)

    try:
        wer_from_ev = [s for s in signatures if s.get("report_id")]
    except Exception as exc:
        wer_from_ev, _ = [], degraded.append(f"wer_event: {exc}"[:150])
    try:
        disk = readers["wer"].scan(start, end)
    except Exception as exc:
        disk, _ = [], degraded.append(f"wer_disk: {exc}"[:150])
    denied = sum(1 for d in disk if d.get("access_denied"))

    try:
        system_events = readers["system"].read([2004, 41, 42, 107, 6008], start, end)
    except Exception as exc:
        system_events, _ = [], degraded.append(f"systemlog: {exc}"[:150])
    sys_slim = [{"event_id": e.get("event_id"), "provider": e.get("provider"),
                 "time": e.get("time"),
                 "excerpt": (str(e.get("data"))[:200])} for e in system_events]

    try:
        snap_ts, instances = readers["processes"].snapshot()
    except Exception as exc:
        snap_ts, instances = iso_z(now_utc()), []
        degraded.append(f"process_snapshot: {exc}"[:150])

    try:
        tail = read_stdout_tail(engine_dir)
    except Exception as exc:
        tail = {"lines": [], "has_python_traceback": False}
        degraded.append(f"stdout: {exc}"[:150])

    # 歸因判定
    if signatures:
        attribution = "attributed_appcrash" if any(
            s["event_name"] == "APPCRASH" for s in signatures) else (
            "attributed_apphang" if any(s["event_name"] == "APPHANG" for s in signatures)
            else "attributed_appcrash")
        primary = signatures[0]
    elif any(e.get("event_id") == 2004 for e in system_events):
        attribution, primary = "attributed_oom_or_system", None
    elif tail.get("has_python_traceback"):
        attribution, primary = "attributed_python_traceback", None
    else:
        attribution, primary = "unattributed_external_or_clean_exit", None

    for s in signatures:
        s["pid_match"] = pid_match_role(s, ctx)
    if primary:
        primary["pid_match"] = pid_match_role(primary, ctx)

    anchor_s = iso_z(anchor_ts)
    short = hashlib.md5((anchor_s + (ctx or {}).get("death_ts", "")).encode()).hexdigest()[:8]
    tag = "death" if source == "watchdog_death" else "evlog"
    fname = f"{stamp_z(anchor_ts)}_{tag}_{short}.json"
    probe_ts = iso_z(now_utc())
    lag = None
    death_dt = parse_iso_z(ctx.get("death_ts")) if ctx else None
    if death_dt is not None:
        lag = round((now_utc() - death_dt).total_seconds(), 1)

    pkg = {"schema_version": SCHEMA_VERSION, "source": source,
           "anchor_ts": anchor_s, "probe_ts": probe_ts, "snapshot_lag_sec": lag,
           "watchdog_context": ({k: v for k, v in ctx.items() if not k.startswith("_")}
                                if ctx else None),
           "attribution_status": attribution, "primary_signature": primary,
           "crash_signatures": signatures, "events": events[:50],
           "system_events": sys_slim,
           "wer": {"from_event_1001": wer_from_ev, "disk_reports": disk,
                   "access_denied_count": denied},
           "processes": {"snapshot_ts": snap_ts, "lag_sec": lag, "instances": instances},
           "stdout_tail": tail, "degraded_sources": degraded}
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, fname), "w", encoding="utf-8") as f:
        json.dump(pkg, f, ensure_ascii=False, indent=1)
    pkg["_file"] = fname
    return pkg


def run_once(args, readers: dict, lock: FileLock) -> tuple[int, dict]:
    if not lock.acquire():
        return 0, {"status": "skipped_locked", "new_diagnoses": 0}
    try:
        st = load_state(args.state_file)
        out_dir = args.out_dir
        deaths = read_telemetry_deaths(args.telemetry_file)
        clusters = cluster_deaths(deaths, set(st["processed_death_ts"]))
        made: list[str] = []
        for c in clusters:
            anchor = parse_iso_z(c["death_ts"])
            if anchor is None:
                continue
            pkg = diagnose(anchor, c, "watchdog_death", readers, args.engine_dir,
                           out_dir, args.window_sec)
            if pkg.get("primary_signature") and pkg["primary_signature"].get("report_id"):
                st["processed_report_ids"].append(pkg["primary_signature"]["report_id"])
            made.append(pkg["_file"])
            st["processed_death_ts"].extend(c["_all_ts"])
        # 增量 Event Log 掃描（孤立崩潰）
        if args.scan_eventlog:
            made += _scan_eventlog_incremental(args, readers, st, out_dir)
        save_state(args.state_file, st)
        return 0, {"status": "ok", "new_diagnoses": len(made), "files": made}
    finally:
        lock.release()


def _scan_eventlog_incremental(args, readers: dict, st: dict, out_dir: str) -> list[str]:
    """掃 EventRecordID > last_event_record_id 的 0-Tokens 崩潰（孤立源）。"""
    made: list[str] = []
    end = now_utc()
    start = end - _dt.timedelta(days=args.days)
    try:
        events = readers["eventlog"].read("Application", [1000, 1001, 1002], start, end)
    except Exception:
        return made
    fresh = [e for e in events if (e.get("record_id") or 0) > st["last_event_record_id"]]
    if not fresh:
        return made
    # 以 ReportId 去重（watchdog 已處理者跳過）
    seen_rids = set(st["processed_report_ids"])
    groups: dict[str, list[dict]] = {}
    for e in fresh:
        d = e.get("data", {})
        rid = d.get("IntegratorReportId") or d.get("ReportId") or f"e{e.get('record_id')}"
        if rid in seen_rids:
            continue
        groups.setdefault(rid, []).append(e)
    for rid, evs in groups.items():
        anchor = parse_iso_z(evs[0].get("time"))
        if anchor is None:
            continue
        pkg = diagnose(anchor, None, "eventlog_orphan", readers, args.engine_dir,
                       out_dir, args.window_sec)
        pkg["report_id"] = rid
        made.append(pkg["_file"])
        st["processed_report_ids"].append(rid)
        max_rec = max((e.get("record_id") or 0) for e in evs)
        st["last_event_record_id"] = max(st["last_event_record_id"], max_rec)
    return made


def build_report(out_dir: str, days: int) -> str:
    """匯總報告：report_id 去重 → signature_key 分組 Top 3＋可歸因率。"""
    cutoff = now_utc() - _dt.timedelta(days=days)
    pkgs = []
    for name in sorted(os.listdir(out_dir)) if os.path.isdir(out_dir) else []:
        if not name.endswith(".json"):
            continue
        try:
            p = json.load(open(os.path.join(out_dir, name), encoding="utf-8"))
            anchor = parse_iso_z(p.get("anchor_ts"))
            if anchor and anchor >= cutoff:
                pkgs.append(p)
        except Exception:
            continue
    seen: set[str] = set()
    uniq: list[dict] = []
    for p in pkgs:
        rids = {s.get("report_id") for s in p.get("crash_signatures", []) if s.get("report_id")}
        if rids and rids & seen:
            continue
        seen |= rids
        uniq.append(p)
    total = len(uniq)
    attributed = sum(1 for p in uniq if p.get("attribution_status", "").startswith("attributed"))
    groups: dict[str, dict] = {}
    for p in uniq:
        for s in p.get("crash_signatures", []):
            g = groups.setdefault(s["signature_key"], {"count": 0, "module": s.get("module_name"),
                                                       "exception": s.get("exception_code"),
                                                       "label": s.get("exception_label"),
                                                       "bucket": s.get("bucket"),
                                                       "offset": s.get("faulting_offset"),
                                                       "first": s.get("report_id"),
                                                       "roles": []})
            g["count"] += 1
            g["roles"].append(s.get("pid_match"))
    top = sorted(groups.items(), key=lambda kv: -kv[1]["count"])[:3]
    L = [f"# 引擎死因匯總報告（最近 {days} 天）", "",
         f"- 診斷包：{len(pkgs)} 份（去重後 {total} 次崩潰／死亡）",
         f"- 可歸因：{attributed}（{attributed / total:.0%}）" if total else "- 無數據",
         "", "## Top 3 死因", ""]
    for i, (key, g) in enumerate(top, 1):
        studio = sum(1 for r in g["roles"] if r == "exact_studio")
        mcp = sum(1 for r in g["roles"] if r == "mcp_process")
        L.append(f"{i}. `{key}` — {g['count']} 次（Studio {studio}／MCP {mcp}）")
        L.append(f"   - {g['label']} ｜ Bucket {g['bucket'] or '-'}")
    L.append("")
    L.append("## 診斷就緒")
    L.append("- 如需 minidump 堆疊：可由主人手動啟用 LocalDumps"
             "（HKLM\\SOFTWARE\\Microsoft\\Windows\\Windows Error Reporting\\LocalDumps\\0-Tokens.exe；"
             "本工具不自動寫入機碼）")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="0-Tokens 引擎死因診斷器（唯讀）")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--scan-eventlog", action="store_true", help="增量掃 Application Log 孤立崩潰")
    ap.add_argument("--days", type=int, default=7, help="掃描／報告窗口天數")
    ap.add_argument("--report", action="store_true", help="產生匯總 Markdown 報告")
    ap.add_argument("--report-out", default=None)
    ap.add_argument("--json", action="store_true", help="report 模式改輸出 JSON 摘要")
    ap.add_argument("--engine-dir",
                    default=os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")),
                                         "Desktop", "0-Tokens-Portable"))
    ap.add_argument("--telemetry-file", default=None)
    ap.add_argument("--state-file", default=None)
    ap.add_argument("--lock-file", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--window-sec", type=int, default=300)
    ap.add_argument("--allow-non-windows", action="store_true")
    return ap


def default_paths(args) -> None:
    logs = os.path.join(args.engine_dir, "logs")
    args.telemetry_file = args.telemetry_file or os.path.join(
        logs, "engine_watchdog_telemetry.jsonl")
    args.state_file = args.state_file or os.path.join(logs, "crash_probe_state.json")
    args.lock_file = args.lock_file or os.path.join(logs, "crash_probe.lock")
    args.out_dir = args.out_dir or os.path.join(logs, "crash_diagnosis")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    default_paths(args)
    if args.report:
        md = build_report(args.out_dir, args.days)
        path = args.report_out or os.path.join(args.engine_dir, "reports",
                                               "crash_summary.md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(md)
        if args.json:
            print(json.dumps({"ok": True, "report": path, "days": args.days},
                             ensure_ascii=False))
        else:
            print(md)
        return 0
    if sys.platform != "win32" and not args.allow_non_windows:
        print(json.dumps({"status": "non_windows", "ok": False,
                          "summary": "請以 Windows python.exe 執行（或 --allow-non-windows 於注入式測試）"},
                         ensure_ascii=False))
        return 1
    readers = {"eventlog": WindowsEventLogReader(),
               "system": WindowsSystemLogReader(),
               "wer": WindowsWerReader(),
               "processes": WindowsProcessSnapshotter()}
    code, result = run_once(args, readers, FileLock(args.lock_file))
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
