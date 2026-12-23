# 0-tokens M1' 層 A：`ai_handoff` 救援監看與遙測契約

本文件定義 `ai_handoff` 層 A（零引擎改動、原工作流 JSON 零污染）的救護包目錄結構、診斷報告欄位、歸一化座標換算公式、`risk_level` 風險閘門規則，以及與未來 M2 四段優化管線的銜接介面。

## 1. 設計紅線（層 A 不變量）
- **零引擎改動**：僅唯讀消費引擎既有 REST API（`GET /api/replay/status`、`GET /api/replay/last-error-image`）與 `recordings/last_error.png`。
- **原工作流 JSON 零污染**：`handoff_bundle.py` 與 `ai_handoff_rescue.py` 絕不覆寫、熱更新或改動任何 `saved_workflows/*.json`。
- **PII 保護**：救護包絕不複製或內嵌全螢幕截圖，僅保留目標區域裁剪圖 `target_crop.png`（`artifacts.full_screen_embedded = false`）。
- **遙測不可變（Append-only）**：`telemetry.jsonl` 永遠以追加模式寫入新行，絕不改寫或截斷既有紀錄。

---

## 2. 救護包（Bundle）目錄結構

由 [`scripts/handoff_bundle.py`](../scripts/handoff_bundle.py) 建立於 `handoff_bundle/<UTC時間戳>/`（格式 `YYYYMMDDTHHMMSSZ`，同秒衝突自動加 `_01` 流水號）：

```text
handoff_bundle/
└── 20261223T051323Z/
    ├── bundle.json             # 結構化失敗上下文、時效性與風險等級
    ├── target_crop.png         # 從 last_error.png 裁剪的目標區（ROI 或預期點 ±150px；禁全螢幕）
    ├── expected_template.png   # 失敗步驟引用之預期模板圖（可選，非視覺步驟則無）
    └── report.md               # 由 ai_handoff_rescue.py 產生的中文化人工審核報告
```

### `bundle.json` 核心欄位

| 欄位 | 型別 | 說明 |
| :--- | :--- | :--- |
| `schema_version` | `string` | 固定 `"1.0"` |
| `bundle_id` | `string` | UTC 時間戳目錄名稱 |
| `workflow` / `workflow_path` | `string` / `string\|null` | 工作流名稱與唯讀來源路徑 |
| `step_idx` | `int\|null` | 失敗步驟 0-based 索引 |
| `action` | `object` | 失敗步驟之原始動作卡片內容 |
| `match_score` | `float\|null` | 模板匹配最高分（`0.0–1.0`） |
| `last_error` | `string\|null` | 引擎回報之最後錯誤訊息 |
| `risk_level` | `"read"\|"write"\|"destructive"` | 依動作類型與語意推斷之風險等級 |
| `failure_time` | `string` (UTC ISO-8601) | 失敗發生或組包時間 |
| `screenshot_time` | `string\|null` (UTC ISO-8601) | `last_error.png` 修改時間 |
| `screenshot_age_sec` | `float\|null` | `failure_time - screenshot_time`（秒） |
| `staleness_warning` | `bool` | 截圖距今超過 **120 秒** 時為 `true` |
| `logs_tail` | `string[]` | 引擎日誌尾端最多 20 行 |
| `source_image_size` | `{"w": int, "h": int}\|null` | 來源截圖解析度（僅記維度，不存原圖） |
| `crop_box` | `{"x0","y0","x1","y1","w","h"}\|null` | `target_crop.png` 於原截圖中之裁切範圍 |
| `profile_version` | `string` | 採用的 `coord_profile.json` 版次 |
| `artifacts` | `object` | `target_crop`、`expected_template`、`expected_template_name`、`full_screen_embedded: false` |

---

## 3. 診斷報告（`report.md`）欄位契約

由 [`scripts/ai_handoff_rescue.py`](../scripts/ai_handoff_rescue.py) 依 `bundle.json` 產出，必含以下六個區段：
1. **事件摘要與時效性**：Bundle ID、工作流、步驟索引、動作類型、`risk_level`、`failure_time` / `screenshot_time`；若 `staleness_warning == true`，頂部顯示過期警告。
2. **風險閘門橫幅**：當 `risk_level == "destructive"` 時，報告頂部強制印出 **`僅人工，禁 AI 代行`**。
3. **模板健康度與 PII 裁切**：預期模板檔名、`match_score`（`< 0.70` 標示偏低警示）、`target_crop.png` 裁切框與 `full_screen_embedded=false` 註記。
4. **失敗模式分類**：`low_match_score`（模板匹配低分）、`window_unfocused`（視窗失焦）、`page_not_loaded`（頁面未載完）、`user_aborted`（使用者中止）、`unknown`。
5. **歸一化座標建議**：一律以 `x_norm` / `y_norm`（`0–1`）表示，並附上落地換算式與依 `coord_profile.json` 計算的 `logical`／`physical` 預覽。
6. **建議人工檢查欄位與日誌尾段**：供人工於 Studio UI 或透過受治理流程調整之建議，以及 `logs_tail`。

