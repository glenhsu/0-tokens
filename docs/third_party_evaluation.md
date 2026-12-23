# W1 Day 1：第三方開源桌面自動化專案技術評估報告

> 審查方式：Clone 三個上游專案至本機獨立暫存區（絕不併入本 repo）進行原始碼與授權、依賴、資安風險及可借用設計審查，作為 0-tokens W1 動作驗證契約、Windows UIA 整合、政策閘門與 MCP 閘道設計依據。

## 1. 綜合評估對照表

| 維度 | `ThinkFlowLab/openSkydive` | `Rikinshah787/open-skydive`（Rust） | `DrCarmine/UpDive-Skydive-Antigravity` |
| :--- | :--- | :--- | :--- |
| **授權（LICENSE）** | **Apache-2.0**（商用友善，附專利授權） | **MIT OR Apache-2.0**（雙授權，彈性最高） | **MIT**（寬鬆，可直接參考模式） |
| **核心技術與主要依賴** | Tauri v2 + TypeScript + Vite 前端；Python 3.11–3.13 bridge（核心零依賴，選配 `mcp>=1.2,<2`、`websockets`、`aiortc`、`rapidocr_onnxruntime`、`torch`/`mlx-vlm`） | Rust edition 2024 單一執行檔；`enigo`、`eframe`/`egui`、`xcap`、`reqwest`、`serde_json`、`device_query`；macOS `objc2`、Linux `evdev`/`zbus` | Python；`mcp>=2.0`、`pywinauto>=0.6.8`、`mss`、`pillow`、`pyautogui`、`psutil`、`PySide6`、`pynput`、`google-genai>=3.0`、`SpeechRecognition` |
| **更新頻率與活躍度** | **極高**（2026-12-23 當日仍有密集 PR 合併，版本 `0.3.0`，具完整 CI 測試） | **高**（2026-12-22 密集更新 PR #120–#124，跨 macOS/Linux/Windows CI） | **中低／原型階段**（2026-12-20 集中提交，偏個人展示與實驗性專案） |
| **日誌與資料外流風險** | **中（可控）**：內建 `redact.py` 自動遮蔽 `Bearer`/`sk-`/URL 密碼；但啟用雲端語音（`live`/`gpt-live`）會外送螢幕截圖與音訊至 Gemini/OpenAI/Qwen，須依賴 `private_mode` 與 `voice_screen` 開關控管 | **中（可控）**：內建 `src/redact.rs` 與 `commands.jsonl` 審計，預設對終端指令與送出鍵攔截；但 LLM / Jev 決策器 / Telegram 仍會外送截圖與文字至設定之雲端 API | **高（未防護）**：無 secret redactor，`desktop_engine.py` 直接抓全螢幕 JPEG 並由 `live_agent.py` 送往 `google-genai`，直接導入有 PII 與憑證外流風險 |
| **對 0-tokens 建議定位** | **參考設計（不引入重前端/雲端語音）**：借鏡 MCP 分層、Overlay 確認不變量、JSONL 契約與脫敏過濾 | **參考驗證流程（不移植 Rust 碼）**：借鏡 Checked Click 落點核對、死點偵測、送出鍵守衛與 Jev 機率門檻思路 | **參考 Windows UIA & DPI 寫法**：借鏡 `SetProcessDpiAwarenessContext(-4)` 與 `pywinauto` 限深／逾時遍歷模式 |

---

## 2. 檔案與行數級別關鍵發現（可借用設計）

### 2.1 `ThinkFlowLab/openSkydive`
1. **MCP 工具分面與風險邊界** — `bridge/openskydive_bridge/mcp_server.py`（L21–L160）
   - 將工具拆為 `drive`（`begin`/`observe`/`act`/`finish`，L95–L126）與 `handoff`（`run_task`/`set_mode`，L129–L160），並於工具說明明確宣告高風險動作（`send`/`delete`/`pay`/`submit`）須等待人工核准，而非由外部 Agent 自行核准。
   - 教訓：`bridge/pyproject.toml` L8 註記 `mcp 2` 破壞 `FastMCP` 匯入相容性；因此 0-tokens W1 的 `scripts/mcp_0t_gateway.py` 採 **純 stdlib stdio JSON-RPC**，徹底避開 MCP SDK 版本斷裂。
2. **Overlay 11 態狀態機與「看過才可允許」不變量** — `src/core/overlayState.ts`（L5–L18、L122–L144）
   - 明確切分 `idle | prompt | thinking | working | guiding | paused | confirm | undone | done | failed | stopped`。
   - `canAllow()`（L137–L144）強制要求附圖確認必須滿足 `picture === "shown"` 且 `picture`、`question`、`screenText` 全部進入可視捲動區後才允許放行，避免盲點核准。
