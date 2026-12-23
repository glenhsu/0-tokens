# W1 整合測試與驗收週報（動作驗證契約＋Windows UIA PoC＋政策閘門＋MCP 最小面）

日期：2026-12-23
環境：Windows（4K 3840×2160 / 200% DPI，Python 3.11.9，`pytest 9.2.0`，`pywinauto 0.6.9`，`requests 2.33.1`）

---

## 1. W1 DoD 驗收達成狀況

| 項目 | 驗收標準 | 驗證方式與結果 | 狀態 |
| :--- | :--- | :--- | :---: |
| 原工作流 JSON | 零污染 | `test_ai_handoff.py` 與 `test_mcp_gateway.py` 逐位元組斷言原工作流 JSON 未變動 | PASS |
| 座標轉換器 | 既有測試全綠、零破壞 | `tests/test_coord_convert.py` 14/14 全綠；`action_verifier` 與 `uia_adapter` 全數呼叫 `coord_convert` | PASS |
| UIA | 能讀取目標元素與矩形、座標與 `coord_convert` 對齊 | `tests/test_uia_adapter.py` 3/3 實機通過；`ElementFromPoint` 命中實機 `Edit` 元件，往返誤差 ≤ 1px | PASS |
| 驗證 | 能拒絕錯誤落點（`rejected` 不執行） | `tests/test_action_verifier.py` 驗證錯誤元件與越界落點回傳 `rejected`，且 `PolicyGate` 阻斷執行 | PASS |
| Risk Gate | `uncertain` 無法被當成通過；Approval Token 綁定有效 | `tests/test_policy_gate.py` 驗證 `uncertain`/`rejected` 恆強制 `ai_handoff`，跨 `action_id` Token 與重放皆拒絕 | PASS |
| MCP | 6 工具可呼叫、`recovery.propose` 只提案不執行 | `tests/test_mcp_gateway.py` 驗證 stdio JSON-RPC 2.0 全部 6 工具皆經 `PolicyGate`，`recovery.propose` 僅輸出提案檔 | PASS |
| Recovery | 事件進 `telemetry.jsonl`（append-only） | `telemetry_schema.json` 擴充 `recovery_*` 並保留既有 9 欄位；實測純追加寫入不破壞既有行 | PASS |

---

## 2. 整合測試執行結果（`python -m pytest -v`）

全量共 **34 項測試全數通過**（耗時 `3.96s`，零失敗、零跳過）：

| 測試模組 | 通過數 | 驗證範疇 |
| :--- | :---: | :--- |
| `tests/test_coord_convert.py` | 14 / 14 | 4K/2x 固定 profile、四向互轉、origin 偏移與校正、`--check-workflow`、`check_templates.py`、`run_0tokens.ps1` v3.2 Preflight |
| `tests/test_ai_handoff.py` | 7 / 7 | 救護包組裝與 PII 裁切、`staleness_warning` (>120s)、`risk_level` 推斷、`telemetry.jsonl` append-only、`norm→logical`、`--poll-once` 去重、純 stdlib PNG 濾鏡裁剪 |
| `tests/test_action_verifier.py` | 4 / 4 | `IActionVerifier` 四介面、`coord_convert` 整合、錯誤落點拒絕、`uncertain` 禁止靜默通過與 Schema 驗證 |
| `tests/test_uia_adapter.py` | 3 / 3 | Windows 實機前景視窗、UIA Tree 與 `ElementFromPoint`、100%/125%/150%/200% 實機 DPI 對齊矩陣 |
| `tests/test_policy_gate.py` | 3 / 3 | `read`/`write`/`destructive` 政策矩陣、`action_id` 綁定單次 Approval Token、`rejected`/`uncertain` 永不呼叫 executor |
| `tests/test_mcp_gateway.py` | 3 / 3 | stdio JSON-RPC 2.0 握手與 6 工具清單、Preflight+PolicyGate 串接、`recovery.inspect`/`recovery.propose` 只提案不執行與 `recovery_*` 遙測 |

---

## 3. Windows UIA ↔ `coord_convert` DPI 對齊結果表

實測指令：`python scripts/uia_adapter.py --dpi-matrix`

| DPI | 模式 | 實體／邏輯解析度 | 實體中心 (UIA) | 換算邏輯 (`coord_convert`) | 往返誤差 (px) | 對齊 | 備註 |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| 100% | `simulated_profile` | 1920x1080 / 1920x1080 | `[960, 540]` | `[960, 540]` | `[0, 0]` | PASS | 縮放模擬驗證；實機動態切 DPI 需透過 Windows 顯示設定或 RDP 工作階段 |
| 125% | `simulated_profile` | 2400x1350 / 1920x1080 | `[1200, 675]` | `[960, 540]` | `[0, 0]` | PASS | 縮放模擬驗證；實機動態切 DPI 需透過 Windows 顯示設定或 RDP 工作階段 |
| 150% | `simulated_profile` | 2880x1620 / 1920x1080 | `[1440, 810]` | `[960, 540]` | `[0, 0]` | PASS | 縮放模擬驗證；實機動態切 DPI 需透過 Windows 顯示設定或 RDP 工作階段 |
| 200% (實機) | `live_windows_uia` | 3840x2160 / 1920x1080 | `[1920, 911]` | `[960, 456]` | `[0, 1]` | PASS | `ElementFromPoint` 命中 `Edit`（奇數實體座標 911 捨入誤差 1px ≤ 容許半寬） |

### 實測限制與注意事項
- Windows 無法在無使用者互動的情況下由一般程式動態修改系統縮放比例，故 100% / 125% / 150% 採固定式 `CoordProfile` 縮放模擬驗證；實機 200%（4K）已透過 `pywinauto` + Per-Monitor DPI Aware v2 完成真實 UIA Tree 與 `ElementFromPoint` 雙向驗證。
- 200% DPI 下奇數實體像素（例如 `y=911`）換算為整數邏輯座標（`456`）再往返實體座標（`912`）會產生 1 個實體像素（0.5 邏輯像素）之量化捨入，屬預期誤差並落在 `tolerance_px = 1` 範圍內。

---

## 4. 新增 Backlog 條目（移交 W2 / 引擎層排程）

1. **[ENG-BL-01] 引擎級 ESC / 雙擊 ESC 急停**：於 Windows 閉源引擎輸入迴圈內建單幀中斷，與既有 `F10` 並存（詳見 `docs/third_party_evaluation.md`）。
2. **[ENG-BL-02] 真人滑鼠接管自動暫停**：區分 AI 移動視窗與真人游標位移，真人接手時自動進入 `paused`（詳見 `docs/third_party_evaluation.md`）。
3. **[ENG-BL-03] 出口日誌與救護包 Secret Redaction**：借鏡 `openSkydive/redact.py` 在 `logs_tail` 與 `telemetry.jsonl` 寫出前過濾 Bearer / API Key / URL 密碼。
4. **[W2-BL-01] 100% / 125% / 150% 實機 RDP 跨 DPI 驗證**：於獨立 RDP 或多螢幕測試環境以不同系統 DPI 實測 `uia_adapter.py --dpi-matrix`，補齊非模擬實機樣本。
5. **[W2-BL-02] MCP Approval Token 外部簽發橋接**：為 `destructive` 動作建立人工審核 CLI／UI 簽發流程，串接 `PolicyGate.issue_approval(action_id)` 與 `telemetry.jsonl` 之 `recovery_approved` / `recovery_rejected` 事件。
