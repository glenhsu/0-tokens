# Spec：0-tokens 生態優化專案（v1.0 架構師定稿）

> **狀態**：`v1.0 架構師定稿`（由 v0.9 Coordinator 草稿一次性修訂定稿，2026-12-23）
> **審訂角色**：架構師與終審官（Antigravity Pro）
> **實作角色**：Coordinator（Hermes）整批交付；本 spec 定稿後架構師僅於 Merge 前進行精簡 diff 終審
> **核准閘門**：Human Gate Owner（主人）最終拍板

---

## 變更摘要（v0.9 → v1.0）

1. **補齊前置阻塞閘門（新增 T0）**：實查工作樹發現 `glenhsu/opt-0tokens`（HEAD `08c63db`）尚未合併 `main`（`19c3dec`），缺少 `AGENTS.md`、`scripts/check_templates.py`、`scripts/telemetry_schema.json` 與 `tests/test_{coord_convert,ai_handoff,action_verifier,policy_gate}.py`；且本分支根目錄存在同名異義的 `check_templates.py`（座標筆記檢查器）。已增設 **T0 分支基底對齊 Gate** 並鎖定 T3 僅載入 `scripts/check_templates.py`。
2. **解除 `telemetry.jsonl` Schema 衝突（高危修正）**：`main` 的 `scripts/telemetry_schema.json` 採 `additionalProperties: false` 與嚴格 `event` enum（僅限 `ai_handoff`/`recovery_*`）。T1 改寫入獨立檔案 **`engine_watchdog_telemetry.jsonl`**，避免破壞既有 `ai_handoff_rescue.py` 校驗與測試。
3. **重構 T1 看門狗行程判別與復活狀態機**：補齊四重正負向行程判別（硬排除 `--mcp`/`--replay`、Port 佔用 + 命令列雙重正驗、PID+CreationDate 防復用、`taskkill /PID /T /F` 禁 `/IM`）、重播中 `degraded_busy` 防腰斬、`--once` 跨執行持久化狀態檔＋單實例鎖、1 小時復活熔斷（Circuit Breaker）、Windows `DETACHED_PROCESS`（禁 `stdout=PIPE` 死鎖）、`uptime`/`last_action` 真實來源與明確 Exit Code 合約。
4. **收緊 T2 壓縮規則邊界與控制流保護（高危修正）**：
   - 實查 `F9錄製測試_20261222.json` 含連按 2x `backspace`、5x `left`、2x `enter`，將草稿最危險的 R5「完全相同去重」改為**嚴格白名單冪等去重**（僅限 `window_action(focus)` 與靜態 `set_var(set)`，明文禁止去重 `key_combo`/`click`/`type_text`/`scroll`/`wait`/`wait_stable`）。
   - 釐清 `mouse_move` 不存在於現行 19 種步卡、嚴禁誤刪 `hover`，並補上 `delay_ms` 延遲守恆。
   - 補上 `if_image`（`goto_step`/`else_goto_step`/`skip_next`）與 `*_block` barrier 保護與跳轉索引重算。
   - `step_mapping` 獨立輸出至 `<原名>.opt.report.json`，確保 `<原名>.opt.json` 維持純淨 v2 工作流 Schema。
   - 誠實拆分「整體優化管線 50%+ 長期目標」與「Stage 1 純保守規則可量化驗收指標」，避免為了硬湊壓縮率犧牲成功率。
5. **修正 T3 依賴、截圖來源與偏白防誤報**：修正 DAG 使 T1/T2/T3 開發與單元測試可完全平行（僅整合排程可選掛接 T1）；補齊截圖取得與**鎖屏/黑屏 `ABORTED_INVALID_SCREEN` 熔斷**（防鎖屏時把全數健康模板誤判停用）、補 `stddev < 2.0`/高白像素比自檢、同時掃描 `session_*/templates` 與 `sess_*/templates`（因應引擎 `/api/sessions` 改名繞道）、反查 `saved_workflows/*.json` 引用清單與死路徑；明確分層 `cv2`/`numpy` 依賴。
6. **全面量化驗收標準與高危盲點登記表**：每個 Task 均明定可自動驗證的數值門檻、單元測試案例下限、SHA256 零污染檢查與演練指令。

---

## 1. Target（專案目標與範圍界定）

解決 0-tokens 生態三大痛點：
1. **引擎高可用（T1）**：閉源 Windows 引擎 `0-Tokens.exe` Studio 模式會隨機死亡（單日實測 14 次，重播中與閒置皆發生）；建立精準看門狗於單一監控週期內偵測並復活 Studio，同時 **0 誤殺 `--mcp` 實例**、**0 腰斬進行中重播**。
2. **工作流純規則壓縮（T2，優化管線 Stage 1）**：針對 F9 錄製產生的冗長步驟，建立保守、可關閉、原檔零污染的確定性壓縮器與步驟映射表。
   - **目標分層聲明**：整體工作流優化管線（Stage 1 純規則 + 未來 Stage 2 編輯序列/語意折疊）的長期北極星目標為壓縮 50%+ 且成功率不降；**本專案僅交付 Stage 1 純保守規則層**，核心原則為 **「零誤傷優先於高壓縮率」**，絕不為湊數放寬風險規則。
3. **模板健康常態監控（T3）**：自動化每日模板體檢，產出含風險分級、工作流引用反查與停用/重剪建議的 Markdown 日報，杜絕偏白模板（如 `step_021.png`）反覆誤命中。

---

## 2. 執行順序與依賴（修正後 DAG）

```text
[T0 前置分支基底對齊 Gate]
        │
        ├──────────────────┬──────────────────┐
        ▼                  ▼                  ▼
  [T1 引擎看門狗]     [T2 純規則壓縮器]   [T3 模板健康排程]
  (最高優先，獨立)     (完全獨立，可平行)   (核心邏輯獨立，可平行)
        │                  │                  │
        └──────────────────┴────────┬─────────┘
                                    ▼
                    [Integration 整合演練與報告驗收]
                    (T3 可選串接 T1 健康狀態；全套 pytest)
                                    │
                                    ▼
                    [Architect 精簡 Diff 終審]
                                    │
                                    ▼
                    [Human Gate Owner 拍板合併]
```

