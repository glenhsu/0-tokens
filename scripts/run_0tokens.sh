#!/usr/bin/env bash
# AI agent terminal helper for 0 Tokens desktop workflows on macOS (and Linux).
#
# Engine discovery (first match wins — the directory containing replay_actions.py):
#   1. $ZERO_TOKENS_DIR                    — set this to your engine dir (recommended)
#   2. ~/0-Tokens-Mac-Hermes               — default install location
#   3. ~/Desktop/0-Tokens-Mac-Hermes
#   4. three levels above this script      — skill installed inside the engine tree
#
# Usage:
#   bash run_0tokens.sh --list
#   bash run_0tokens.sh --studio
#   bash run_0tokens.sh --workflow "Gemini 查詢" --var "query=今天台北天氣"

set -euo pipefail

resolve_app_dir() {
  for cand in \
    "${ZERO_TOKENS_DIR:-}" \
    "$HOME/0-Tokens-Mac-Hermes" \
    "$HOME/Desktop/0-Tokens-Mac-Hermes" \
    "$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." 2>/dev/null && pwd || true)"
  do
    if [[ -n "$cand" && -f "$cand/replay_actions.py" ]]; then
      echo "$cand"
      return 0
    fi
  done
  echo "Error: 0-Tokens engine not found (no directory containing replay_actions.py). Set ZERO_TOKENS_DIR to your engine directory, e.g.: export ZERO_TOKENS_DIR=\"\$HOME/0-Tokens-Mac-Hermes\"" >&2
  exit 1
}

APP_DIR="$(resolve_app_dir)"
if [[ -x "$APP_DIR/.venv/bin/python" ]]; then
  PY_BIN="$APP_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY_BIN="$(command -v python3)"
else
  echo "Error: python3 not found." >&2
  exit 1
fi

MODE="replay"
WORKFLOW=""
VARS=()

# 一次性清掃：清除歷史 preflight 殘留（含舊版字面 XXXXXX 檔名），避免二次執行撞名。
rm -f "${TMPDIR:-/tmp}"/0tokens_coord_preflight.* 2>/dev/null || true

while [[ $# -gt 0 ]]; do
  case "$1" in
    --list)
      MODE="list"
      shift
      ;;
    --studio)
      MODE="studio"
      shift
      ;;
    --workflow|-w)
      [[ $# -ge 2 ]] || { echo "Error: --workflow needs a value. Usage: $0 --workflow '<name>' [--var 'key=val']" >&2; exit 1; }
      WORKFLOW="$2"
      shift 2
      ;;
    --var|-v)
      [[ $# -ge 2 ]] || { echo "Error: --var needs a key=value pair. Example: --var \"query=hello\"" >&2; exit 1; }
      VARS+=("--var" "$2")
      shift 2
      ;;
    *)
      if [[ -z "$WORKFLOW" ]]; then
        WORKFLOW="$1"
      fi
      shift
      ;;
  esac
done

if [[ "$MODE" == "studio" ]]; then
  nohup "$PY_BIN" "$APP_DIR/app.py" >/tmp/0tokens_studio.log 2>&1 &
  echo '{"ok": true, "message": "0 Tokens Studio launched on http://127.0.0.1:8765"}'
  exit 0
fi

if [[ "$MODE" == "list" ]]; then
  "$PY_BIN" - "$APP_DIR/saved_workflows" <<'PY'
import json, sys
from pathlib import Path
wf_dir = Path(sys.argv[1])
items = []
if wf_dir.is_dir():
    for f in sorted(wf_dir.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        items.append({
            "name": d.get("name") or f.stem,
            "filename": f.name,
            "ai_edit_policy": d.get("ai_edit_policy") or "human_only",
            "step_count": len(d.get("actions") or []),
            "variables": [v.get("name", "") for v in (d.get("variables") or [])],
        })
print(json.dumps({"workflows": items}, ensure_ascii=False, indent=2))
PY
  exit 0
fi

if [[ -z "$WORKFLOW" ]]; then
  echo "Usage: $0 --list | --studio | --workflow '<name>' [--var 'key=val']" >&2
  exit 1
fi

# --- Layer 3: 派工前座標 Preflight（通過才放行引擎；不一致會自動換算或擋下） ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFLIGHT_SCRIPT="$SCRIPT_DIR/preflight_coord.py"
COORD_PROFILE="${COORD_PROFILE:-$SCRIPT_DIR/../coord_profile.json}"
# macOS BSD mktemp 僅在 X 為模板末尾時展開——尾綴 .json 會建成字面 XXXXXX 檔，
# 第二次執行即撞 "File exists"。X 放尾、無後綴；preflight --out 不在乎副檔名。
PREFLIGHT_TMP="$(mktemp "${TMPDIR:-/tmp}/0tokens_coord_preflight.XXXXXXXX")"
# EXIT trap：任何退出路徑（提前 return、set -e 中斷、正常退出）都清掉暫存工作流。
trap 'rm -f "$PREFLIGHT_TMP"' EXIT

WF_PATH=""
for cand in "$WORKFLOW" "$APP_DIR/saved_workflows/$WORKFLOW" "$APP_DIR/saved_workflows/$WORKFLOW.json"; do
  if [[ -f "$cand" ]]; then
    WF_PATH="$cand"
    break
  fi
done
if [[ -z "$WF_PATH" ]]; then
  echo "Preflight 擋下：找不到 workflow 檔案「$WORKFLOW」，無法驗證座標系。" >&2
  exit 2
fi

set +e
PREFLIGHT_OUT="$("$PY_BIN" "$PREFLIGHT_SCRIPT" --workflow "$WF_PATH" --profile "$COORD_PROFILE" --out "$PREFLIGHT_TMP" 2>&1)"
PREFLIGHT_RC=$?
set -e
echo "$PREFLIGHT_OUT"
if [[ $PREFLIGHT_RC -ne 0 ]]; then
  rm -f "$PREFLIGHT_TMP"
  echo "Preflight 未通過，引擎未啟動。" >&2
  exit "$PREFLIGHT_RC"
fi
if [[ -s "$PREFLIGHT_TMP" ]] && [[ "$PREFLIGHT_TMP" != "$WF_PATH" ]]; then
  WORKFLOW="$PREFLIGHT_TMP"
fi

exec "$PY_BIN" "$APP_DIR/replay_actions.py" "$WORKFLOW" "${VARS[@]}" --json