---

## 4. 歸一化座標 ↔ 邏輯／實體座標換算契約

為確保診斷報告跨解析度／跨螢幕可攜且與 [`scripts/coord_convert.py`](../scripts/coord_convert.py) 並存：

1. **截圖像素 → 歸一化座標（報告內唯一建議格式）**：
   ```text
   x_norm = clamp(px / source_image_size.w, 0.0, 1.0)
   y_norm = clamp(py / source_image_size.h, 0.0, 1.0)
   ```
2. **歸一化座標 → 工作流邏輯座標（`norm_to_logical`）**：
   ```text
   logical_x = round(x_norm × coord_profile.logical.w)
   logical_y = round(y_norm × coord_profile.logical.h)
   ```
3. **落地至 OS 實體桌面座標（`norm_to_physical` → `coord_convert.to_physical`）**：
   ```text
   physical_x = round(coord_profile.left + coord_profile.origin_correction.dx + logical_x × coord_profile.dpi_scale)
   physical_y = round(coord_profile.top  + coord_profile.origin_correction.dy + logical_y × coord_profile.dpi_scale)
   ```

> 若在邏輯層需直接檢視套用 `origin_correction` 後的偏移，可使用 `norm_to_logical(..., apply_origin_correction=True)`（額外加上 `origin_correction.{dx,dy} / dpi_scale`）；實際送往 `coord_convert.to_physical` 時請維持預設 `False` 以避免重複套用。

---

## 5. `risk_level` 閘門規則

| `risk_level` | 推斷規則 | 層 A 處理原則 | 未來 M2 自動化權限 |
| :--- | :--- | :--- | :--- |
| `read` | 唯讀／導航／等待／條件檢查／無破壞語意之一般點擊（`hover`、`scroll`、`wait`、`wait_stable`、`window_action`、一般 `click`） | 正常產出 `report.md` 與建議座標 | 允許進入受治理自動調參候選 |
| `write` | 輸入文字、快捷鍵、拖放、設變數（`type_text`、`key_combo`、`drag_drop`、`set_var`） | 產出 `report.md`，標註寫入風險供人工覆核 | 須受 `ai_edit_policy` 與版本快照保護 |
| `destructive` | 含 `delete`/`remove`/`submit`/`confirm`/`pay`/`刪除`/`送出`/`提交`/`付款` 等語意之點擊，或 `Delete`/`Alt+F4`/`Cmd+Q` 鍵盤指令 | **報告強制標記「僅人工，禁 AI 代行」**，telemetry `outcome="manual_only_destructive"` | **永久禁止 AI 自動代行或自動重送**，僅允許人工介入 |

---

## 6. 遙測結構與未來 M2 四段優化管線銜接點

每筆事件依 [`scripts/telemetry_schema.json`](../scripts/telemetry_schema.json) 追加至 `telemetry.jsonl`，作為未來 **M2 四段優化管線**的資料底座：

1. **段 1 — 失敗聚類（Ingest & Cluster）**：消費 `telemetry.jsonl` 中 `event=failed|formed|rescue_attempt` 之 `(workflow, step_idx, match_score, risk_level)` 與對應 `bundle.json`，彙整高頻失敗熱點（自動排除 `staleness_warning=true` 的過期樣本）。
2. **段 2 — 風險過濾與策略路由（Policy Gate）**：先依 `risk_level` 擋下所有 `destructive` 步驟（轉人工佇列），再依工作流 `ai_edit_policy` 決定允許 `ai_safe_patch` 或僅建議人工處理。
3. **段 3 — 離線候選修正生成（Offline Patch Proposal）**：結合 `target_crop.png`、`expected_template.png` 與 `report.md` 內的 `x_norm/y_norm`（經 `coord_convert.py` 接地為 `logical`），產生候選調整（如相似度微調、ROI 擴張或備援模板建議），絕不直接覆寫原工作流。
4. **段 4 — 回歸驗證與閉環遙測（Verify & Close Loop）**：經受治理管道（`patch_workflow` + `.history/` 快照 + `--check-workflow` Preflight）驗證成功後，於 `telemetry.jsonl` 追加 `event="rescue_ok"` 完成閉環指標統計。