### T0｜前置分支基底對齊（動工前必過閘門）
- **背景問題**：`glenhsu/opt-0tokens` 目前自 `167a5ed` 分出（僅含 `coord.py`、`drift_check.py`、根目錄 `check_templates.py`、`scripts/preflight_coord.py` 與 21 個 `test_coord*.py` 測試）；而 `main`（`19c3dec`）已合入 `AGENTS.md`、`scripts/check_templates.py`（OpenCV 體檢腳本）、`scripts/coord_convert.py`、`scripts/ai_handoff_rescue.py`、`scripts/policy_gate.py`、`scripts/action_verifier.py`、`scripts/mcp_0t_gateway.py` 與 34 個 `tests/test_*.py`。
- **必要處置（二擇一，執行前須確認無檔案衝突）**：
  1. **推薦**：將 `main`（`19c3dec`）merge 進 `glenhsu/opt-0tokens`（兩邊修改檔名經確認無覆蓋衝突，僅需注意根目錄 `check_templates.py` 與 `scripts/check_templates.py` 並存），使單一工作樹同時擁有 `AGENTS.md`、`scripts/check_templates.py` 與全套 55 個既有測試（21 + 34）。
  2. **備選**：另基於 `main` 建立分支承載 T1/T2/T3（若主人不欲於本 PR 同時夾帶 `coord.py` 分支提交）。
- **模組隔離鐵律**：T3 載入 `scripts/check_templates.py` 時，必須以檔案路徑明確載入（`importlib.util.spec_from_file_location` 指向 `scripts/check_templates.py`），**禁止**裸 `import check_templates` 以免誤載根目錄的座標筆記檢查器。
- **Commit 規範**：若選方案 1，T0 合併為獨立 merge commit；其後 T1、T2、T3 **各佔 1 個獨立 commit**（含各自腳本與對應單元測試），禁止混成單一巨型 commit。

---

## 3. 詳細規格（Change）

### T1｜`scripts/engine_watchdog.py`——引擎看門狗（最高優先）

#### 3.1 執行環境與引擎路徑解析
- **支援環境**：原生 Windows Python 3.10+（主執行環境）。若偵測到在 WSL/Linux 下執行，明確報錯提示需透過 Windows `python.exe` 執行（因 WSL `/proc` 無法安全檢查 Windows `Win32_Process` 與 TCP OwningProcess），或僅在單元測試透過注入抽象介面執行。
- **引擎執行檔解析順序**（與 `scripts/run_0tokens.ps1` 對齊，找不到立即 exit 1，不猜測）：
  1. CLI 參數 `--exe <path>`
  2. 環境變數 `ZERO_TOKENS_EXE`
  3. 預設路徑 `%USERPROFILE%\Desktop\0-Tokens-Portable\0-Tokens.exe`
- **預設監控參數**：
  - `--host 0.0.0.0`（啟動用）、`--probe-host 127.0.0.1`（探針連線用）、`--port 8791`
  - `--interval 60`（`--daemon` 輪詢秒數）
  - `--fail-threshold 2`（連續失敗判定死亡次數）
  - `--http-timeout 5.0`（單次 HTTP 探針逾時秒數）
  - `--revive-wait-sec 15.0`（重啟後等待 `/api/record/status` 回 200 的最長秒數，每秒輪詢一次）
  - `--cooldown-sec 30.0`（兩次復活最小冷卻間隔）
  - `--max-revives-per-hour 5`（滑動 1 小時視窗熔斷上限）
  - `--state-file <path>`（預設 `<exe_dir>/logs/watchdog_state.json`）
  - `--telemetry-file <path>`（預設 `<exe_dir>/logs/engine_watchdog_telemetry.jsonl`）
  - `--lock-file <path>`（預設 `<exe_dir>/logs/watchdog.lock`）

#### 3.2 健康探針與「重播中防腰斬」機制
每次檢查依序執行：
1. **主探針**：`GET http://<probe-host>:<port>/api/record/status`（timeout = `--http-timeout`）。
   - **健康條件**：HTTP 200 且回應 body 為合法 JSON dict（含 `running` 或 `state` 鍵）。
   - **健康快照快取**：主探針成功時，順手呼叫 `GET /api/replay/status`（timeout = 2.0s，失敗不影響健康判定），將精簡快照寫入 `state.last_healthy_snapshot`：
     - `record_state`: `state`, `session_id`, `action_count`
     - `replay_running`: bool
     - `replay_last_logs`: 最後 3 條 log，每條截斷至 ≤ 200 字元（**脫敏規則**：遮蔽 `query` 變數原文或僅保留 `[INFO]`/`[REPLAY]`/`[STEP]` 前綴與最後 120 字，避免私密 prompt 進遙測檔）
   - 重置 `consecutive_failures = 0`，更新 `last_pid`、`last_pid_create_time`、`last_healthy_ts`。
2. **次探針（重播中防誤殺）**：若主探針逾時或連線異常，立即追加探查 `GET /api/replay/status`（timeout = `--http-timeout`）：
   - 若回 HTTP 200 且 `running == true` → 判定為 **`degraded_busy`**（引擎忙碌中但存活）：**不增加 `consecutive_failures`、不觸發復活**，僅記錄一筆 `status="degraded_busy"`。
   - 若次探針亦失敗（連線拒絶、逾時、非 200、零位元組斷線）→ `consecutive_failures += 1`。
