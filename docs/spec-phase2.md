# Spec：0-tokens 優化第二階段（phase2-diag）—— v0.9 Coordinator 草稿

> 狀態：v0.9 草稿，待架構師一次性修訂定稿 v1.0
> 背景：第一階段（T1 watchdog／T2 壓縮器／T3 模板日報）已 merge main（e88c767，85 tests）。Gemini 優先級：P1 死因深度診斷＞P3 斷鏈清理＞P2 UIA（本階段不含 P2，列 backlog）。暫緩多機部署。
> 實查事實：Event Log Application 存在 0-Tokens.exe 崩潰紀錄（Id 1000/1001）；WER ReportQueue 存在；procdump 未安裝；引擎無自有 .log（PyInstaller 閉源）；T3 日報產出 7 斷鏈（F9 session_↔sess_ 改名為主因）。

---

## 1. Target

1. **T1'｜死因深度診斷（P1）**：watchdog 只止血不治本——建立 crash_probe，每次 engine_death 後自動收集結構化死因證據（Event Log 崩潰事件、WER 報告、現場行程快照、stdout 尾部），匯總出前 3 大死因報告。驗收對齊 Gemini：非預期崩潰可歸因率 → 目標 7 天數據支撐根因修復。
2. **T3'｜斷鏈修復提案器（P3）**：T3 日報已揪 7 斷鏈——建立 ref_fixer，自動比對候選實檔（改名 session_↔sess_、同名異目錄）產生修復提案；--apply 時**先備份後修復**（人審後才動工作流 JSON）。
3. 本階段明確不含：UIA 元素樹（backlog）、多機部署、壓縮 Stage 2。

## 2. DAG

```
[T0 分支基底對齊（merge main e88c767，確認 85 tests 基線）]
        ├─ [T1' crash_probe.py ＋tests]（獨立）
        └─ [T3' ref_fixer.py ＋tests]（獨立）
        └→ [Integration：crash_probe 掛 Windows 排程（每 5 分鐘）；ref_fixer 吃 T3 日報 JSON]
        └→ [架構師精簡 diff 終審] → [主人拍板合併]
```

## 3. T1'｜scripts/crash_probe.py（stdlib only）

- **CLI**：`crash_probe.py --once`（cron 用，stdout 單行 JSON）；`crash_probe.py --report [--days N]`（匯總 Markdown）；`--engine-dir`／`--telemetry-file`／`--out-dir`。
- **--once 流程**：
  1. 讀 engine_watchdog_telemetry.jsonl 尾部，找未處理的 `engine_death`（以 `--state-file` crash_probe_state.json 記已處理 ts，幂等）。
  2. 對每個新 death（時間窗 death_ts ±5 分鐘）收集：
     - **Event Log**：Application Id 1000/1001/1002，Message 含 "0-Tokens"，抽 TimeCreated／Id／ExceptionCode（Message 內 faulting module 與 exception code）。
     - **WER**：ReportQueue／ReportArchive 下含 0-Tokens 的 Report.wer，解析 ExceptionCode=、FaultingModule=、Sig[] 欄位。
     - **現場快照**：`Get-Process` 抓 0-Tokens 相關行程（PID、WorkingSet、HandleCount、Threads）。
     - **stdout 尾部**：logs/studio_stdout.log 末 50 行（脫敏：僅保留前綴與末 120 字）。
  3. 寫 `logs/crash_diagnosis/<ISO-ts>.json`（欄位：death_ts、events[]、wer{}、processes{}、stdout_tail[]、exception_codes[]）。
- **--report**：掃 crash_diagnosis/*.json → 依 exception_code 分組統計 → Markdown（前 3 大死因＋各組出現次數＋首末時間）。
- **邊界**：全唯讀（不刪 WER、不動引擎檔）；Event Log 查詢失敗優雅降級（記 detail 續行）；WSL 需 Windows python。
- **驗收**：≥10 單元測試（EventLog 假 XML 解析、WER 欄位解析、幂等 no-op、降級路徑、報告分組）；實機：人為殺 Studio → 排程 5 分鐘內產出診斷包，內含 ≥1 條 Event Log 事件或明確標記無紀錄。

## 4. T3'｜scripts/ref_fixer.py（stdlib only）

- **CLI**：`ref_fixer.py --dry-run`（預設；產提案 JSON＋MD）；`ref_fixer.py --apply --proposal <json>`（先備份後改）；`--health-json <T3 日報 JSON>`（缺省時自行重掃 missing）；`--engine-dir`。
- **提案規則**：對每個斷鏈引用（workflow、step_idx、field、模板 basename）：
  1. 精確同名檔存在於其他掃描目錄 → confidence 0.9。
  2. 改名模式映射（`session_X` ↔ `sess_X`，即同後綴互換）→ confidence 0.7。
  3. 無候選 → confidence 0，列人工處理。
- **--apply 安全契約**：先複製目標工作流 JSON 至 `backups/<ISO-ts>/<原檔名>`；逐項套用 repairs（僅 confidence ≥0.7）；套用後驗證每個新引用路徑存在；寫 `apply_result.json`。任何備份失敗 → 中止不套用。
- **邊界**：--dry-run 全唯讀；--apply 僅改 saved_workflows/*.json 的 thumb/template_path/alt_templates 欄位值，不動步驟結構；模板 PNG 一律不動。
- **驗收**：≥10 單元測試（假環境斷鏈、改名映射命中/不命中、備份先行、apply 後引用全部存在、無候選不動、apply 後 T3 日報 missing=0）；實機：對 F9 斷鏈 dry-run 產提案 → 人審 → apply → 重跑 T3 日報 missing 歸零。

## 5. Constraints

1. 繼承第一階段鐵律：JSON 零污染、繁中註解、純 stdlib（T1' 可用 subprocess 呼 PowerShell）、commit 粒度 T0/T1'/T3' 各一。
2. crash_probe 與 watchdog 鬆耦合（排程分離，不共用行程）；ref_fixer 與 T3 日報鬆耦合（JSON 檔交接）。
3. .gitignore 補 crash_probe_state.json、crash_diagnosis/、backups/。
4. 全量 pytest 100% 通過（基線 85 ＋ 新增 ≥20）。

## 6. Acceptance 摘要

- [ ] T1'：≥10 tests 全綠；實機殺 Studio → 5 分鐘內診斷包落地（Event Log 事件捕獲）。
- [ ] T3'：≥10 tests 全綠；實機 F9 斷鏈 dry-run→apply→T3 日報 missing=0。
- [ ] Integration：crash_probe 排程掛上（schtasks 每 5 分鐘）；匯總報告可跑。
- [ ] 架構師 diff 終審 APPROVED → 主人拍板 merge。
