# WORKFLOW_RESULT v2 Schema

`orca_workflow_bridge.sh` 每次結算時，STDOUT 的第一行輸出：

```text
WORKFLOW_RESULT: {JSON}
```

JSON 本體遵循 WORKFLOW_RESULT v2。若 runner 有可顯示的輸出，bridge 可在下一行附加：

```text
OUTPUT_TAIL: <最多 5 行，每行最多 120 字元>
```

`OUTPUT_TAIL` 是供人閱讀的觀測摘要，**不是 WORKFLOW_RESULT v2 JSON 的一部分**，也不得取代結構化結果。

## 必填欄位

| 欄位 | 型別 | 定義 |
| --- | --- | --- |
| `ok` | `bool` | 工作流是否成功完成。 |
| `workflow` | `string` | 工作流名稱或 runner 回報的工作流識別。 |
| `started_at` | `string` | bridge 開始執行時間，ISO8601 UTC，例如 `2026-12-24T00:00:00Z`。 |
| `finished_at` | `string` | bridge 完成或失敗時間，ISO8601 UTC。 |
| `duration_sec` | `number \| null` | runner 提供的執行秒數；無法取得時為 `null`。 |
| `steps` | `integer \| null` | 已執行步驟數，取 runner 的 `steps_executed` 或 `steps`；無法取得時為 `null`。 |
| `error_code` | `string enum` | 結構化錯誤碼，見下表。 |
| `error` | `string \| null` | 錯誤訊息；成功或無額外訊息時為 `null`。 |

`error_code` 只允許：

- `E_OK`
- `E_PREFLIGHT`
- `E_TIMEOUT`
- `E_NO_RESULT`
- `E_WORKFLOW_NOT_FOUND`
- `E_DRIFT_ABORT`
- `E_UNKNOWN`

## 錯誤映射

- `mktemp` 或 runner 前置檢查失敗：`E_PREFLIGHT`
- 找不到工作流：`E_WORKFLOW_NOT_FOUND`
- 無法解析 runner 結果 JSON，且無更具體的原因：`E_NO_RESULT`
- runner 回傳 `ok=false`：`E_UNKNOWN`
- runner 回傳 `ok=false`，且 `error` 可辨識為 drift 擋下：`E_DRIFT_ABORT`
- WORKFLOW_RESULT v2 欄位或型別驗證失敗：bridge 自身以退出碼 `2` 報錯
- 工作流互斥鎖取得失敗：`E_UNKNOWN`、訊息 `另一個工作流執行中`、退出碼 `3`

注意：bridge 呼叫 `run_0tokens.sh` 時固定帶 `LC_ALL=C LANG=C`。macOS 內建 bash 3.2 在 UTF-8 locale 下，會把緊鄰 `$WORKFLOW` 後的多字節標點（如 `」`）誤併入變數名而報 unbound variable，並經 EXIT trap 掩蓋成退出碼 0，導致「找不到工作流」的錯誤訊息無法送達 bridge；改用 C locale（位元組語意）即可規避。Python 子進程不受影響（CPython 對 C locale 自動啟用 UTF-8 coercion）。

## 觀測性 JSONL

每次 bridge 執行，無論成功或失敗，都會附加一行 JSON 到：

```text
logs/orca_bridge_log.jsonl
```

每一行是獨立合法 JSON，內容包含 WORKFLOW_RESULT v2 全部欄位，另加：

```json
{
  "args": {
    "workflow": "工作流名稱",
    "var_count": 0
  }
}
```

`args` 只記錄呼叫摘要，不記錄 `--var` 的值，避免敏感資料進入觀測日志。

## 互斥鎖

bridge 使用 Python 3 標準庫 `fcntl.flock`，對：

```text
$TMPDIR/orca_bridge.lock
```

以 `LOCK_EX | LOCK_NB` 取得排他鎖。第一次未取得時等待 3 秒後重試一次；第二次仍未取得即退出碼 `3`。此實作相容於 macOS，不需要 Linux 專屬的 `/usr/bin/flock`。

## 驗證

`orca_workflow_bridge_validate_v2` 使用 Python 3 標準庫逐欄檢查：

- 必填欄位是否存在
- `ok` 是否為真正的 JSON boolean
- `workflow`、`error_code` 是否為字串
- 時間是否為 ISO8601
- `duration_sec` 是否為 number 或 null
- `steps` 是否為 integer 或 null
- `error_code` 是否屬於允許的 enum

驗證失敗時，bridge 自身輸出錯誤並以退出碼 `2` 結束。此檢查不依賴 `jsonschema` 或 `jq`。