3. **跨執行狀態一致性（`--once` vs `--daemon`）**：
   - `--once` 必須先取得單實例排他鎖（`msvcrt.locking` 非阻塞鎖定 `--lock-file`；若鎖已被 `--daemon` 或另一 cron 佔用，立刻輸出 `{"status": "skipped_locked", "notify": false}` 並 exit 0）。
   - 讀取 `--state-file`（不存在則初始化；檔案損毀則備份 `.corrupt` 並重置為乾淨狀態，不崩潰）。
   - 更新 `consecutive_failures` 並以「寫暫存檔 + `os.replace`」原子寫回 `--state-file`。
   - 當 `consecutive_failures >= fail_threshold` 時，進入復活程序（3.3）；未達閾值則輸出 `{"status": "probe_failed", "consecutive_failures": N, "notify": false}` 並 exit 0。
   - 可選提供 `--confirm-retry-sec <N>`（預設 0＝依跨週期狀態檔累積；若設 >0 且第 1 次失敗，可在同次 `--once` 內等待 N 秒重測一次以達閾值）。

#### 3.3 行程判別與安全復活程序（核心安全設計）
**目標**：僅清理綁定目標 Studio Port 的僵死實例，**100% 保護 `--mcp` 與 `--replay` 實例，嚴禁使用 `taskkill /IM` 或依檔名全殺。**

1. **列舉候選行程**（透過 PowerShell `Get-CimInstance Win32_Process` 輸出 JSON + `Get-NetTCPConnection -LocalPort <port> -State Listen` 或 `netstat -ano`）：
   - 每筆行程記錄必須取得：`ProcessId`、`ParentProcessId`、`Name`、`ExecutablePath`、`CommandLine`、`CreationDate`。
2. **四重判別規則（計算 `studio_targets` 與 `protected_mcp_pids`）**：
   - **Rule A（硬保護白名單，最高優先）**：凡 `CommandLine` 符合獨立參數 token `(?:^|\s)--mcp(?:\s|$)` 或 `(?:^|\s)--replay(?:\s|$)`（不分大小寫）者，加入 `protected_pids`；**無論任何情境（即使意外出現在其他查詢結果），絕對禁止終止！**
   - **Rule B（Port 監聽正向匹配）**：取得正在監聽目標 `<port>` 的 `OwningProcess` PID；若其 `Name` 符合引擎二進位（`0-Tokens.exe`，或與 `--exe` 同檔名），且該 PID 不在 `protected_pids`，加入 `studio_targets`。
     - *防護*：若佔用 `<port>` 的是**非引擎行程**（例如其他程式佔了 8791），**禁止殺該無關行程**！立即中止復活、寫入 `event="engine_port_conflict"`、`notify=true` 並 exit 2。
   - **Rule C（半死殘留 Studio 正向匹配）**：若某行程 `Name` 符合 `0-Tokens.exe`（且 `ExecutablePath` 與 `--exe` 正規化路徑相同，或未指定路徑比對檔名），且其 `CommandLine` 明確包含 `--port <target_port>`（獨立參數匹配），且**不在 `protected_pids`**，加入 `studio_targets`（涵蓋已掉 port 但卡死未退出的 Studio 實例）。
   - **Rule D（無命令列防禦）**：若因權限不足導致某 `0-Tokens.exe` 行程的 `CommandLine` 為空/`None`，**採安全失敗（Fail-Closed）——視為未知受保護行程，禁止終止**，並於日誌標記 `uninspectable_pid` 警告。
3. **終止前二次核驗（防 PID Reuse Race）**：
   - 對每個 `pid in studio_targets`，執行終止前重新查詢該 PID 的 `CommandLine` 與 `CreationDate`，確認仍非 `--mcp`/`--replay` 且為同一行程後，始呼叫 `taskkill /PID <pid> /T /F`（`/T` 一併清理 PyInstaller 子行程樹，**嚴禁 `/IM`**）。
4. **Port 釋放確認**：
   - 終止後輪詢 `<port>` 最多 5 秒，確認已無 `Listen` 佔用，再行啟動。
5. **熔斷與冷卻檢查（Circuit Breaker）**：
   - 清理 `revive_timestamps_1h` 中超過 3600 秒的舊紀錄。
   - 若距上次復活 < `--cooldown-sec` → 跳過本次重啟（`status="cooldown_active"`）。
   - 若 `len(revive_timestamps_1h) >= max_revives_per_hour` → 進入熔斷 `circuit_open`：不重啟、寫入 `event="engine_circuit_open"`、`notify=true`、exit 3。提供 `--reset-circuit` 供人工排除根因後復歸。
6. **啟動新 Studio 行程（防死鎖與脫離父行程）**：
   - 執行命令：`[<exe>, "--host", host, "--port", str(port), "--no-browser"]`
   - `cwd = str(exe_path.parent)`（必要：確保引擎正確解析 `saved_workflows/` 與 `templates/`）
   - Windows `creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW`
   - **嚴禁 `stdout=PIPE` / `stderr=PIPE`**：必須重導向至輪替日誌檔（如 `<exe_dir>/logs/studio_stdout.log`，超過 5MB 輪替）或 `subprocess.DEVNULL`，避免 PyInstaller 行程寫滿 pipe 緩衝區而假死。
7. **復活驗證與 MCP 存活核對**：
   - 每 1 秒輪詢 `GET /api/record/status`（最長 `--revive-wait-sec` 秒）直到回 HTTP 200。
   - 重新盤點目前存活的 `--mcp` PID 清單，比對復活前 `mcp_pids_before`，確保 `set(mcp_pids_before).issubset(set(mcp_pids_after))`（寫入遙測欄位 `mcp_pids_before` / `mcp_pids_after` / `mcp_intact`）。
   - 成功 → 重置 `consecutive_failures = 0`、記錄新 PID 與 `started_at`、追加 `engine_revived` 事件、輸出結構化 JSON（`notify: true`）、exit `10`（`--once`）或繼續監控（`--daemon`）。
   - 逾時仍未 200 → 追加 `engine_revive_failed` 事件、輸出結構化 JSON（`notify: true`）、exit `2`。

