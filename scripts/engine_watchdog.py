#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""engine_watchdog.py — 0-Tokens 引擎看門狗（spec v1.0 T1）

僅清理綁定目標 Studio Port 的僵死實例；100% 保護 --mcp / --replay 實例；
嚴禁 taskkill /IM。遙測寫獨立 engine_watchdog_telemetry.jsonl（append-only），
不碰 ai_handoff 的 telemetry.jsonl（該檔受 telemetry_schema.json 嚴格約束）。

依賴：stdlib + requests。主執行環境＝原生 Windows Python 3.10+；
WSL/Linux 下僅支援以注入抽象介面的單元測試執行（--allow-non-windows 除外）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

try:
    import requests  # 唯一外部依賴
except Exception:  # pragma: no cover - 單元測試環境可能無 requests
    requests = None

# ---------------------------------------------------------------------------
# 常數與預設值
# ---------------------------------------------------------------------------
DEFAULT_EXE = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")),
                           "Desktop", "0-Tokens-Portable", "0-Tokens.exe")
PROTECTED_TOKEN_RE = re.compile(r"(?:^|\s)(--mcp|--replay)(?:\s|$)", re.IGNORECASE)
PORT_TOKEN_RE = lambda port: re.compile(r"(?:^|\s)--port(?:=|\s+)%s(?:\s|$)" % int(port), re.IGNORECASE)
ENGINE_NAME = "0-Tokens.exe"

# Exit codes（--once 合約）
EX_OK = 0
EX_ARGS = 1
EX_FAIL = 2          # revive_failed / port_conflict
EX_CIRCUIT = 3       # circuit_open
EX_REVIVED = 10      # revived

# 遙測事件枚舉
EV_DEATH = "engine_death"
EV_REVIVED = "engine_revived"
EV_REVIVE_FAILED = "engine_revive_failed"
EV_CIRCUIT_OPEN = "engine_circuit_open"
EV_PORT_CONFLICT = "engine_port_conflict"


# ---------------------------------------------------------------------------
# 資料結構
# ---------------------------------------------------------------------------
@dataclass
class ProcessInfo:
    """Win32_Process 查詢結果的正規化表示。"""
    pid: int
    name: str = ""
    exe_path: str = ""
    cmdline: str = ""
    creation_date: str = ""
    parent_pid: int | None = None


@dataclass
class ProbeOutcome:
    """單次健康探針的結果。"""
    status: str                     # healthy | degraded_busy | probe_failed
    detail: str = ""
    snapshot: dict | None = None    # 健康時的精簡快照（last_healthy_snapshot）


@dataclass
class WatchState:
    """跨執行持久化狀態（watchdog_state.json）。"""
    consecutive_failures: int = 0
    last_pid: int | None = None
    last_pid_create_time: str | None = None
    last_started_at: float | None = None
    last_healthy_ts: float | None = None
    last_healthy_snapshot: dict | None = None
    revive_timestamps_1h: list[float] = field(default_factory=list)
    circuit_open: bool = False

    def to_dict(self) -> dict:
        return self.__dict__.copy()

    @classmethod
    def from_dict(cls, d: dict) -> "WatchState":
        s = cls()
        for k, v in (d or {}).items():
            if hasattr(s, k):
                setattr(s, k, v)
        return s


# ---------------------------------------------------------------------------
# 可注入抽象介面（單元測試以此注入假體）
# ---------------------------------------------------------------------------
class HttpProbe(Protocol):
    def get_json(self, url: str, timeout: float) -> tuple[int, Any | None]:
        """回傳 (http_status, parsed_json_or_None)。任何網路例外皆轉為 (0, None)。"""


class ProcessOps(Protocol):
    def list_engine_processes(self) -> list[ProcessInfo]: ...
    def port_owner_pid(self, port: int) -> int | None: ...
    def wait_port_free(self, port: int, timeout: float) -> bool: ...
    def kill_tree(self, pid: int) -> bool: ...
    def launch_detached(self, cmd: list[str], cwd: str) -> int: ...
    def acquire_lock(self, lock_path: str) -> bool: ...
    def release_lock(self) -> None: ...


