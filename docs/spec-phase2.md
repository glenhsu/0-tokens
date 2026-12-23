# Spec：0-tokens 生態優化第二階段（phase2-diag）—— v1.0 架構師定稿

> **狀態**：`v1.0 架構師定稿`（由 v0.9 Coordinator 草稿一次性修訂定稿，2026-12-24）
> **審訂角色**：架構師與終審官（Antigravity Pro）
> **實作角色**：Coordinator（Hermes）整批交付；本 spec 定稿後架構師僅於 Merge 前進行精簡 diff 終審
> **核准閘門**：Human Gate Owner（主人）最終拍板
> **背景**：第一階段（T1 watchdog／T2 壓縮器／T3 模板日報）已 merge 本地 `main`（`e88c767`，85 tests，基於 `a83f377` 含 W3 drift）；目前 `glenhsu/phase2-diag` 工作樹位於 `720264a`（基於 `a83f377`），須先執行 T0 合併本地 `main`（`e88c767`）。本階段聚焦 **P1 死因深度診斷** 與 **P3 斷鏈清理**；明確排除 P2 UIA（backlog）、多機部署、壓縮 Stage 2。

---

## 實查事實基準（架構師 2026-12-24 實機驗證）

1. **Event Log（Application）**：全歷史共 42 筆 `0-Tokens.exe` 崩潰事件（ID 1000 × 14、ID 1001 × 28），**14/14（100%）皆為同一崩潰簽章**：`ModuleName = tcl86t.dll`（v8.6.2.12）、`ExceptionCode = 0x80000003`（`STATUS_BREAKPOINT`，典型 Tcl_Panic／Tkinter 跨執行緒違規）、`FaultingOffset = 0x00000000000f8bbd`、`Bucket = 2197308031912109629`。每次崩潰固定產生 **3 筆**事件（1× ID 1000 + 2× ID 1001：ReportQueue 與 ReportArchive），共用同一 `ReportId` / `IntegratorReportId` UUID。本機繁中 Windows 的 `.Message` 為繁體中文（`例外狀況代碼：`、`錯誤模組名稱：`），唯有 `.ToXml()` 提供語言無關的結構化 `<EventData>`。
2. **WER 目錄權限現實**：`C:\ProgramData\Microsoft\Windows\WER\ReportArchive` 確有 14 個 `AppCrash_0-Tokens.exe_*` 子目錄（`ReportQueue` 目錄存在但目前為空、`%LOCALAPPDATA%\...\WER` 無檔案），但 `C:\ProgramData\...\ReportArchive\*` 子目錄對非提權使用者（含目前排程帳號 `athing`）**回傳 `Access Denied`**，無法直接讀內部 `Report.wer`；相反地，Event ID 1001 XML **免提權 100% 可讀**且完整內含 WER 簽章（`EventName`、`Bucket`、`HashedBucket`、`P1..P10`、`StorePath`、`ReportId`、`AttachedFiles`）。
3. **Watchdog 遙測與排程現況**：`C:\Users\athing\Desktop\0-Tokens-Portable\logs\` 已有 `engine_watchdog_telemetry.jsonl`、`studio_stdout.log`、`watchdog_state.json`、`watchdog.lock`。實查 telemetry 曾在 3 分鐘內連續寫入 3 筆 `engine_death`（多筆 `pid_before: null`）；目前本機同時存活兩個 `0-Tokens.exe`（Studio PID 7452 與 `--mcp` PID 16604）；Windows 排程 `\0TokensWatchdog` 目前以 `athing` 執行並指向舊 worktree 路徑 `...\opt-0tokens\scripts\engine_watchdog.py`；`procdump` 未安裝、`LocalDumps` 機碼未設定。
4. **T3 日報斷鏈偵測盲點與同名檔案碰撞（重大實查發現）**：
   - `saved_workflows/F9錄製測試_20261222.json`（`ai_edit_policy = "ai_full_edit"`）含 7 條指向 `...\recordings\session_20261222_220020\templates\step_{003,004,018,020,021,023,028}.png` 的失效 `template_path`（實際目錄已改名為 `sess_20261222_220020`），且頂層 `source_session` 亦為 `session_20261222_220020`。
   - **SHA256 碰撞鐵證**：`templates/step_004.png`（`23F46487...`）≠ `recordings/sess_20261222_220020/templates/step_004.png`（`010E125E...`）；`templates/step_021.png`（`722D5A98...`）≠ `recordings/sess_20261222_220020/templates/step_021.png`（`151F0058...`）——兩組完全是不同畫面！
   - 實跑 `main`（`e88c767`）的 `scripts/template_health_cron.py` 發現其 `build_reverse_index()` 僅做 basename 集合比對（把 `sess_*` 混入 `known_files`）且不驗實體路徑，導致實機竟回傳 **`missing_refs: 0`**；而實查 `engine/replay_actions.py`（L261-283）確認引擎會先驗 `Path(ref).is_file()`、失敗再查 `templates/<name>`（造成 `step_004`/`step_021` 靜默誤載他檔）最後只 glob `session_*`（完全不掃 `sess_*`，致其餘 5 檔失效）。

---

## 變更摘要（v0.9 → v1.0）

1. **修正 `crash_probe` 證據面與解析架構（回答重點 #1，高危修正）**：
   - **語言無關 XML 解析＋UTF-8 強制編碼**：改由 PowerShell 輸出 `ToXml()`（強制 `[Console]::OutputEncoding = UTF8`），以 Python `xml.etree.ElementTree` 解析 `<EventData>`，杜絕繁中 Windows 英文正則抽空與 CP950 亂碼。
   - **WER 三層證據降級鏈**：因 `C:\ProgramData\...\WER\ReportArchive\*` 非提權 `Access Denied`，改以 **Event ID 1001 XML 為主來源**、磁碟 `Report.wer`（相容 UTF-16LE BOM 與 `Sig[N].Name/Value` 實際鍵名）與目錄清單為次來源，遇 `PermissionError` 標記 `access_denied` 優雅降級。
   - **去重與歸因簽章升級**：以 `ReportId` / `IntegratorReportId` 合併同次崩潰之 ID 1000＋2× ID 1001（避免 1 次崩潰被算 3 次）；歸因鍵由單一 `exception_code` 升級為 **`(module_name, exception_code, faulting_offset)`** 並附可讀解譯。
   - **補齊 5 大證據缺口**：新增雙觸發源（`watchdog_death` + 增量 `--scan-eventlog` 涵蓋歷史 14 次崩潰與 `--mcp`/`--replay` 崩潰）、帶入 `engine_death` 的 `pid_before`/`uptime_sec`/`last_action` 並做 PID 歸屬比對（`exact_studio` / `mcp_process` / `mismatch`）、補掃 **System Log**（ID 2004 OOM／41／6008）與 `studio_stdout.log` + `.old` Traceback 掃描、連續 `engine_death` 時間窗聚類（防 3 分鐘 3 筆重複產包）、明確 `attribution_status` 分類（含 `unattributed_external_or_clean_exit`）與 `LocalDumps` 唯讀就緒檢查。
   - **修正雙軌實機驗收**：因 `taskkill /F` 絕不產生 Event ID 1000/1001，拆為「軌 A：歷史 Event Log 實機歸因驗證（14 次真實崩潰）」＋「軌 B：人為殺 Studio → 排程端到端診斷包驗證」。
2. **反轉 `ref_fixer` 匹配優先級並補齊 T3 斷鏈偵測缺口（回答重點 #2，致命缺陷修正）**：
   - **反轉規則優先級**：草稿將「同名異目錄 (0.9)」排在「`session_X↔sess_X` (0.7)」之前，會把 F9 的 `step_004.png`/`step_021.png` 錯連至不同 SHA256 的 `templates/` 檔案！定案改為 **4 層分級**：Tier 1 精確路徑前綴改名 `session_X↔sess_X`（`0.95`）＞ Tier 2 `source_session` 改名映射（`0.85`）＞ Tier 3 唯一語意同名異目錄（`0.75`；多候選強制降 `0.0`、`^step_\d+\.png$` 跨目錄上限 `0.5` 須人審）＞ Tier 4 無候選（`0.0`）。
   - **補強 `scripts/template_health_cron.py` 斷鏈偵測（向下相容）**：對含路徑分隔符之 `template_path`/`thumb`/`alt_templates` 先驗實體檔案存在性，並補輸出 `workflow_file`、`raw_ref`、`alt_index`、`reason`，使實機 T3 日報正確抓出 7 斷鏈且 85 既有測試 100% 全綠。
3. **收緊 `ref_fixer --apply` 安全契約至 6 道防線（回答重點 #2）**：
   - 加入 `ai_edit_policy` 閘門（`human_only` 預設拒改，須 `--allow-human-only` 顯式覆寫）；提案綁定 `source_sha256`＋`expected_old_value` 防 TOCTOU 過期篡改＋逐條 `approved` 開關；先備份至 **Windows 檔名安全時間戳**目錄並驗證備份 SHA256；路徑邊界檢查防 Path Traversal；原子寫入＋結構不變性驗證（`len(actions)` 與非目標欄位 100% 不變）＋覆驗失敗自動從備份回滾；嚴禁永久刪除與異動模板 PNG。
4. **解除 Windows P0 陷阱（回答重點 #3）**：
   - 全面禁用檔名／目錄名含冒號 `:` 的 ISO 時間戳（改用 `YYYYMMDDTHHMMSSZ`），避免 `WinError 123`；
   - `crash_probe` 補 `msvcrt` 單實例鎖、原子狀態檔與可注入抽象介面；
   - 明確 Integration 排程註冊與 Merge 後主倉庫路徑切換檢查點，並補齊 `.gitignore`。

---

## 1. Target（專案目標與範圍界定）

1. **T1'｜死因深度診斷（P1）**：在 T1 看門狗「止血」基礎上，建立唯讀、跨觸發源的 `scripts/crash_probe.py`，自動關聯 watchdog `engine_death`、Application Event Log（ID 1000/1001/1002）、WER 簽章、System Log（OOM／異常關機）、行程快照與 `studio_stdout.log` 尾部，產出可歸因診斷包與去重後的 Top 3 死因報告（上線當日即可對歷史 14 次實機崩潰完成歸因，並持續累積 7 天數據支撐根因修復）。
2. **T3'｜斷鏈修復提案器（P3）**：補強 T3 日報的實體路徑斷鏈偵測，建立 `scripts/ref_fixer.py` 消費 T3 日報 JSON（或自掃），依防碰撞優先級產出人審提案（JSON + MD）；`--apply` 採 6 道安全契約（策略閘門、雜湊鎖定、備份驗收、邊界檢查、原子寫入與失敗回滾），精準消除 F9 7 條斷鏈而不誤傷任何工作流或模板。
3. **明確不含**：P2 UIA 元素樹（backlog）、多機部署、壓縮 Stage 2、自動修改 Windows 登錄檔（`LocalDumps` 僅唯讀檢查與建議）。

---

## 2. 執行順序與依賴（修正後 DAG）

```text
[T0 前置分支基底對齊 Gate：merge 本地 main (e88c767)，確認 85 tests 全綠]
        │
        ├─────────────────────────────┐
        ▼                             ▼