#### 3.4 遙測檔案與結構契約（`engine_watchdog_telemetry.jsonl`）
- **獨立檔案**：append-only 寫入 `engine_watchdog_telemetry.jsonl`（**禁止寫入 `ai_handoff` 的 `telemetry.jsonl`**，因該檔受 `scripts/telemetry_schema.json` `additionalProperties: false` 嚴格約束）。
- **事件枚舉**：`engine_death`、`engine_revived`、`engine_revive_failed`、`engine_circuit_open`、`engine_port_conflict`。
- **單行 JSON 必填欄位**：
  ```json
  {
    "ts": "2026-12-23T14:00:00Z",
    "event": "engine_death",
    "port": 8791,
    "pid_before": 17304,
    "pid_after": null,
    "uptime_sec": 3421.5,
    "consecutive_failures": 2,
    "last_action": {
      "record_state": "saved",
      "session_id": "session_20261222_220020",
      "replay_running": false,
      "replay_last_log": "[INFO] 重播完成"
    },
    "mcp_pids_before": [18800],
    "mcp_pids_after": [18800],
    "mcp_intact": true,
    "revives_in_last_hour": 1,
    "detail": "GET /api/record/status 連續 2 次失敗（ConnectionRefusedError）"
  }
  ```
  - `uptime_sec` 計算來源：`死亡偵測時間 - last_pid_create_time`（或 `last_started_at`）；若首次啟動前已死亡無法推算，明確填 `null`，不得偽造數字。

#### 3.5 CLI 與外層通知合約
- `--daemon`：常駐監控循環，支援 `SIGINT`/`SIGTERM` 優雅退出並釋放鎖。
- `--once`：單次探針（供 cron / Task Scheduler）。stdout **僅輸出一行純 JSON**（日誌改寫 stderr 或檔案），格式含：`status`、`notify`（bool）、`pid_before`、`pid_after`、`uptime_sec`、`mcp_intact`、`summary`（單行繁中摘要，供外層 cron 直接發 Telegram）。
- **Exit Codes（`--once`）**：
  - `0`：`healthy` / `degraded_busy` / `probe_failed`（未達閾值）/ `cooldown_active` / `skipped_locked`
  - `10`：`revived`（已復活，`notify: true`，提醒外層通知）
  - `2`：`revive_failed` 或 `port_conflict`（`notify: true`）
  - `3`：`circuit_open`（熔斷開路，需人工介入，`notify: true`）
  - `1`：參數錯誤或找不到引擎 exe

---

### T2｜`scripts/workflow_optimizer.py`——純規則壓縮器（優化管線 Stage 1）

#### 3.6 總原則與控制流 Barrier 保護
- **原檔零污染**：原工作流 JSON 全程唯讀；輸出寫入 `<原名>.opt.json`（或 `--out <path>`）與獨立報告 `<原名>.opt.report.json`（或 `--report <path>`）。
- **純淨工作流輸出**：`<原名>.opt.json` 必須為 100% 合法的 0-tokens v2 工作流 JSON（保留所有頂層欄位並同步更新 `action_count = len(actions)`，**不得塞入自訂非標準欄位**如 `step_mapping`）；所有映射與壓縮統計寫入 `.opt.report.json` 與可選 Markdown 摘要。
- **控制流 Barrier（絕對不可跨界合併/刪併）**：
  1. 結構化控制流標記：`if_block`、`elif_block`、`else_block`、`while_block`、`repeat_block`、`end_block`、`loop_control` 均為不可跨越邊界。
  2. 條件跳轉目標保護：預掃描所有 `if_image` 的 `goto_step` 與 `else_goto_step`，將每個跳轉目標索引標記為 **start-barrier**（不可被併入前一步）；若某步被前移，壓縮後必須依 `old_index → new_index` 映射表重算所有 `goto_step` / `else_goto_step`（支援 0-based/1-based 一致性維持，無法唯一映射時回退不合併該區段）。
  3. `skip_next` 保護：凡 `if_image` 的 `on_match == "skip_next"` 或 `on_else == "skip_next"`，緊接其後的 1 個步驟標記為獨立 barrier（不可與前後合併或移除）。
  4. `enabled == false` 隔離：已停用的步驟不與啟用步驟合併。
- **延遲守恆（Timing Preservation）**：實測確認 F9 錄製檔的 `delay_ms` 為**執行前延遲**。任何合併或剔除規則移除某一步時，不得靜默丟失顯著等待時間（詳見各規則計算式）。

#### 3.7 五條保守規則與嚴格風險邊界

每條規則皆可透過 `--disable <rule_name>`（可重複傳入）單獨關閉；執行順序固定為 `R4 → R1 → R2 → R3 → R5`（移除夾雜純軌跡後再合併相鄰同類，最後冪等去重），且僅做確定性單趟/不動點收斂，**嚴禁重排任何非相鄰動作的觸發順序**。