# ---------------------------------------------------------------------------
# Windows 預設實作
# ---------------------------------------------------------------------------
class WindowsHttpProbe:
    """requests 版探針；任何例外轉為 (0, None)。"""

    def get_json(self, url: str, timeout: float) -> tuple[int, Any | None]:
        try:
            r = requests.get(url, timeout=timeout)
            try:
                return r.status_code, (r.json() if r.content else None)
            except ValueError:
                return r.status_code, None
        except Exception:
            return 0, None


class WindowsProcessOps:
    """以 PowerShell CIM / netstat / taskkill 實作的行程操作（僅 Windows）。"""

    def __init__(self, engine_exe: str) -> None:
        self.engine_exe = os.path.normcase(os.path.abspath(engine_exe))
        self.engine_name = os.path.basename(self.engine_exe)
        self._lock_fh: Any = None

    # --- 行程列舉 ---
    def list_engine_processes(self) -> list[ProcessInfo]:
        ps = ("Get-CimInstance Win32_Process | "
              "Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine,CreationDate "
              "| ConvertTo-Json -Compress -Depth 3")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                 capture_output=True, timeout=30).stdout.decode("utf-8", "replace")
            data = json.loads(out) if out.strip() else []
        except Exception:
            return []
        if isinstance(data, dict):  # 單筆時 PowerShell 回 dict 而非 list
            data = [data]
        result: list[ProcessInfo] = []
        for p in data or []:
            name = (p.get("Name") or "").strip()
            if ENGINE_NAME.lower() not in name.lower():
                continue
            result.append(ProcessInfo(
                pid=int(p.get("ProcessId", 0)),
                name=name,
                exe_path=(p.get("ExecutablePath") or "").strip(),
                cmdline=(p.get("CommandLine") or "").strip(),
                creation_date=(p.get("CreationDate") or "").strip(),
                parent_pid=int(p["ParentProcessId"]) if p.get("ParentProcessId") else None,
            ))
        return result

    def _all_engine_processes(self) -> list[ProcessInfo]:
        return self.list_engine_processes()

    # --- Port 查詢 ---
    def port_owner_pid(self, port: int) -> int | None:
        ps = (f"Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue "
              f"| Select-Object -First 1 -ExpandProperty OwningProcess")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                 capture_output=True, timeout=20).stdout.decode().strip()
            return int(out) if out.isdigit() else None
        except Exception:
            return None

    def wait_port_free(self, port: int, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.port_owner_pid(port) is None:
                return True
            time.sleep(0.5)
        return self.port_owner_pid(port) is None

    # --- 終止／啟動 ---
    def kill_tree(self, pid: int) -> bool:
        try:
            r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, timeout=30)
            return r.returncode == 0
        except Exception:
            return False

    def launch_detached(self, cmd: list[str], cwd: str) -> int:
        log_dir = os.path.join(cwd, "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "studio_stdout.log")
        # 輪替：超過 5MB 改名 .old（原地覆寫，不刪檔）
        try:
            if os.path.exists(log_path) and os.path.getsize(log_path) > 5 * 1024 * 1024:
                os.replace(log_path, log_path + ".old")
        except OSError:
            pass
        flags = 0
        if hasattr(subprocess, "DETACHED_PROCESS"):  # 僅 Windows
            flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                     | subprocess.CREATE_NO_WINDOW)
        log_fh = open(log_path, "ab")
        try:
            p = subprocess.Popen(cmd, cwd=cwd, stdout=log_fh, stderr=log_fh,
                                 stdin=subprocess.DEVNULL, creationflags=flags)
            return p.pid
        finally:
            log_fh.close()

    # --- 單實例鎖（msvcrt 非阻塞）---
    def acquire_lock(self, lock_path: str) -> bool:
        try:
            import msvcrt
            os.makedirs(os.path.dirname(lock_path), exist_ok=True)
            self._lock_fh = open(lock_path, "a+b")
            msvcrt.locking(self._lock_fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except (OSError, ValueError, ImportError):
            self._lock_fh = None
            return False

    def release_lock(self) -> None:
        try:
            import msvcrt
            if self._lock_fh:
                self._lock_fh.seek(0)
                msvcrt.locking(self._lock_fh.fileno(), msvcrt.LK_UNLCK, 1)
                self._lock_fh.close()
        except (OSError, ValueError, ImportError):
            pass
        finally:
            self._lock_fh = None


# ---------------------------------------------------------------------------
# 核心邏輯（平台無關；全部依賴注入）
# ---------------------------------------------------------------------------
def resolve_exe(args: argparse.Namespace) -> str:
    """引擎執行檔解析：--exe > 環境變數 > 預設路徑。找不到回空字串。"""
    for cand in (getattr(args, "exe", None), os.environ.get("ZERO_TOKENS_EXE"), DEFAULT_EXE):
        if cand and os.path.isfile(cand):
            return os.path.abspath(cand)
    return ""


def sanitize_logs(logs: list[Any]) -> list[str]:
    """遙測脫敏：僅保留前綴與末 120 字，避免私密 prompt 進遙測檔。"""
    out = []
    for l in (logs or [])[:3]:
        s = str(l)
        keep = ""
        for prefix in ("[INFO]", "[REPLAY]", "[STEP]"):
            if prefix in s:
                keep = s[s.index(prefix):]
                break
        out.append((keep or s[-120:])[:200])
    return out


def _win_basename(path: str) -> str:
    """跨平台取 basename（Windows 反斜線與 POSIX 斜線皆視為分隔符）。"""
    return re.split(r"[\\/]", path or "")[-1]


def _norm_path(path: str) -> str:
    """跨平台路徑正規化（統一斜線＋小寫），供 Windows 風格路徑在任意平台比對。"""
    return re.sub(r"[\\/]+", "\\\\", path or "").lower()


def classify_processes(procs: list[ProcessInfo], port: int,
                       engine_exe: str) -> tuple[list[ProcessInfo], list[int], list[int]]:
    """四重判別：回 (studio_targets, protected_mcp_pids, uninspectable_pids)。

    Rule A：--mcp/--replay → 絕對保護
    Rule B：port 佔用者（由呼叫端另行取得 port_owner 後比對，此處處理 Rule C/D）
    Rule C：名稱符合引擎且命令列含 --port <port> → studio 候選
    Rule D：命令列為空 → fail-closed 受保護
    """
    targets: list[ProcessInfo] = []
    protected: list[int] = []
    uninspectable: list[int] = []
    engine_name = os.path.basename(engine_exe).lower()
    port_re = PORT_TOKEN_RE(port)
    for p in procs:
        if PROTECTED_TOKEN_RE.search(p.cmdline or ""):
            protected.append(p.pid)          # Rule A：硬保護
            continue
        if not (p.cmdline or "").strip():
            uninspectable.append(p.pid)      # Rule D：fail-closed
            continue
        name_ok = _win_basename(engine_exe).lower() in _win_basename(p.name or "").lower()
        path_ok = (not p.exe_path) or _norm_path(p.exe_path) == _norm_path(engine_exe)
        if name_ok and path_ok and port_re.search(p.cmdline):
            targets.append(p)                # Rule C：半死殘留 Studio
    return targets, protected, uninspectable


def take_healthy_snapshot(http: HttpProbe, probe_host: str, port: int,
                          record_body: dict | None) -> dict:
    """健康時順手抓 /api/replay/status 精簡快照（失敗不影響健康判定）。"""
    snap: dict = {"record_state": (record_body or {}).get("state"),
                  "session_id": (record_body or {}).get("session_id"),
                  "action_count": (record_body or {}).get("action_count")}
    code, body = http.get_json(f"http://{probe_host}:{port}/api/replay/status", 2.0)
    running = bool(isinstance(body, dict) and body.get("running"))
    snap["replay_running"] = running
    snap["replay_last_logs"] = sanitize_logs(body.get("logs")) if isinstance(body, dict) else []
    return snap


def probe_once(http: HttpProbe, probe_host: str, port: int,
               http_timeout: float) -> ProbeOutcome:
    """主探針＋次探針（重播中防腰斬）。"""
    url = f"http://{probe_host}:{port}/api/record/status"
    code, body = http.get_json(url, http_timeout)
    healthy = (code == 200 and isinstance(body, dict)
               and ("running" in body or "state" in body))
    if healthy:
        snap = take_healthy_snapshot(http, probe_host, port, body)
        return ProbeOutcome("healthy", "GET /api/record/status 200", snap)
    # 主探針失敗 → 次探針查重播狀態
    code2, body2 = http.get_json(f"http://{probe_host}:{port}/api/replay/status", http_timeout)
    if code2 == 200 and isinstance(body2, dict) and body2.get("running") is True:
        return ProbeOutcome("degraded_busy", "主探針逾時但重播進行中，防腰斬不計失敗")
    return ProbeOutcome("probe_failed", f"主探針失敗（HTTP {code}），次探針亦無 running 重播")


def load_state(path: str) -> WatchState:
    """讀狀態檔；損毀則備份 .corrupt 並重置。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return WatchState.from_dict(json.load(f))
    except FileNotFoundError:
        return WatchState()
    except Exception:
        try:
            os.replace(path, path + ".corrupt")
        except OSError:
            pass
        return WatchState()


def save_state(path: str, state: WatchState) -> None:
    """原子寫回（暫存檔 + os.replace）。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state.to_dict(), f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def append_telemetry(path: str, event: dict) -> None:
    """append-only 寫遙測（獨立檔，絕不碰 telemetry.jsonl）。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def _parse_creation_date(raw: str | None) -> float | None:
    """解析 PowerShell CIM CreationDate（支援 /Date(ms)/ 與 ISO 格式）。"""
    if not raw:
        return None
    m = re.search(r"/Date\((\d+)(?:[-+]\d+)?\)/", str(raw))
    if m:
        return int(m.group(1)) / 1000.0
    try:
        import datetime as _dt
        return _dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def pid_before_hint(state: WatchState) -> int | None:
    """死亡事件的 pid_before 提示（最後已知健康 PID）。"""
    return state.last_pid


def _telemetry_event(event: str, port: int, state: WatchState,
                     pid_before: int | None, pid_after: int | None,
                     mcp_before: list[int], mcp_after: list[int],
                     detail: str) -> dict:
    uptime = None
    created = _parse_creation_date(state.last_pid_create_time)
    if created:
        uptime = round(time.time() - created, 1)
    if uptime is None and state.last_started_at:
        uptime = round(time.time() - state.last_started_at, 1)
    last_action = None
    if state.last_healthy_snapshot:
        s = state.last_healthy_snapshot
        last_action = {"record_state": s.get("record_state"),
                       "session_id": s.get("session_id"),
                       "replay_running": s.get("replay_running"),
                       "replay_last_log": (s.get("replay_last_logs") or [""])[-1]}
    return {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "event": event, "port": port,
            "pid_before": pid_before, "pid_after": pid_after,
            "uptime_sec": uptime,
            "consecutive_failures": state.consecutive_failures,
            "last_action": last_action,
            "mcp_pids_before": mcp_before, "mcp_pids_after": mcp_after,
            "mcp_intact": set(mcp_before).issubset(set(mcp_after)),
            "revives_in_last_hour": len(state.revive_timestamps_1h),
            "detail": detail}


def _mcp_pids(procs: list[ProcessInfo]) -> list[int]:
    return [p.pid for p in procs if PROTECTED_TOKEN_RE.search(p.cmdline or "")]


def revive(state: WatchState, ops: ProcessOps, http: HttpProbe,
           args: argparse.Namespace, engine_exe: str,
           out_events: list[dict]) -> tuple[str, dict]:
    """安全復活程序：判別 → 終止前再驗 → 釋放 port → 熔斷檢查 → 啟動 → 驗證。

    回 (final_status, result_dict)；final_status ∈ revived|revive_failed|port_conflict|circuit_open|cooldown_active
    """
    port = args.port
    procs = ops.list_engine_processes()
    mcp_before = _mcp_pids(procs)
    targets, protected, uninspectable = classify_processes(procs, port, engine_exe)

    # Rule B：port 佔用者查驗
    owner = ops.port_owner_pid(port)
    if owner is not None:
        owner_info = next((p for p in procs if p.pid == owner), None)
        owner_uninspectable = owner in uninspectable  # Rule D：空命令列 fail-closed
        owner_is_engine = (owner_info is not None
                           and os.path.basename(engine_exe).lower() in (owner_info.name or "").lower()
                           and owner_info.pid not in protected
                           and not owner_uninspectable)  # P0-2.2：不可殺 uninspectable
        if owner_uninspectable:
            ev = _telemetry_event(EV_PORT_CONFLICT, port, state, owner, None,
                                  mcp_before, mcp_before,
                                  f"Port {port} 佔用者（PID {owner}）命令列不可查，fail-closed 不予終止")
            out_events.append(ev)
            return "port_conflict", {"status": "port_conflict", "notify": True,
                                     "pid_before": owner, "pid_after": None,
                                     "mcp_intact": True, "summary": ev["detail"]}
        if not owner_is_engine:
            ev = _telemetry_event(EV_PORT_CONFLICT, port, state, owner, None,
                                  mcp_before, mcp_before,
                                  f"Port {port} 被非引擎行程（PID {owner}）佔用，禁止殺無關行程")
            out_events.append(ev)
            return "port_conflict", {"status": "port_conflict", "notify": True,
                                     "pid_before": owner, "pid_after": None,
                                     "mcp_intact": True, "summary": ev["detail"]}
        if owner not in [t.pid for t in targets]:
            # 佔用者是引擎但 Rule C 沒抓到（如命令列缺 --port）→ 保守加入目標（有 Rule A 已先行排除）
            if owner_info and owner_info not in targets:
                targets.append(owner_info)

    if not targets:
        # 行程已乾淨消失（如被外部殺死）：port 空閒即直接啟動新 Studio（跳過清理）；
        # port 仍被非引擎佔用 → port_conflict。
        owner_check = ops.port_owner_pid(port)
        if owner_check is not None:
            ev = _telemetry_event(EV_PORT_CONFLICT, port, state, owner_check, None,
                                  mcp_before, mcp_before,
                                  f"Studio 行程已消失但 Port {port} 仍被 PID {owner_check} 佔用")
            out_events.append(ev)
            return "port_conflict", {"status": "port_conflict", "notify": True,
                                     "pid_before": owner_check, "pid_after": None,
                                     "mcp_intact": True, "summary": ev["detail"]}
        # fall through：直接進入熔斷檢查與啟動

    # 熔斷與冷卻檢查（P0-2.1：必須在 kill 之前——熔斷/冷卻期不得殺卻不啟動）
    now = time.time()
    state.revive_timestamps_1h = [t for t in state.revive_timestamps_1h if now - t < 3600]
    if state.circuit_open:
        ev = _telemetry_event(EV_CIRCUIT_OPEN, port, state, pid_before_hint(state), None,
                              mcp_before, mcp_before, "熔斷開路中（--reset-circuit 復歸）")
        out_events.append(ev)
        return "circuit_open", {"status": "circuit_open", "notify": True,
                                "pid_before": pid_before_hint(state), "pid_after": None,
                                "mcp_intact": True, "summary": ev["detail"]}
    if state.revive_timestamps_1h and now - max(state.revive_timestamps_1h) < args.cooldown_sec:
        return "cooldown_active", {"status": "cooldown_active", "notify": False,
                                   "pid_before": pid_before_hint(state), "pid_after": None,
                                   "mcp_intact": True, "summary": "距上次復活未滿冷卻時間"}
    if len(state.revive_timestamps_1h) >= args.max_revives_per_hour:
        state.circuit_open = True
        ev = _telemetry_event(EV_CIRCUIT_OPEN, port, state, pid_before_hint(state), None,
                              mcp_before, mcp_before,
                              f"1 小時內復活達上限 {args.max_revives_per_hour} 次，熔斷開路")
        out_events.append(ev)
        return "circuit_open", {"status": "circuit_open", "notify": True,
                                "pid_before": pid_before_hint(state), "pid_after": None,
                                "mcp_intact": True, "summary": ev["detail"]}

    # 終止前二次核驗（防 PID 復用）：重新查詢 CommandLine + CreationDate
    fresh = {p.pid: p for p in ops.list_engine_processes()}
    killed: list[int] = []
    pid_before: int | None = None
    for t in targets:
        f = fresh.get(t.pid)
        if f is None:
            continue  # 行程已消失
        if PROTECTED_TOKEN_RE.search(f.cmdline or ""):
            continue  # 復用成保護實例 → 跳過
        if f.creation_date and t.creation_date and f.creation_date != t.creation_date:
            continue  # PID 復用（CreationDate 變了）→ 跳過
        pid_before = pid_before or t.pid
        if ops.kill_tree(t.pid):
            killed.append(t.pid)
    if targets and not killed:
        # P0-2.3：全部因 PID 復用被跳過——可能有新行程正在服務，不盲目啟動第二實例
        return "revive_failed", {"status": "revive_failed", "notify": True,
                                 "pid_before": pid_before, "pid_after": None, "mcp_intact": True,
                                 "summary": "所有目標行程因 PID 復用防護跳過（CreationDate 變動），未啟動新實例"}
    if killed and not ops.wait_port_free(port, 5.0):
        return "revive_failed", {"status": "revive_failed", "notify": True,
                                 "pid_before": pid_before, "pid_after": None, "mcp_intact": True,
                                 "summary": f"Port {port} 終止後 5 秒仍未釋放"}

    # 啟動新 Studio（DETACHED，日誌導向檔案，嚴禁 PIPE）
    cmd = [engine_exe, "--host", args.host, "--port", str(port), "--no-browser"]
    new_pid = ops.launch_detached(cmd, os.path.dirname(engine_exe))
    state.last_started_at = time.time()

    # 復活驗證
    deadline = time.time() + args.revive_wait_sec
    ok = False
    while time.time() < deadline:
        code, body = http.get_json(f"http://{args.probe_host}:{port}/api/record/status", 2.0)
        if code == 200 and isinstance(body, dict) and ("running" in body or "state" in body):
            ok = True
            break
        time.sleep(1.0)

    mcp_after = _mcp_pids(ops.list_engine_processes())
    if ok:
        state.revive_timestamps_1h.append(now)
        state.consecutive_failures = 0
        state.last_pid = new_pid
        ev = _telemetry_event(EV_REVIVED, port, state, pid_before, new_pid,
                              mcp_before, mcp_after,
                              f"Studio 復活成功（新 PID {new_pid}）")
        out_events.append(ev)
        return "revived", {"status": "revived", "notify": True,
                           "pid_before": pid_before, "pid_after": new_pid,
                           "mcp_intact": set(mcp_before).issubset(set(mcp_after)),
                           "summary": ev["detail"]}
    ev = _telemetry_event(EV_REVIVE_FAILED, port, state, pid_before, new_pid,
                          mcp_before, mcp_after,
                          f"重啟後 {args.revive_wait_sec}s 內 /api/record/status 未回 200")
    out_events.append(ev)
    return "revive_failed", {"status": "revive_failed", "notify": True,
                             "pid_before": pid_before, "pid_after": new_pid,
                             "mcp_intact": set(mcp_before).issubset(set(mcp_after)),
                             "summary": ev["detail"]}


def run_once(args: argparse.Namespace, ops: ProcessOps, http: HttpProbe) -> tuple[int, dict]:
    """--once 單次探針流程。回 (exit_code, stdout_json)。"""
    engine_exe = resolve_exe(args)
    if not engine_exe:
        return EX_ARGS, {"status": "no_engine_exe", "notify": True,
                         "summary": f"找不到引擎執行檔（--exe / ZERO_TOKENS_EXE / 預設路徑皆無）：{DEFAULT_EXE}"}

    if not ops.acquire_lock(args.lock_file):
        return EX_OK, {"status": "skipped_locked", "notify": False,
                       "summary": "另一 watchdog 實例持鎖中，跳過本次檢查"}
    try:
        state = load_state(args.state_file)
        out_events: list[dict] = []

        outcome = probe_once(http, args.probe_host, args.port, args.http_timeout)
        if outcome.status == "healthy":
            state.consecutive_failures = 0
            state.last_healthy_ts = time.time()
            state.last_healthy_snapshot = outcome.snapshot
            save_state(args.state_file, state)
            return EX_OK, {"status": "healthy", "notify": False, "summary": "引擎健康"}
        if outcome.status == "degraded_busy":
            # 不累計失敗、不觸發復活；仍持久化狀態檔以保留下次判斷基準
            save_state(args.state_file, state)
            return EX_OK, {"status": "degraded_busy", "notify": False,
                           "summary": outcome.detail}
        # probe_failed：跨執行累積
        state.consecutive_failures += 1
        if state.consecutive_failures < args.fail_threshold:
            save_state(args.state_file, state)
            return EX_OK, {"status": "probe_failed",
                           "consecutive_failures": state.consecutive_failures,
                           "notify": False, "summary": outcome.detail}

        # 達到閾值：先記 death，再復活
        ev = _telemetry_event(EV_DEATH, args.port, state, state.last_pid, None,
                              _mcp_pids(ops.list_engine_processes()),
                              _mcp_pids(ops.list_engine_processes()),
                              outcome.detail)
        out_events.append(ev)
        status, result = revive(state, ops, http, args, engine_exe, out_events)
        result.setdefault("consecutive_failures", 0 if status == "revived" else state.consecutive_failures)
        save_state(args.state_file, state)
        for ev in out_events:
            append_telemetry(args.telemetry_file, ev)
        code = {"revived": EX_REVIVED, "circuit_open": EX_CIRCUIT}.get(
            status, EX_FAIL if status in ("revive_failed", "port_conflict") else EX_OK)
        return code, result
    finally:
        ops.release_lock()


def run_daemon(args: argparse.Namespace, ops: ProcessOps, http: HttpProbe) -> int:
    """常駐循環；SIGINT/SIGTERM 優雅退出。"""
    engine_exe = resolve_exe(args)
    if not engine_exe:
        print(f"[watchdog] 找不到引擎執行檔：{DEFAULT_EXE}", file=sys.stderr)
        return EX_ARGS
    running = True

    def _stop(signum: Any, frame: Any) -> None:
        nonlocal running
        running = False

    import signal
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    print(f"[watchdog] daemon 啟動：port={args.port} interval={args.interval}s", file=sys.stderr)
    while running:
        try:
            code, result = run_once(args, ops, http)
            if result.get("notify"):
                print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
            elif result.get("status") == "degraded_busy":
                print(f"[watchdog] {result['summary']}", file=sys.stderr)
        except Exception as exc:  # 常駐絕不因單次例外退出
            print(f"[watchdog] 例外（忽略續跑）：{exc}", file=sys.stderr)
        deadline = time.time() + args.interval
        while running and time.time() < deadline:
            time.sleep(0.5)
    ops.release_lock()
    print("[watchdog] daemon 結束", file=sys.stderr)
    return EX_OK


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="0-Tokens 引擎看門狗（僅精準復活 Studio，保護 --mcp/--replay）")
    ap.add_argument("--exe", default=None, help="引擎執行檔路徑（預設依 ZERO_TOKENS_EXE／預設路徑）")
    ap.add_argument("--host", default="0.0.0.0", help="啟動用監聽 host")
    ap.add_argument("--probe-host", default="127.0.0.1", help="探針連線 host")
    ap.add_argument("--port", type=int, default=8791, help="Studio port")
    ap.add_argument("--daemon", action="store_true", help="常駐監控循環")
    ap.add_argument("--once", action="store_true", help="單次探針（cron／Task Scheduler 用）")
    ap.add_argument("--interval", type=float, default=60.0, help="daemon 輪詢秒數")
    ap.add_argument("--fail-threshold", type=int, default=2, help="連續失敗判定死亡次數")
    ap.add_argument("--http-timeout", type=float, default=5.0, help="單次 HTTP 探針逾時秒數")
    ap.add_argument("--revive-wait-sec", type=float, default=15.0, help="復活後等待 200 的最長秒數")
    ap.add_argument("--cooldown-sec", type=float, default=30.0, help="兩次復活最小冷卻間隔")
    ap.add_argument("--max-revives-per-hour", type=int, default=5, help="滑動 1 小時熔斷上限")
    ap.add_argument("--confirm-retry-sec", type=float, default=0.0,
                    help=">0 時：第 1 次失敗可在同次 --once 內等待 N 秒重測（預設 0=跨週期累積）")
    ap.add_argument("--reset-circuit", action="store_true", help="人工復歸熔斷狀態")
    exe_dir = os.path.dirname(resolve_exe(argparse.Namespace(exe=None))) or os.getcwd()
    ap.add_argument("--state-file", default=os.path.join(exe_dir, "logs", "watchdog_state.json"))
    ap.add_argument("--telemetry-file", default=os.path.join(exe_dir, "logs", "engine_watchdog_telemetry.jsonl"))
    ap.add_argument("--lock-file", default=os.path.join(exe_dir, "logs", "watchdog.lock"))
    ap.add_argument("--allow-non-windows", action="store_true",
                    help="允許在非 Windows 環境執行（僅供注入式單元測試）")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if sys.platform != "win32" and not args.allow_non_windows and (args.once or args.daemon):
        print(json.dumps({"status": "non_windows", "notify": True,
                          "summary": "看門狗需以 Windows python.exe 執行（WSL /proc 無法安全查 Win32_Process）"},
                         ensure_ascii=False))
        return EX_ARGS

    if args.reset_circuit:
        state = load_state(args.state_file)
        state.circuit_open = False
        state.revive_timestamps_1h = []
        save_state(args.state_file, state)
        print(json.dumps({"status": "circuit_reset", "notify": False,
                          "summary": "熔斷已復歸"}, ensure_ascii=False))
        return EX_OK

    http: HttpProbe = WindowsHttpProbe()
    ops: ProcessOps = WindowsProcessOps(resolve_exe(args) or DEFAULT_EXE)
    if args.daemon:
        return run_daemon(args, ops, http)
    # 預設 --once
    code, result = run_once(args, ops, http)
    # 可選同次重測（--confirm-retry-sec > 0 且第 1 次失敗未達閾值）
    if (args.confirm_retry_sec > 0 and code == EX_OK
            and result.get("status") == "probe_failed"):
        time.sleep(args.confirm_retry_sec)
        code, result = run_once(args, ops, http)
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