3. **跨語言 JSONL 線路契約與強制脫敏** — `bridge/openskydive_bridge/protocol.py`（L16–L73、L108–L143）＋ `redact.py`（L21–L59）
   - 以 `_REQUIRED` 與 `_OPTIONAL` 型別檢查表驗證每行 JSONL，並在 `encode_event()` / `encode_reply()` 輸出前強制套用 `scrub_tree()` 遮蔽機密金鑰（同時跳過圖片 base64 欄位避免損毀像素）。

### 2.2 `Rikinshah787/open-skydive`（Rust）
1. **Checked Click（落點先查再點）** — `src/agent.rs`（L1234–L1254）＋ `src/ax.rs`（L62–L88）
   - `check_click(p, target)` 在真正點擊前先透過 Accessibility 查詢座標下實際元素（`ax::element_at`），比對預期名稱與角色；若落空則搜尋半徑內鄰近具名元素，並記錄 `DEAD_FOR = 20s` 死點避免在同一無效點位連續空點（`src/ax.rs` L73–L88）。
   - 0-tokens 借用方式：轉化為 W1 `IActionVerifier.verify_coordinate()`，且更嚴格規定 **`uncertain` 不得靜默降級成點擊**，一律進降級鏈或 `ai_handoff`。
2. **Jev 決策器校準門檻** — `src/agent.rs`（L1257–L1269）＋ `src/decider.rs`（L1–L90）
   - 僅當規則層判定 `unsure(&check, pf)` 時才詢問低延遲決策器，且設有嚴格信心門檻（`SEEN=0.7`、`BOX_SURE=0.5`、`DONE_YES=0.8`、`DONE_NO=0.3`）；信心不足時絕不強行執行。
3. **送出鍵／終端守衛與單幀中斷** — `src/agent.rs`（L1583–L1810）＋ `src/control.rs`（L35–L66、L133–L138）
   - `confirm_sends` 攔截在輸入後按下送出按鈕或換行鍵的不可逆提交；`BusyGuard` 與 `Interrupted` 在每次滑鼠移動中間幀檢查使用者接管旗標。

### 2.3 `DrCarmine/UpDive-Skydive-Antigravity`
1. **Per-Monitor DPI Aware v2 啟用** — `desktop_engine.py`（L23–L34）
   - 模組初始化即呼叫 `ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))`，失敗退回 `SetProcessDPIAware()`，與本 repo `scripts/coord_convert.py` 的固定式 profile 設計方向完全一致。
2. **限深限時 Windows UIA 樹遍歷** — `desktop_engine.py`（L65–L82、L342–L417）
   - 以 `pywinauto.Desktop(backend="uia").window(handle=target)` 配合 `INTERACTIVE_TYPES` 白名單、`max_depth=4`、`max_elements=90`、`timeout_seconds=4.0` 避免大型 Chrome/Electron 視窗拖垮 UIA 查詢。
   - 風險提醒：`desktop_engine.py` L402–L408 直接將 UIA `rect` 當成點擊像素送給 `pyautogui`，未經固定 profile 驗證多螢幕與 DPI 縮放邊界；0-tokens 的 `scripts/uia_adapter.py` 必須一律經由 `scripts/coord_convert.py` 完成 `physical ↔ logical` 接地。
3. **全域輸入守衛（ESC 急停與真人滑鼠覆寫）** — `input_guard.py`（L37–L104）
   - 以 `pynput` 監聽全域鍵盤與滑鼠，搭配 `ai_moving_until` 時間窗區分 AI 與真人滑鼠位移；屬底層引擎控制面。

---

## 3. 引擎層 Backlog 條目（W1 僅記錄，不於外部腳本層實作）

因 0-tokens 引擎（Windows exe）本週維持零改動，以下需貼近滑鼠／鍵盤輸入迴圈之機制列為後續引擎層 Backlog：

- **[ENG-BL-01] ESC / 雙擊 ESC 引擎級緊急停止（參考 `UpDive/input_guard.py` L86–L95、`openSkydive` Esc Esc）**：於重播引擎主迴圈內建低延遲全域 `ESC` 急停，與既有 `F10` 並存，確保單幀內中斷送鍵與點擊。
- **[ENG-BL-02] 真人滑鼠移動自動暫停／接管（參考 `open-skydive-rs/src/control.rs` `BusyGuard` + `UpDive/input_guard.py` `ai_moving_until`）**：在引擎執行滑鼠移動期間標記 AI 位移視窗，偵測到非 AI 來源的真人滑鼠拖移或按鍵即自動轉入 `paused` 狀態，待人工恢復或取消。
- **[ENG-BL-03] 日誌與 JSONL 出口自動 Secret Redaction（參考 `openSkydive/redact.py` L21–L59）**：於引擎日誌與 `handoff_bundle` 寫出前遮罩剪貼簿／變數中之 API Key、Bearer Token 與帳號密碼。