| 規則 ID | 名稱 | 允許觸發條件（必須全部滿足） | 合併/轉換結果 | 明確禁止反例（必須有單元測試鎖死） |
| :--- | :--- | :--- | :--- | :--- |
| **`merge_type_text`** (R1) | 連續文字輸入合併 | 相鄰兩步皆為 `type_text`；`enabled` 一致；`window` 相同（皆無或相等）；`paste` 布林值完全一致（`bool(a.get("paste", False)) == bool(b.get("paste", False))`）；兩步皆不含 `{{_clipboard}}`；無任何中間步卡（天然在 `key_combo`/`click`/`window_action`/`wait`/barrier 處切斷）；後步 `delay_ms <= max_type_gap_ms`（預設 `500` ms） | `text = a.text + b.text`；保留 `a.delay_ms`；若兩步皆有 `label` 保留首步或串接 | ① `paste: true` 接 `paste: false`；② 中間夾 `key_combo`（Enter/Tab/Backspace/Left 等）；③ 跨不同 `window`；④ 後步 `delay_ms > 500`（刻意停頓等 IME/自動補全）；⑤ 任一步含 `{{_clipboard}}` |
| **`merge_scroll`** (R2) | 相鄰同向捲動累加 | 相鄰兩步皆為 `scroll`；`enabled` 一致；`direction` 相同；`window` 相同；座標 `(x, y)` 歐氏距離 ≤ `scroll_coord_tolerance`（預設 `10` logical px，或皆未指定座標）；後步 `delay_ms <= max_scroll_gap_ms`（預設 `1000` ms）；累加後 `steps <= max_merged_scroll_steps`（預設 `50`） | `steps = a.steps + b.steps`；座標保留 `a` 的 `(x, y)`；保留 `a.delay_ms` | ① 反向捲動（`down` 接 `up`）；② 座標距離 > 10px（不同捲軸容器）；③ 後步 `delay_ms > 1000`（等 lazy-load）；④ 累加後超過 `50` steps |
| **`fold_wait`** (R3) | 相鄰固定等待折疊 | 相鄰兩步皆為 `wait`；`enabled` 一致；兩步 `duration_ms` 皆為純數值（非 `{{var}}`） | `duration_ms = a.duration_ms + b.duration_ms + (b.delay_ms or 0)`；保留 `a.delay_ms` | ① `wait` 與 `wait_stable` 相鄰（`wait_stable` 不可折疊）；② 跨控制流 barrier（如 `else_block` 兩側）；③ `duration_ms` 含變數插值 |
| **`drop_mouse_move`** (R4) | 純滑鼠移動剔除 | 僅限 `type == "mouse_move"`（註：現行 19 種正式步卡無此型別，此規則僅相容原始錄製軌跡檔）；且位於兩個動作之間（前後皆有動作）；無按下按鍵狀態（`button` 為空/`none`）；無 `hold_ms` 或 `hold_ms == 0`；非 barrier | 剔除此步；若被剔除步之 `delay_ms > 0`，將其加到緊接下一步的 `delay_ms` 上（維持總節奏） | ① `type == "hover"`（**絕對不可刪**，即使 `hold_ms` 很小，因 hover 用於展開選單）；② `type == "drag_drop"`；③ `mouse_move` 帶有 `button="left"`（拖曳軌跡）；④ `skip_next` 保護的目標步 |
| **`dedup_idempotent`** (R5) | **白名單冪等**重複去重 | **僅限明確白名單型別**且兩步完全相同（忽略 `label` 與 `delay_ms`）、`enabled` 一致、無中間步卡：<br>1. `window_action` 且 `mode == "focus"`（`title_contains`/`maximize`/`fail_if_missing` 皆相等）<br>2. `set_var` 且 `mode == "set"` 且 `var_name` 與靜態 `value` 相等（`value` 不含 `{{_clipboard}}`） | 保留首步；若被移除後步之 `delay_ms > 0`，將其 `delay_ms` 加至下一步（若無下一步則累加於保留步或記錄於報告） | **強制黑名單（全部須有反例測試）**：① 連續 `key_combo`（如 `F9錄製測試` 的 2x `backspace`、5x `left`、2x `enter`）；② 連續 `click`（雙擊/翻頁/toggle）；③ 連續 `type_text`（應走 R1 變 `"aa"` 而非去重變 `"a"`）；④ 連續 `window_action(open_url/launch_app)`；⑤ 連續 `set_var(mode="add" / "from_clipboard")`；⑥ 連續 `scroll`/`wait`/`wait_stable` |

#### 3.8 `step_mapping` 與報告格式（`<原名>.opt.report.json`）
- 報告必含欄位：
  - `source_file`、`source_sha256`、`output_file`、`generated_at`
  - `rules_enabled`、`rules_disabled`
  - `orig_step_count`、`opt_step_count`、`removed_steps`、`compression_ratio`（`(orig - opt) / orig`，保留 4 位小數）
  - `rule_hits`（每條規則觸發次數與刪減步數 dict）
  - `barriers_respected`（因控制流 / `goto_step` / `skip_next` 保護而跳過的邊界清單）
  - `step_mapping`：陣列，每個新步驟一筆：
    ```json
    {
      "new_index": 0,
      "new_step": 1,
      "orig_indices": [0, 1],
      "orig_range": "#1-2",
      "action_type": "type_text",
      "rules_applied": ["merge_type_text"]
    }
    ```
  - `dropped_steps`：被完全移除（如 R4/R5）的原步驟索引、原因規則與吸收到的目標步（確保 100% 可回溯，所有原索引 `0..N-1` 必完整覆蓋於 `step_mapping` 與 `dropped_steps` 聯集，無遺漏）。
- CLI 介面：
  ```bash
  python scripts/workflow_optimizer.py <input.json> [--out <out.opt.json>] [--report <out.report.json>] [--disable <rule>]... [--dry-run] [--format json|md]
  ```

---

### T3｜`scripts/template_health_cron.py`——模板健康排程

#### 3.9 定位與安全邊界
- **唯讀診斷＋建議**：只讀取截圖、模板 PNG 與工作流 JSON，輸出 Markdown 日報（`reports/template_health_<YYYY-MM-DD>.md`，可 `--out` 指定）與可選 JSON 摘要（`--json-out`）；**嚴禁自動刪除、移動或改寫任何模板 PNG 或 `saved_workflows/*.json`**（符合 `AGENTS.md` 鐵律 #1、#3、#4）。
- **明確包裝對象**：透過檔案路徑明確載入 **`scripts/check_templates.py`**（T0 對齊後存在於本 repo，與 `0-Tokens-Portable/scripts/check_templates.py` 同源），復用其 `analyze()`、`convert_match_center()`、`_imread_unicode()` 與 `coord_convert` 固定座標器，**不得修改 `scripts/check_templates.py` 原有 CLI 行為**，且**絕不誤載根目錄 `check_templates.py`**。