[T1' crash_probe.py ＋ tests]   [T3' template_health_cron.py 斷鏈補強
 (完全獨立，純 stdlib)            ＋ ref_fixer.py ＋ tests]（完全獨立）
        │                             │
        └──────────────┬──────────────┘
                       ▼
[Integration：crash_probe 掛 Windows 排程（\0TokensCrashProbe 每 5 分鐘）；
 雙軌實機演練（歷史 EventLog 回填 + 殺 Studio 端到端）；
 F9 實機 T3 日報(7斷鏈) → ref_fixer dry-run → 人審 → apply → T3 日報(0斷鏈)；
 全量 pytest 全綠]
                       │
                       ▼
        [架構師精簡 git diff 終審（最後一次額度）]
                       │
                       ▼
             [主人（Human Gate Owner）拍板合併]
```

### T0｜前置分支基底對齊（動工前必過）
- 將本地 `main`（`e88c767`，已含 `a83f377` W3 drift 與 Phase 1 T1/T2/T3）merge 進 `glenhsu/phase2-diag`。
- 動工前執行 `pytest`，確認既有 **85 passed, 0 failed** 基線完整。
- Commit 粒度：T0（merge commit）、T1'、T3'、Integration（若有 `.gitignore`/設定更新）各獨立 commit。

---

## 3. T1'｜`scripts/crash_probe.py`（純 Python 3.10+ stdlib）

### 3.1 CLI 與執行模式
```bash
python scripts/crash_probe.py --once [--engine-dir <dir>] [--telemetry-file <path>] [--state-file <path>] [--lock-file <path>] [--out-dir <dir>] [--window-sec 300] [--scan-eventlog] [--allow-non-windows]
python scripts/crash_probe.py --scan-eventlog [--days N] [--engine-dir <dir>] [--state-file <path>] [--out-dir <dir>]
python scripts/crash_probe.py --report [--days 7] [--out-dir <dir>] [--report-out <md_path>] [--json]
```
- **預設路徑**（依 `--engine-dir`，預設 `%USERPROFILE%\Desktop\0-Tokens-Portable`）：
  - `--telemetry-file`：`<engine_dir>/logs/engine_watchdog_telemetry.jsonl`
  - `--state-file`：`<engine_dir>/logs/crash_probe_state.json`
  - `--lock-file`：`<engine_dir>/logs/crash_probe.lock`
  - `--out-dir`：`<engine_dir>/logs/crash_diagnosis`
- **平台約束**：主執行環境為原生 Windows `python.exe`。若於 WSL/Linux 未傳 `--allow-non-windows` 執行真實查詢，stdout 輸出 `{"status": "non_windows", "ok": false, ...}` 並 exit `1`。核心流程須透過可注入抽象介面（`EventLogReader`、`SystemLogReader`、`WerReader`、`ProcessSnapshotter`）解耦，確保單元測試跨平台 100% 離線執行。
- **PowerShell 編碼規範**：所有 PowerShell 子行程呼叫必用 `["powershell", "-NoProfile", "-NonInteractive", "-Command", ...]`、開頭強制 `[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $OutputEncoding = [System.Text.Encoding]::UTF8;`，並設 `timeout=30`。

### 3.2 雙觸發源、單實例鎖與冪等狀態
1. **單實例鎖**：`--once` / `--scan-eventlog` 執行前以 `msvcrt.locking` 非阻塞鎖定 `--lock-file`；持鎖衝突時輸出單行 JSON `{"status": "skipped_locked", "new_diagnoses": 0}` 並 exit `0`。
2. **狀態檔（`crash_probe_state.json`，原子寫入 `.tmp` + `os.replace`，損毀時 `.corrupt` 備份重置）**：
   - `processed_death_ts: list[str]`（已處理的 `engine_death` UTC 時間戳，保留最近 500 筆）
   - `last_event_record_id: int`（Application Event Log 增量游標，供 `--scan-eventlog` / `--once` 掃描孤立崩潰）
   - `processed_report_ids: list[str]`（已收錄之 `ReportId` / `IntegratorReportId`，保留最近 500 筆，防 watchdog 與 eventlog 雙源重複建包）
3. **觸發源 A：Watchdog `engine_death` 聚類（`--once` 預設）**：
   - 讀取 `engine_watchdog_telemetry.jsonl`，篩出尚未出現在 `processed_death_ts` 的 `event == "engine_death"` 紀錄。
   - **連環死亡聚類**：若連續多筆未處理 `engine_death` 間隔 ≤ 120 秒且中間未出現 `engine_revived`，合併為單一診斷調查（以首筆為 `death_ts`，另記 `death_events_count`、`death_ts_last`、並保留完整 `watchdog_context`：`pid_before`、`uptime_sec`、`last_action`、`mcp_pids_before`、`detail`），一次將該叢集所有 ts 寫入 `processed_death_ts`。
4. **觸發源 B：增量 Event Log 掃描（`--scan-eventlog`，且 `--once` 亦可啟用或於 `--once` 預設順掃 `EventRecordID > last_event_record_id`）**：
   - 捕獲未經 watchdog 觸發的 `0-Tokens.exe` 崩潰（涵蓋歷史 14 次實機崩潰回填，以及未來 `--mcp` / `--replay` 實例崩潰）。
   - 若事件之 `ReportId` 已被觸發源 A 處理過，直接跳過不重複產包；否則以 `source = "eventlog_orphan"` 產出診斷包並更新 `last_event_record_id`。

### 3.3 證據收集面（全唯讀，單源失敗優雅降級並記 `degraded_sources[]`）
對每次待診斷事件（時間窗 `anchor_ts ± window_sec`，預設 ±300 秒，統一以 UTC `datetime` 比對）：

1. **Application Event Log（ID 1000 / 1001 / 1002，必用 XML 解析）**：
   - 篩選條件：`LogName='Application'`、`Id in (1000, 1001, 1002)`、時間窗內、且 XML / Message 含 `0-Tokens`（不分大小寫）。
   - 以 `xml.etree.ElementTree` 解析 `<System>`（`EventID`, `EventRecordID`, `TimeCreated/@SystemTime`, `Provider/@Name`）與 `<EventData>`：
     - **ID 1000**：抽 `AppName`, `AppVersion`, `ModuleName`, `ModuleVersion`, `ExceptionCode`（統一正規化為 `0x` + 8 碼小寫 hex，如 `0x80000003`）, `FaultingOffset`, `ProcessId`（hex 轉十進位 int）, `ProcessCreationTime`, `AppPath`, `ModulePath`, `IntegratorReportId`。
     - **ID 1001**：抽 `EventName`, `Bucket`, `HashedBucket`, `P1..P10`（`APPCRASH` 時 `P4=ModuleName`, `P7=ExceptionCode`, `P8=FaultingOffset`）, `StorePath`, `ReportId`, `AttachedFiles`（解析布林 `has_mdmp`）。
     - **ID 1002 (`Application Hang`)**：抽具名 `<Data Name=...>` 或無名順序 `<Data>`（`AppName`, `ProcessId`, `HangType`）。
   - **去重與歸因簽章合併**：以 `report_id = IntegratorReportId or ReportId`（無則以 `(event_id, time_sec, module, exc)` 組合鍵）合併同次崩潰之多筆事件為 `crash_signatures[]`，每筆含：
     - `report_id`, `event_name`, `module_name`, `module_version`, `exception_code`, `exception_label`（內建常見 NTSTATUS 對照表，如 `0x80000003 → STATUS_BREAKPOINT (Tcl_Panic / debugbreak)`、`0xc0000005 → ACCESS_VIOLATION`、`0xc0000409 → STACK_BUFFER_OVERRUN`、`0xc00000fd → STACK_OVERFLOW`、`0xe06d7363 → CPP_EXCEPTION`）, `faulting_offset`, `bucket`, `hashed_bucket`, `process_id_int`, `has_mdmp`, `signature_key`（格式：`"<module_name>|<exception_code>|<faulting_offset>"`）。
   - **PID 歸屬比對**：比較 `process_id_int` 與 `watchdog_context.pid_before` / `mcp_pids_before`，標記 `pid_match` ∈ `{"exact_studio", "mcp_process", "unknown_pid_before_null", "mismatch", "not_applicable"}`。

2. **WER 證據（三層降級，絕不因 `Access Denied` 中斷）**：
   - 來源 1（主）：直接從 Event ID 1001 XML 彙整之 WER 簽章（100% 免提權）。
   - 來源 2（次）：掃描 `C:\ProgramData\Microsoft\Windows\WER\{ReportQueue,ReportArchive}` 與 `%LOCALAPPDATA%\Microsoft\Windows\WER\{ReportQueue,ReportArchive}` 下目錄名含 `0-Tokens` 且 `mtime` 落於時間窗之目錄。記錄目錄名與 `mtime`；嘗試以自動偵測編碼（優先 UTF-16LE BOM / UTF-16，次 UTF-8）讀取 `Report.wer`，解析實際鍵位：`EventType`, `FriendlyEventName`, `NsAppName`, `ReportIdentifier`, `Sig[N].Name` / `Sig[N].Value`（轉成 `{name: value}` 映射，抽取 `Fault Module Name`、`Exception Code`、`Exception Offset`）。若遭 `PermissionError`，於該筆標記 `{"dir": ..., "access_denied": true}` 並優雅續行。

3. **System Log 關鍵異常事件（補齊 OOM／睡眠／異常關機歸因）**：
   - 同時間窗查詢 `LogName='System'` 之 `Id in (2004, 41, 42, 107, 6008)`（分別對應 `Resource-Exhaustion-Detector` OOM、異常斷電、睡眠/喚醒、意外關機），抽 `EventID`, `Provider`, `TimeCreated`, 精簡摘錄（≤ 200 字）。查詢失敗優雅降級。

4. **現場行程快照（`Get-CimInstance Win32_Process`）**：
   - 抓所有 `Name` 含 `0-Tokens` 的存活行程：`ProcessId`, `ParentProcessId`, `CommandLine`（識別角色 `studio` / `mcp` / `replay` / `unknown`）, `CreationDate`, `WorkingSetBytes`, `HandleCount`, `ThreadCount`。
   - 明確記錄 `snapshot_ts` 與 `snapshot_lag_sec`（`snapshot_ts - anchor_ts`），避免把死後新復活的 Studio 誤認為死者。

5. **Studio stdout/stderr 尾部（含輪替檔與 Traceback 偵測）**：
   - 讀取 `<engine_dir>/logs/studio_stdout.log` 末 50 行（若現行檔不足 20 行且 `studio_stdout.log.old` 存在，先補讀 `.old` 末尾）。
   - **脫敏規則**：沿用 T1 脫敏原則——對每行保留 `[INFO]`/`[REPLAY]`/`[STEP]`/`[ERROR]`/`Traceback`/`Error:`/`Exception:` 特徵行或截斷末 120 字，並對疑似 `query=`/`text=`/`token=` 等鍵值遮蔽內容；自動設布林 `has_python_traceback`。

### 3.4 診斷包檔案命名與輸出 Schema
- **檔名規範（Windows 安全，禁冒號）**：
  `<out-dir>/<YYYYMMDDTHHMMSSZ>_<source_tag>_<short_id>.json`（例如 `20261223T100315Z_evlog_daf8422e.json` 或 `20261223T151014Z_death_c0a1b2c3.json`）。
- **必填頂層欄位**：
  - `schema_version`: `1`
  - `source`: `"watchdog_death"` | `"eventlog_orphan"`
  - `anchor_ts`（UTC ISO）、`probe_ts`（UTC ISO）、`snapshot_lag_sec`
  - `watchdog_context`（`death_ts`, `death_ts_last`, `death_events_count`, `pid_before`, `uptime_sec`, `last_action`, `mcp_pids_before`, `detail`；孤立事件時為 `null`）
  - `attribution_status`：`attributed_appcrash` | `attributed_apphang` | `attributed_oom_or_system` | `attributed_python_traceback` | `unattributed_external_or_clean_exit`
  - `primary_signature`: 單一主要歸因簽章物件（或 `null`）
  - `crash_signatures[]`（依 `report_id` 去重後的簽章清單）
  - `events[]`（原始結構化 ID 1000/1001/1002 事件清單）
  - `system_events[]`（System Log 2004/41/42/107/6008）
  - `wer`: `{"from_event_1001": [...], "disk_reports": [...], "access_denied_count": int}`
  - `processes`: `{"snapshot_ts": ..., "lag_sec": ..., "instances": [...]}`
  - `stdout_tail`: `{"lines": [...], "has_python_traceback": bool}`
  - `degraded_sources[]`（任何查詢失敗或權限不足的來源與原因）

### 3.5 `--report [--days N]` 匯總報告格式
- 掃描 `<out-dir>/*.json`（預設最近 7 天，依 `anchor_ts` 過濾），對跨診斷包再以 `report_id` 去重防重複統計。
- 計算指標：
  - 總死亡/崩潰數、可歸因數、**可歸因率（`attributed / total`）**、各 `attribution_status` 分佈。
  - **前 3 大死因排行（Top 3）**：依 `signature_key`（`module_name | exception_code | faulting_offset`）分組統計，輸出：排名、模組與位移、例外碼與可讀解譯、出現次數與佔比、WER Bucket、首末發生時間（UTC）、PID 角色分佈（Studio vs MCP）。
  - **診斷就緒檢查（全唯讀）**：檢查 `HKLM:\SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps\0-Tokens.exe` 是否存在；若未設，僅於報告尾端列註「如需進一步抓 minidump 堆疊，可由主人手動啟用 LocalDumps（本工具不自動寫入機碼）」。
- `--once` stdout 僅輸出一行純 JSON（供排程記錄），Exit Codes：`0`＝正常（有或無新診斷包）、`1`＝參數/非 Windows 錯誤。

---

## 4. T3'｜`scripts/ref_fixer.py`（＋`template_health_cron.py` 斷鏈偵測補強，純 stdlib）

### 4.1 前置契約補強：`scripts/template_health_cron.py` 的 `build_reverse_index()`（向下相容）
- **實查問題**：現行 `build_reverse_index()` 僅查 `basename not in known_files`（且把 `sess_*` 混入 `known_files`），導致實機 7 條失效 `template_path` 被誤判為 `missing_refs: 0`。
- **最小補強規範（絕不破壞既有 9 個 `test_template_health_cron.py` 測試）**：
  1. 掃描每個工作流 `actions[i]` 的 `thumb`、`template_path` 及 `alt_templates[j]`（補齊陣列元素斷鏈檢查）。
  2. **斷鏈判定規則（對齊 `engine/replay_actions.py` `resolve_single_template()`）**：
     - 若引用字串含路徑分隔符（`\` 或 `/`）或為絕對路徑：先解析實體路徑（絕對路徑直接檢查、相對路徑相對 `engine_dir` 解析），**只要 `not os.path.isfile(resolved)` 即判為斷鏈**（`reason = "explicit_path_not_found"`），即使其他目錄存在同名檔案亦不得掩蓋（避免靜默 shadowing 錯誤模板）。
     - 若引用字串為裸檔名（不含路徑分隔符）：檢查是否存在於 `templates/` 或 `recordings/<source_session>/templates/` 或 `recordings/session_*/templates/`（以及既有掃描目錄 `known_files` 中對非 `sess_*` 僅靠裸檔名無法被引擎自動找到者標記 `reason = "unresolved_basename"`；注意保留對既有 `test_07_reverse_index_and_missing_refs` 的 100% 相容）。
  3. 每筆 `missing` 保留既有鍵（`template`, `workflow`, `step_idx`, `field`）並向下相容追加：`workflow_file`（JSON 檔名）、`raw_ref`（原始未截斷字串）、`alt_index`（`alt_templates` 為 int，其餘為 `null`）、`reason`。

### 4.2 `scripts/ref_fixer.py` CLI 與輸入模式
```bash
# 預設 --dry-run（全唯讀）：產出提案 JSON + Markdown 人審報告
python scripts/ref_fixer.py --dry-run [--engine-dir <dir>] [--health-json <t3.json>] [--out-proposal <json>] [--out-md <md>] [--min-confidence 0.75]

# 套用模式（嚴格安全契約）：先備份、驗雜湊、寫入並覆驗
python scripts/ref_fixer.py --apply --proposal <proposal.json> [--engine-dir <dir>] [--min-confidence 0.75] [--allow-human-only] [--result-out <apply_result.json>]
```
- `--health-json` 若提供，消費其中的 `missing[]`（若為舊格式缺 `raw_ref`/`workflow_file`，自動由 `saved_workflows/` 回查定位並核對）；若省略，自行以與 4.1 相同規則掃描 `saved_workflows/*.json`（排除 `*.opt.json` 與 `latest.json`）。
- 預設輸出路徑：
  - 提案：`<engine_dir>/reports/ref_fixer_proposal_<YYYYMMDDTHHMMSSZ>.json` 與 `.md`
  - 備份：`<engine_dir>/backups/<YYYYMMDDTHHMMSSZ>/<原檔名>`
  - 套用結果：`<engine_dir>/reports/ref_fixer_apply_<YYYYMMDDTHHMMSSZ>.json`

### 4.3 候選匹配規則與反轉後優先級（解決 `step_004` / `step_021` 碰撞！）

對每條斷鏈（`workflow_file`, `step_idx`, `field`, `alt_index`, `raw_ref`, `source_session`），**嚴格依序嘗試以下 4 層，高優先層命中即停止**：

| 層級 | 規則名稱 | 條件 | Confidence | 預設 `approved` | 新引用格式 |
| :---: | :--- | :--- | :---: | :---: | :--- |
| **Tier 1** | `session_prefix_rename` | `raw_ref` 含路徑區段 `recordings/session_<id>/` 或 `recordings/sess_<id>/`（相容 `\` 與 `/`）；精準互換 `session_<id>` ↔ `sess_<id>` 後目標檔存在且為非空檔案（`size > 0`）且位於 `engine_dir` 內 | **`0.95`** | `true` | 保留原路徑風格（原為絕對路徑則寫絕對路徑，確保 `replay_actions.py` 第一優先 `Path(ref).is_file()` 命中且避開 `templates/` 同名 shadowing） |
| **Tier 2** | `source_session_rename` | 工作流頂層 `source_session` 為 `session_<id>` 或 `sess_<id>`，互換後 `<engine_dir>/recordings/<mapped>/templates/<basename>` 存在且非空 | **`0.85`** | `true` | 寫入完整實體路徑（防 `replay_actions.py` 不掃 `sess_*` 與防 `templates/` shadowing） |
| **Tier 3a** | `unique_semantic_basename` | 在所有掃描目錄（`templates/`、`recordings/{session_*,sess_*}/templates/`）中搜尋同 basename：**僅唯一命中 1 檔**、且檔名**不符合**通用序號樣式 `^step_\d+\.png$`（不分大小寫） | **`0.75`** | `true` | 若位於 `templates/` 可用 basename，位於 `recordings/` 用完整實體路徑 |
| **Tier 3b** | `generic_step_basename_manual` | 僅唯一命中 1 檔，但檔名符合 `^step_\d+\.png$` 且與原引用跨不同目錄（極易張冠李戴） | **`0.50`** | **`false`**（須人工覆核） | 列候選路徑於提案供人工參考，預設不套用 |
| **Tier 4a** | `ambiguous_multiple_candidates` | 同 basename 命中 **≥ 2 檔**（如 `step_004.png` 同存於 `templates/` 與 `sess_*/templates/` 而非 Tier 1/2 命中） | **`0.0`** | **`false`** | 列出全部候選路徑，**強制人工裁決** |
| **Tier 4b** | `no_candidate` | 全掃描目錄無任何同名檔 | **`0.0`** | **`false`** | 列人工重剪處理 |

- **額外提示（唯讀不改）**：若目標工作流頂層 `source_session` 指向已改名目錄，僅寫入提案的 `advisory_notes[]` 提醒，**不修改頂層 `source_session` 或任何步驟結構**。

### 4.4 `--apply` 六道安全契約（零妥協）

1. **契約 1｜`ai_edit_policy` 策略閘門**：
   - 讀取目標工作流 JSON 之 `ai_edit_policy`（缺省視為 `"human_only"`）。
   - 若為 `"human_only"` 且未傳 `--allow-human-only` → **整檔跳過拒絕修改**（`status = "skipped_policy_human_only"`），記錄於 `apply_result.json`（不改檔、不報錯崩潰，但若全體零套用且有被拒項目回傳明確非零碼或摘要警示）。
2. **契約 2｜提案指紋鎖定與 TOCTOU 防護**：
   - `--dry-run` 產出之 `proposal.json` 必須為每個受影響工作流寫入 `source_sha256`（套用前原檔 SHA256），且每條 repair 必填 `workflow_file`、`step_idx`、`field`（限 `{"thumb", "template_path", "alt_templates"}` 白名單）、`alt_index`、`expected_old_value`、`proposed_new_value`、`confidence`、`rule`、`approved`（bool）。
   - `--apply` 動筆前必驗：
     - (a) 目標檔案現時 SHA256 == `proposal.files[wf].source_sha256`（不符 → 立即中止該檔 `aborted_source_modified`，防覆蓋人工新改動）；
     - (b) `actions[step_idx][field]`（或 `alt_templates[alt_index]`）現時值 == `expected_old_value`（不符 → 中止該檔 `aborted_value_mismatch`）；
     - (c) 僅套用 `approved is True` 且 `confidence >= min_confidence`（預設 `0.75`）之條目；人工可在 `--apply` 前手動編輯 `proposal.json` 把任一條改為 `"approved": false` 即精準排除。
3. **契約 3｜路徑邊界與目標實檔雙重驗證**：
   - 每條待套用的 `proposed_new_value` 經 `os.path.realpath()` 正規化後，必須嚴格位於 `os.path.realpath(engine_dir)` 之內（**防 Path Traversal `..` 越界**），且此刻必須為真實存在之非空檔案（`os.path.isfile` 且 `size > 0`）。任一條不通過 → 該檔不套用。
4. **契約 4｜備份先行＋備份 SHA256 校驗（Windows 安全時間戳）**：
   - 備份路徑：`<engine_dir>/backups/<YYYYMMDDTHHMMSSZ>/<workflow_file>`（絕不含 `:`，碰撞加 `_1` 尾綴）。
   - `shutil.copy2` 複製後立即重算備份檔 SHA256，必須嚴格等於 `source_sha256`。**任何備份建立失敗或 SHA256 不符 → 立即中止，絕不修改任何目標檔！**
5. **契約 5｜原子寫入＋結構不變性檢查＋失敗自動回滾**：
   - 於記憶體套用該檔全部合格 repairs 後，寫盤前執行**結構不變性驗證**：
     - 頂層鍵集合與非 `actions` 欄位 100% 深度相等；
     - `len(actions)` 與每一步之 `type` 序列 100% 相同；
     - 除明確 repair 清單指定的 `(step_idx, field[, alt_index])` 外，其餘所有步驟與欄位 100% 深度相等；
     - 所有修改後的路徑均存在於磁碟。
   - 寫入同目錄暫存檔 `<workflow_file>.ref_fixer.tmp`（UTF-8、`indent=2`、`ensure_ascii=False`）→ `fsync` → `os.replace` 原子替換目標檔。
   - 寫入後立即重讀目標檔驗證合法 JSON 與全部新引用路徑存在；若任一步驟拋錯或覆驗失敗 → **立刻以 `shutil.copy2` 從備份還原至暫存檔再 `os.replace` 回滾**，於 `apply_result.json` 記錄 `rolled_back: true`。
6. **契約 6｜零永久刪除＆模板唯讀保證**：
   - 程式碼全程禁止呼叫 `os.remove` / `os.unlink` / `shutil.rmtree` / `Path.unlink`（暫存檔統一由 `os.replace` 消費，不留孤立檔）。
   - 所有模板 PNG 檔案全程唯讀（單元測試以 SHA256 鎖死前後一致）。
- **Exit Codes**：`0`＝成功（dry-run 完成或 apply 全數合格項成功）；`1`＝參數錯誤／找不到提案；`2`＝任一檔案驗證失敗、備份失敗、策略全拒或觸發回滾。

---

## 5. Constraints（技術與治理約束）

1. **純 stdlib**：`scripts/crash_probe.py` 與 `scripts/ref_fixer.py` 僅使用 Python 3.10+ stdlib（T1' 允許 `subprocess` 呼叫 Windows 內建 PowerShell）；`scripts/template_health_cron.py` 維持既有依賴不新增套件。
2. **鐵律繼承（`AGENTS.md`）**：
   - 工作流 JSON 零污染（`--dry-run` 全唯讀；`--apply` 受 6 道契約與 `ai_edit_policy` 約束）；
   - 繁中註解、型別標註、JSON stdout 單行純淨（進度訊息寫 stderr）；
   - 禁止永久刪除 API；
   - 視覺邊界：全程不向架構師傳送截圖。
3. **鬆耦合邊界**：
   - `crash_probe` 與 `engine_watchdog` 排程獨立（`\0TokensCrashProbe` 每 5 分鐘，不共用行程）；
   - `ref_fixer` 與 `template_health_cron` 透過 T3 日報 JSON 檔案交接（同時支援獨立自掃）。
4. **`.gitignore` 補齊**：補列 `crash_probe_state.json`、`crash_diagnosis/`、`backups/`、`ref_fixer_proposal*.json`、`ref_fixer_proposal*.md`、`ref_fixer_apply*.json`、`apply_result.json`。
5. **排程路徑治理（實機備忘）**：Integration 註冊 `\0TokensCrashProbe` 排程（每 5 分鐘、Windows `python.exe`、`--once`）驗證通過後，於交付摘要明註排程指向路徑，並提醒主人於最終 merge 後將 `\0TokensWatchdog` 與 `\0TokensCrashProbe` 統一指向主倉庫 `D:\OrcaWorkspace\0-tokens\scripts\`，避免日後刪 worktree 致排程失效。
6. **測試總量**：全量 `pytest` 100% 通過（基線 **85** ＋ T1' **≥12** ＋ T3' **≥12** ＋ T3 補強測試 **≥2** ＝ **≥111 tests**）。

---

## 6. 高危盲點登記表（High-Risk Blind Spots Registry）

| 編號 | 等級 | 盲點描述 | 若忽略的後果 | 本 Spec v1.0 定案緩解 |
| :--- | :---: | :--- | :--- | :--- |
| **P2-HR-1** | **P0** | **`ref_fixer` 匹配優先級顛倒＋`step_004`/`step_021` SHA256 碰撞** | F9 兩條斷鏈會被錯連至 `templates/` 下完全不同畫面的舊圖，靜默毀掉工作流 | 改為 4 層優先級：Tier 1 `session_X↔sess_X`（`0.95`）最高；多候選降 `0.0`、`^step_\d+\.png$` 跨目錄上限 `0.5` |
| **P2-HR-2** | **P0** | **T3 日報現行實作在實機回傳 `missing_refs: 0`** | `ref_fixer --health-json` 吃進空清單，實機 F9 7 斷鏈完全修不到 | 補強 `template_health_cron.py` `build_reverse_index()` 驗證顯式路徑存在性與 `alt_templates`，並輸出 `raw_ref`/`workflow_file` |
| **P2-HR-3** | **P0** | **繁中 Windows Event Log `.Message` 語系＋`ReportArchive` 非提權 `Access Denied`** | 英文正則抽不出模組與例外碼；直接開 `Report.wer` 全部 `PermissionError` 失敗 | 一律解析 Event Log `.ToXml()` `<EventData>`（強制 PowerShell UTF-8）；WER 以 Event ID 1001 為主來源、磁碟 `Report.wer`（UTF-16LE + `Sig[N]`）優雅降級 |
| **P2-HR-4** | **P0** | **Windows 檔名非法字元 `:`（`<ISO-ts>.json`、`backups/<ISO-ts>/`）** | 實機寫入診斷包與備份目錄瞬間拋 `WinError 123` 崩潰 | 全面採用無冒號檔名安全格式 `YYYYMMDDTHHMMSSZ` |
| **P2-HR-5** | **P0** | **1 次崩潰＝3 筆 Event Log（1000 + 2×1001）＋單一 `exception_code` 歸因不足** | Top 3 統計灌水 3 倍；不同模組同例外碼（如 `0xc0000005`）混為一談無法對症下藥 | 以 `ReportId`/`IntegratorReportId` 跨事件去重；歸因鍵採 `(module_name, exception_code, faulting_offset)` |
| **P2-HR-6** | **P0** | **實機驗收陷阱：`taskkill /F` 絕不產生 Event ID 1000/1001** | 若僅靠「殺 Studio」驗收，永遠驗不到真實 Event Log 抽取與 Top 3 歸因 | 採雙軌實機驗收：軌 A `--scan-eventlog --days 7` 實抓現存 14 次 `tcl86t.dll` 崩潰；軌 B 殺 Studio 驗證排程端到端與 `unattributed_external_or_clean_exit` |
| **P2-HR-7** | **P1** | **`ref_fixer --apply` 缺 `ai_edit_policy`、TOCTOU 雜湊鎖與失敗回滾** | 可能誤改 `human_only` 工作流、覆蓋新編輯、或半途寫壞工作流 JSON | 6 道安全契約：`human_only` 預設拒改、`source_sha256` + `expected_old_value` 校驗、路徑邊界檢查、備份 SHA256 驗收、結構不變性檢查＋原子寫入＋自動回滾 |
| **P2-HR-8** | **P1** | **3 分鐘連環 `engine_death` 風暴＋cron 並發競爭** | 重複觸發多次 PowerShell 查詢、重複產包、狀態檔損毀 | `msvcrt` 非阻塞單實例鎖＋120s 連環 `engine_death` 聚類＋原子狀態檔 |

---

## 7. Acceptance（可量化驗收標準）

### T0 驗收
- [ ] `glenhsu/phase2-diag` 已 merge 本地 `main`（`e88c767`），工作樹乾淨。
- [ ] 動工前 `pytest` 全綠（**85 passed, 0 failed**）。

### T1' 驗收（`scripts/crash_probe.py` + `tests/test_crash_probe.py`）
- [ ] **單元測試（≥ 12 案例，全綠）**：
  1. Event ID 1000 XML 解析（含繁中路徑、hex `ProcessId` 轉 int、正規化 `ExceptionCode`）；
  2. Event ID 1001 XML 解析（抽取 `EventName`/`Bucket`/`P4`/`P7`/`P8`/`ReportId`/`has_mdmp`）；
  3. Event ID 1002 XML 解析（具名與無名順序 `<Data>` 皆可解析）；
  4. 同次崩潰 1× ID 1000 + 2× ID 1001 依 `ReportId` 去重合併（計數 == 1，非 3）；
  5. WER `Report.wer` UTF-16LE BOM＋`Sig[N].Name/Value` 解析，以及 `PermissionError` 優雅降級標記 `access_denied`；
  6. System Log（ID 2004 OOM）與 `studio_stdout.log`（含 `.old` 補讀與 Traceback 偵測＋脫敏）；
  7. PID 歸屬比對（`exact_studio`、`mcp_process`、`unknown_pid_before_null`、`mismatch`）；
  8. 連環 `engine_death`（≤120s 無 `engine_revived`）聚類為單一診斷包；
  9. 冪等 no-op（二次 `--once` 不重複產包）＋ 跨源 `ReportId` 去重；
  10. `msvcrt` 鎖衝突 → `skipped_locked`（exit 0）與損毀狀態檔 `.corrupt` 復原；
  11. 查詢失敗降級路徑（Event Log / Process 查詢拋錯仍產出含 `degraded_sources` 之診斷包）；
  12. `--report` 依 `(module_name, exception_code, faulting_offset)` 分組排序 Top 3 與可歸因率計算，且檔名不含冒號 `:`。
- [ ] **雙軌實機驗收**：
  - **軌 A（真實崩潰歸因）**：執行 `crash_probe.py --scan-eventlog --days 7` ＋ `--report --days 7`，成功擷取本機現存 `0-Tokens.exe` 崩潰（歸因出 `tcl86t.dll | 0x80000003 | 00000000000f8bbd`，單次崩潰無重複 3 倍計數），輸出結構化 Top 3 報告。
  - **軌 B（排程端到端）**：註冊 `\0TokensCrashProbe`（每 5 分鐘），精準終止 Studio PID（不動 `--mcp`）→ watchdog 記 `engine_death` 並復活 → 5 分鐘內（或觸發排程）產出對應診斷包 JSON，含 `watchdog_context`、`processes` 與 `attribution_status: "unattributed_external_or_clean_exit"`，且 `--mcp` 存活未受影響。

### T3' 驗收（`scripts/template_health_cron.py` 補強 + `scripts/ref_fixer.py` + `tests/test_ref_fixer.py`）
- [ ] **單元測試（≥ 14 案例，全綠：T3 補強 ≥2 + ref_fixer ≥12）**：
  1. `template_health_cron.py` 顯式路徑失效必檢出斷鏈（即使他目錄存在同名檔），且補齊 `alt_templates`、`raw_ref`、`workflow_file`，既有 9 測試零破壞；
  2. Tier 1 `session_X↔sess_X` 命中（`confidence == 0.95`），且當 `templates/` 存在同名異圖衝突檔（模擬 `step_004.png`/`step_021.png`）時，**正確選中 `sess_X` 而絕不誤連 `templates/`**；
  3. Tier 2 `source_session` 改名映射命中（`confidence == 0.85`）；
  4. Tier 3a 唯一語意同名檔命中（`confidence == 0.75`）；
  5. Tier 3b 通用 `step_NNN.png` 跨目錄僅降級為 `0.50` 且 `approved == false`（預設不套用）；
  6. Tier 4a 多候選歧義降為 `0.0` 且 `approved == false`；Tier 4b 無候選降為 `0.0` 不動；
  7. `--dry-run` 全唯讀（原工作流與所有 PNG SHA256 100% 不變）；
  8. `ai_edit_policy == "human_only"` 預設拒改，`--allow-human-only` 始放行；
  9. TOCTOU 防護：原檔在 dry-run 後被異動（`source_sha256` 不符）或 `expected_old_value` 不符 → 中止不套用；
  10. 路徑邊界防護：`proposed_new_value` 指向 `engine_dir` 外（`..` traversal）或目標不存在 → 拒絕套用；
  11. 備份先行＋備份失敗中止（不改原檔）＋備份目錄無冒號 `:`；
  12. 原子寫入＋結構不變性檢查＋覆驗失敗自動從備份回滾，且 `alt_templates` 按 `alt_index` 精準替換；
  13. 套用後重跑 T3 `build_reverse_index()` → `missing == []`（歸零）且所有模板 PNG SHA256 不變。
- [ ] **實機演練**：
  1. 實跑補強後的 `template_health_cron.py --json-out ...` → 確認正確揪出 F9 的 **7 條斷鏈**；
  2. `ref_fixer.py --dry-run --health-json <t3.json>` → 產出提案 JSON + MD，7 條全為 Tier 1（`0.95`）且 `step_004.png`/`step_021.png` 皆指向 `sess_20261222_220020`（非 `templates/`）；
  3. **人審確認後**執行 `ref_fixer.py --apply --proposal <proposal.json>` → 驗證備份落地＋7 條新路徑全部存在＋`F9錄製測試_20261222.json` 步驟數維持 28 且結構零污染；
  4. 重跑 T3 日報 → 確認 **`missing_refs == 0`**。

### 專案級 Merge Gate
- [ ] 全量 `pytest` 100% 通過（基線 85 ＋ 新增 ≥ 26 ＝ **≥ 111 passed, 0 failed**）。
- [ ] 交付摘要遵循 `AGENTS.md` 鐵律 #5：變更檔案清單＋各 Task commit hash＋pytest 結果＋T1' 雙軌實機輸出摘要＋T3' F9 修復前後 T3 日報 `missing_refs` 對照（**不傳截圖、不傾倒整段 log**）。
- [ ] 經架構師精簡 `git diff` 終審 `APPROVED` → 送交主人（Human Gate Owner）最終拍板合併。

---

## 8. T4｜根因緩解軌（主人 2026-12-24 指令：遇到崩潰就修理到好）

> 目標升級：P1 從「歸因報告」擴充為「數據 → 假說 → 緩解 → 實證」。引擎閉源（PyInstaller/tkinter），緩解在環境與工作流層落地。

1. **證據先行**：以 T1' `--scan-eventlog` 回填歷史 14 次＋watchdog telemetry `last_action`/`uptime` 關聯，建立「死前最後動作」分布表（已知簽章：`tcl86t.dll | 0x80000003 | 00000000000f8bbd`＝Tcl_Panic／Tkinter 跨執行緒）。
2. **假說驗證**：若死亡集中於特定操作（如剪貼簿收割、截圖、replay 高負載），針對性重現 2-3 次（人工觸發同操作），確認簽章一致。
3. **緩解落地（依假說擇一或併用）**：
   - 工作流層：改寫高風險操作步驟（如收割改走 UIA/鍵盤路徑、降低同窗截圖頻率）；
   - 環境層：引擎行程環境變數/相容性設定（不寫登錄機碼）；
   - 節奏層：高風險操作前後加 `wait` 間隔（壓縮器輸出 .opt.json 套用）。
4. **實證驗收**：緩解上線後 `crash_probe --report` 對比基線（日均 14 次）——目標 7 天窗口日均崩潰 **≤2 次**且 watchog 復活時間維持 ≤15s；若假說證偽，換下一假說（數據不說謊，不硬湊）。
5. T4 為持續軌（7 天數據），不阻塞本 spec 的 T1'/T3' merge——merge 後以日報追蹤，首次複查於 7 天後。