#### 3.10 截圖來源與「鎖屏/黑屏防全軍覆沒」保護（高危修正）
- 支援三種截圖輸入（按優先序）：
  1. `--screenshot <path>`：指定既有全螢幕截圖（離線/單元測試/重現模式，不需桌面畫面）。
  2. `--capture`（cron 預設模式之一）：呼叫 `mss` 擷取主螢幕實體截圖至暫存檔，報告完畢即安全清理暫存檔（注意遵守 move-to-trash 規則或使用記憶體內 numpy array 不落地暫存檔——**強烈建議直接記憶體內 `mss` → numpy BGR array，零暫存檔！**）。
  3. `--fallback-screenshot <path>`（例如 `<engine_dir>/recordings/last_error.png`）：若無 `--capture` 或擷取失敗時回退，並檢查檔案 `mtime`，若超過 24 小時在報告頁首標記 `⚠️ STALE_SCREENSHOT（截圖已逾 24h）`。
- **黑屏／鎖屏熔斷門檻（防假陽性）**：
  - 跑模板比對前，先計算整張截圖的灰階標準差 `screen_stddev`。
  - 若 `screen_stddev < 5.0`（Windows 鎖屏、休眠、螢幕關閉或全黑抓圖）→ 立即中止比對，報告狀態標記 **`ABORTED_INVALID_SCREEN`**，**清空所有停用建議**（不產生任何假警報），以 Exit Code `4` 結束。

#### 3.11 模板掃描範圍、偏白偵測與工作流引用反查
1. **掃描目錄（預設全部納入，防 `/api/sessions` 改名漏掃）**：
   - `<engine_dir>/templates/`
   - `<engine_dir>/recordings/session_*/templates/`
   - `<engine_dir>/recordings/sess_*/templates/`（因應 2026-12-22 繞道改名）
   - 支援 `--templates-dir <dir>`（可重複）覆寫預設清單。
2. **補齊偏白／純色靜態自檢（不依賴截圖也必跑）**：
   - 對每個模板計算灰階標準差 `tpl_stddev` 與高白像素佔比 `white_ratio`（灰階值 `> 240` 的像素比例）。
   - 風險分級規則（與 `optim_memory_tree.md` Round 3 標準對齊，全部可由 CLI 參數調整）：
     - **🔴 建議停用（`DISABLE_RECOMMENDED`）**：`tpl_stddev < 2.0` **或** `white_ratio > 0.90` **或** `margin < 0.05`（低鑑別度/偏白，極易像 `step_021.png` 誤命中任意白區）。
     - **🟡 建議重剪（`RESNIP_RECOMMENDED`）**：未觸發停用條件，但 `max < 0.75`（模板過期或畫面已變動）。
     - **🟢 健康（`OK`）**：`max >= 0.75` 且 `margin >= 0.05` 且 `tpl_stddev >= 2.0` 且 `white_ratio <= 0.90`。
     - **⚪ 略過（`SKIPPED`）**：檔案損毀或尺寸大於截圖。
3. **工作流引用反查（唯讀）**：
   - 掃描 `<engine_dir>/saved_workflows/*.json`（排除 `*.opt.json` 與 `latest.json`）的 `thumb`、`alt_templates`、`template_path` 欄位，按檔名（basename）建立 `template -> [workflow_name#step_idx]` 反向索引。
   - 若某工作流引用的 `template_path` 或 `thumb` 在所有掃描目錄皆找不到實體檔案，額外列入報告的「**斷鏈模板清單（Missing References）**」（例如 `F9錄製測試_20261222.json` 指向已改名的 `session_20261222_220020`）。
4. **可選引擎健康附掛（T1 鬆耦合接線）**：
   - 支援 `--watchdog-telemetry <path>`（若檔案存在，唯讀統計過去 24 小時 `engine_death` / `engine_revived` 次數附掛於日報頁首；檔案不存在時優雅略過，不阻斷報告產出）。
5. **Markdown 日報結構（`reports/template_health_<YYYY-MM-DD>.md`）**：
   - 頁首摘要：執行時間、截圖來源與尺寸、`coord_profile` 版次、總計／🔴停用／🟡重剪／🟢健康／斷鏈數、過去 24h 引擎死亡/復活次數（若有）。
   - **行動建議清單**（按嚴重度排序：🔴 停用建議 → 🟡 重剪建議 → 斷鏈清單，每項附帶「受影響工作流＋步驟索引」與建議操作指令）。
   - **全量明細表**：模板名、來源目錄、尺寸、`stddev`、`white%`、`max`、`2nd`、`margin`、`logical` 座標、狀態。
- **Exit Codes**：`0`＝全綠、`1`＝有異常模板（報告已正常生成，供 cron 決定是否推播）、`4`＝`ABORTED_INVALID_SCREEN`、`2`＝輸入錯誤/找不到模板。

---

## 4. Constraints（技術與治理約束）

1. **Python 版本與依賴分層**：
   - Python 3.10+（本機實測 3.11.9）。
   - **T1 (`engine_watchdog.py`)**：僅限 Python stdlib + `requests`（系統行程/Port 查詢呼叫 Windows 內建 PowerShell CIM / `netstat` / `taskkill`，不強依賴第三方 `psutil`）。
   - **T2 (`workflow_optimizer.py`)**：僅限 Python **純 stdlib**（零外部套件依賴）。
   - **T3 (`template_health_cron.py`)**：外層編排與報告生成維持 stdlib，模板影像計算委派 `scripts/check_templates.py`（既有依賴 `cv2` + `numpy`，本機已裝 `cv2 5.1.0`）；即時截圖可選延遲載入 `mss`（未裝或 `--screenshot` 模式不需 `mss`）。
2. **不可變與零污染鐵律**：
   - 閉源引擎 `0-Tokens.exe` 本體不動。
   - `saved_workflows/*.json` 原檔零污染（T2 只讀寫新檔 `.opt.json`；T3 只讀寫報告）。
   - 既有 `scripts/check_templates.py`、`scripts/telemetry_schema.json`、`scripts/ai_handoff_rescue.py` 不破壞既有介面與測試。
   - 不在 repo 提交執行期狀態檔（`*.lock`、`watchdog_state.json`、`engine_watchdog_telemetry.jsonl`）；於 `.gitignore` 補列 `watchdog_state.json`、`*.lock`、`engine_watchdog_telemetry.jsonl`（樣張報告若需進版控，僅放 `docs/samples/` 或明確指定單檔）。
3. **程式碼與交付規範**：
   - 全程繁中註解、型別標註、風格對齊 repo 既有 `scripts/`。
   - 嚴格遵守刪除規則（無永久刪除 `os.remove`/`shutil.rmtree` 呼叫，特別是 T3 截圖採記憶體內操作、T1 狀態檔採原地 `os.replace` 覆寫）。
   - **Commit 粒度**：T0（如需 merge）+ T1 + T2 + T3 各獨立 commit。
   - **視覺邊界**：全程不向架構師傳遞截圖；如有視覺確認需求一律由本地 VLM 轉結構化 JSON。

---

## 5. 高危盲點登記表（High-Risk Blind Spots Registry）

以下盲點經實查 repo 與實體環境確認，實作與終審必須逐條核銷：

| 編號 | 風險等級 | 盲點描述 | 若忽略的後果 | 本 Spec 定案緩解 |
| :--- | :---: | :--- | :--- | :--- |
| **HR-1** | **P0** | **`opt-0tokens` 與 `main` 分支分裂＋同名 `check_templates.py` 碰撞** | T3 抓不到 OpenCV 版 `scripts/check_templates.py` 或誤載根目錄座標檢查器；`handoff`/`verifier`/`policy` 測試根本不在工作樹 | 增設 T0 前置對齊 Gate；T3 改以 `spec_from_file_location` 精準載入 `scripts/check_templates.py` |
| **HR-2** | **P0** | **`telemetry.jsonl` Schema 衝突** | T1 寫入 `engine_death` 違反 `scripts/telemetry_schema.json`（`additionalProperties: false`），導致 `ai_handoff` 校驗崩潰 | T1 改寫獨立 `engine_watchdog_telemetry.jsonl` |
| **HR-3** | **P0** | **T2 規則 R5 誤刪非冪等連續動作** | 實測 `F9錄製測試_20261222.json` 含 2x `backspace`、5x `left`、2x `enter`；若對「完全相同」一律去重，直接毀掉文字編輯與 IME 送出 | R5 改為**白名單冪等去重**（僅 `window_action(focus)` 與靜態 `set_var(set)`），黑名單全鎖反例測試 |
| **HR-4** | **P0** | **T1 誤殺 `--mcp`、PID 復用、或重播中誤判假死腰斬工作流** | 誤殺 MCP 令 agent 失聯；重播高負載延遲時誤殺 Studio 直接中斷長流程 | 四重正負判別（硬排除 `--mcp`/`--replay`、空命令列 fail-closed）、終止前再驗 PID+CreationDate、次探針查 `/api/replay/status` `running==true` 判 `degraded_busy` 不殺 |
| **HR-5** | **P1** | **T1 `--once` 無狀態永不復活＋無熔斷狂重啟＋`stdout=PIPE` 死鎖** | cron 每次計數歸零永遠達不到連 2 次；異常時無限 spawn 轟炸 Telegram；PyInstaller 寫滿 pipe 緩衝假死 | 原子持久化 `watchdog_state.json`＋單實例鎖＋1 小時 5 次熔斷 Circuit Breaker＋`DETACHED_PROCESS` 導向日誌檔/`DEVNULL` |
| **HR-6** | **P1** | **T2 破壞 `if_image` `goto_step`/`skip_next` 與誤刪 `hover`** | 步驟索引位移令跳轉落空或死循環；刪 `hover` 導致下拉選單打不開 | 預掃描建立 barrier 與 `goto_step` 重算；明文禁止 R4 動 `hover`；補 `delay_ms` 延遲守恆 |
| **HR-7** | **P1** | **T3 鎖屏/黑屏時把 100% 健康模板判死＋漏掃 `sess_*` 目錄** | 每日 cron 在螢幕鎖定時跑，全體模板 `max≈0` 誤建議全部停用；且因 `/api/sessions` 繞道改名 `sess_*` 導致新錄製模板完全沒被檢查 | 截圖 `screen_stddev < 5.0` 立即 `ABORTED_INVALID_SCREEN` 清空建議；同時掃描 `session_*/templates` 與 `sess_*/templates` |
| **HR-8** | **P2** | **T2 Stage 1 壓縮率期望錯位** | 實測兩份真實工作流（`ChatGPT_查詢` 已精修、`F9錄製測試` 屬注音編輯錯誤）不含典型重複 `wait`/`scroll`/`mouse_move`，強求 50% 會逼實作者寫出危險激進規則 | 明確區分「全管線 50%+ 長期目標」與「Stage 1 零誤傷＋合成基準 ≥40% 驗收」 |

---

## 6. Acceptance（可量化驗收標準）

### T0 驗收
- [ ] `git status` 乾淨且工作樹同時存在 `AGENTS.md`、`scripts/check_templates.py`、`scripts/telemetry_schema.json` 及全部既有測試檔。
- [ ] 動工前既有 pytest 全綠（`opt-0tokens` 21 tests + `main` 34 tests，共 **55 passed, 0 failed**，或依 T0 所選方案明確載明基準數）。

### T1 驗收（`scripts/engine_watchdog.py` + `tests/test_engine_watchdog.py`）
- [ ] **單元測試（≥ 12 案例，全綠）**：
  1. 行程判別：精準命中 Studio PID，100% 保留 `--mcp` 與 `--replay` PID，空 `CommandLine` fail-closed 不殺；
  2. 非引擎行程佔用 8791 → 回 `port_conflict`（exit 2）且不殺無關行程；
  3. 探針狀態機：連 1 次失敗（`probe_failed`, exit 0）→ 第 2 次失敗觸發復活（跨兩次 `--once` 透過 `watchdog_state.json` 驗證）；
  4. 重播中保護：`/api/record/status` 逾時但 `/api/replay/status` `running=true` → `degraded_busy`（exit 0，不累計失敗、不重啟）；
  5. 熔斷器：1 小時內復活達上限（5 次）→ 第 6 次轉 `circuit_open`（exit 3，不啟動新行程），`--reset-circuit` 可復歸；
  6. 並發鎖：持鎖時再執行 `--once` → `skipped_locked`（exit 0）；
  7. 遙測格式：寫入 `engine_watchdog_telemetry.jsonl`（不觸碰 `telemetry.jsonl`），每行含全部必填鍵且 append-only 不破壞舊行。
- [ ] **實機演練（需附結構化輸出 log）**：
  1. 確認當前 Studio 活著（`/api/record/status` 200），並同時有一獨立 `--mcp` 測試實例（或記錄演練前後 `--mcp` PID 數）。
  2. 精準終止 Studio PID → 執行 watchdog（2 次 `--once` 或 `--daemon` 2 輪）→ **≤ 15 秒內新 Studio 啟動且 `GET /api/record/status` 回 HTTP 200**；
  3. 核對 `mcp_intact == true`（`--mcp` 存活數不變、PID 未變）；
  4. 核對 `engine_watchdog_telemetry.jsonl` 正確追加 `engine_death` 與 `engine_revived` 兩筆紀錄（含非空 `pid_before`/`pid_after`/`uptime_sec`/`last_action`）。

### T2 驗收（`scripts/workflow_optimizer.py` + `tests/test_workflow_optimizer.py`）
- [ ] **規則單元測試（≥ 24 案例，全綠）**：
  - R1～R5 每條規則至少 **2 個正例（該壓縮）＋ 2 個反例（不該壓縮）**（其中 R5 反例必含 `key_combo` 連按 `backspace`/`left`/`enter`、連按 `click`、連 `type_text`、`set_var(add)`、`window_action(open_url)`；R4 反例必含 `hover`）；
  - 每條規則 `--disable <rule>` 獨立關閉有效測試；
  - `if_image` `goto_step`/`else_goto_step`/`skip_next` 與 `if_block`/`else_block`/`end_block` barrier 保護＋索引重算測試；
  - `delay_ms` 延遲守恆測試；
  - `step_mapping` + `dropped_steps` 完整覆蓋原步驟索引 `0..N-1` 測試；
  - 原檔 SHA256 執行前後完全一致測試。
- [ ] **合成基準測試（Benchmark Fixture）**：
  - 內建 ≥ 30 步含典型錄製雜訊（連續 `type_text`、連滾 `scroll`、連 `wait`、夾雜 `mouse_move`、重複 `window_action(focus)`）的標準測試工作流，Stage 1 實測壓縮率 **≥ 40%**。
- [ ] **真實工作流實跑報告（兩份，原檔 SHA256 不變）**：
  1. `saved_workflows/ChatGPT_查詢.json`（10 步）：輸出 `.opt.json` + `.opt.report.json`，**步數 == 10（0 誤傷）**，JSON 結構與 `action_count` 合法；
  2. `saved_workflows/F9錄製測試_20261222.json`（28 步）：輸出 `.opt.json` + `.opt.report.json`，**完整保留其 2x `backspace`、5x `left`、2x `enter` 序列（0 破壞）**，如實呈現壓縮率與 `step_mapping`。

### T3 驗收（`scripts/template_health_cron.py` + `tests/test_template_health_cron.py`）
- [ ] **單元測試（≥ 8 案例，全綠）**：
  1. 確認載入的是 `scripts/check_templates.py` 而非根目錄 `check_templates.py`；
  2. 全黑截圖（`screen_stddev < 5.0`）→ 回傳 `ABORTED_INVALID_SCREEN`（exit 4）且建議清單為空；
  3. 偏白合成模板（`stddev < 2.0` / `white_ratio > 0.90`）→ 分級為 🔴 `DISABLE_RECOMMENDED`；
  4. 過期低分模板（`max < 0.75`, `margin >= 0.05`, `stddev >= 2.0`）→ 分級為 🟡 `RESNIP_RECOMMENDED`；
  5. 健康模板 → 🟢 `OK`（exit 0）；
  6. 掃描同時涵蓋 `templates/`、`recordings/session_*/templates/`、`recordings/sess_*/templates/`；
  7. 工作流引用反查正確標註受影響工作流＋步驟索引，並偵測斷鏈路徑；
  8. 執行前後所有模板檔與工作流 JSON 皆未被改寫（唯讀保證）。
- [ ] **實機日報樣張**：
  - 使用既有實機截圖實跑產出 `reports/template_health_<date>.md` 樣張，正確標記出 `step_021.png`（🔴 偏白/低鑑別度停用建議）與過期模板（🟡 重剪建議）及受影響工作流清單。

### 專案級 Merge Gate
- [ ] 全套 `pytest` 100% 通過（既有 55 測試 + T1/T2/T3 新增測試 ≥ 44 測試，零失敗、零破壞）。
- [ ] 交付摘要符合 `AGENTS.md` 鐵律 #5：僅回報變更檔案清單＋各 Task commit hash＋測試結果摘要＋T1 演練結果＋T2 兩份報告摘要＋T3 樣張路徑（**不傳截圖、不傾倒整段 log**）。
- [ ] 經架構師（Antigravity Pro）精簡 `git diff` 終審通過，送交 Human Gate Owner（主人）最終拍板合併。
