#!/usr/bin/env bash
#
# 用途：將 0-tokens 工作流包成可由 Orca orchestration worker 派單與結算的橋接命令。
#
# 用法：
#   bash scripts/orca_workflow_bridge.sh --list
#   bash scripts/orca_workflow_bridge.sh --workflow "Gemini 查詢" --var "query=今天台北天氣"
#   bash scripts/orca_workflow_bridge.sh --workflow "既有流程" --var "a=1" --var "b=2"
#
# 依賴：同目錄 run_0tokens.sh、python3；jq 可用時優先用 jq 取出最後一個結果 JSON。
# 互斥鎖：python3 標準庫 fcntl.flock 對 $TMPDIR/orca_bridge.lock 加排他鎖。

set -euo pipefail

orca_workflow_bridge_usage() {
  echo 'Usage: bash scripts/orca_workflow_bridge.sh --list | --workflow "<name>" [--var "k=v" ...]' >&2
}

orca_workflow_bridge_utc_now() {
  date -u +%FT%TZ
}

orca_workflow_bridge_validate_v2() {
  local program
  program="$(cat <<'PY'
import json
import sys
from datetime import datetime

required = {
    "ok": bool,
    "workflow": str,
    "started_at": str,
    "finished_at": str,
    "duration_sec": (int, float, type(None)),
    "steps": (int, type(None)),
    "error_code": str,
    "error": (str, type(None)),
}
error_codes = {
    "E_OK",
    "E_PREFLIGHT",
    "E_TIMEOUT",
    "E_NO_RESULT",
    "E_WORKFLOW_NOT_FOUND",
    "E_DRIFT_ABORT",
    "E_UNKNOWN",
}

try:
    data = json.load(sys.stdin)
except json.JSONDecodeError as exc:
    print(f"WORKFLOW_RESULT v2 JSON is invalid: {exc}", file=sys.stderr)
    raise SystemExit(2)

if not isinstance(data, dict):
    print("WORKFLOW_RESULT v2 must be a JSON object", file=sys.stderr)
    raise SystemExit(2)

missing = [key for key in required if key not in data]
if missing:
    print(f"missing required fields: {', '.join(missing)}", file=sys.stderr)
    raise SystemExit(2)

for key, expected_type in required.items():
    value = data[key]
    if expected_type is bool:
        valid = isinstance(value, bool)
    elif expected_type in (int, float):
        valid = isinstance(value, expected_type) and not isinstance(value, bool)
    elif expected_type == (int, float, type(None)):
        valid = value is None or (
            isinstance(value, (int, float)) and not isinstance(value, bool)
        )
    elif expected_type == (int, type(None)):
        valid = value is None or (
            isinstance(value, int) and not isinstance(value, bool)
        )
    else:
        valid = isinstance(value, expected_type)
    if not valid:
        print(f"field {key} has invalid type: {value!r}", file=sys.stderr)
        raise SystemExit(2)

for key in ("started_at", "finished_at"):
    try:
        datetime.fromisoformat(data[key].replace("Z", "+00:00"))
    except ValueError:
        print(f"field {key} is not ISO8601: {data[key]!r}", file=sys.stderr)
        raise SystemExit(2)

    if data["error_code"] not in error_codes:
        print(f"field error_code has invalid enum value: {data['error_code']!r}", file=sys.stderr)
        raise SystemExit(2)
PY
)"
  python3 -c "$program"
}

orca_workflow_bridge_extract_result_json() {
  local raw_file="$1"
  local extracted=""

  if command -v jq >/dev/null 2>&1; then
    extracted="$(
      jq -c -n '
        [
          inputs
          | select(
              type == "object"
              and (
                has("ok")
                or has("workflow")
                or has("duration_sec")
                or has("steps_executed")
                or has("output")
                or has("error")
              )
            )
        ]
        | last
      ' "$raw_file" 2>/dev/null || true
    )"
  fi

  if [[ -n "$extracted" && "$extracted" != "null" ]]; then
    printf '%s\n' "$extracted"
    return 0
  fi

  python3 - "$raw_file" <<'PY'
import json
import re
import sys
from pathlib import Path

expected_keys = {
    "ok",
    "workflow",
    "duration_sec",
    "steps_executed",
    "output",
    "error",
}

try:
    raw = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
    decoder = json.JSONDecoder()
    candidate = None
    for match in re.finditer(r"(?m)^[ \t]*\{", raw):
        try:
            value, _ = decoder.raw_decode(raw, match.end() - 1)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and expected_keys.intersection(value):
            candidate = value
    if candidate is None:
        raise ValueError("run_0tokens.sh did not print a parseable result JSON")
    print(json.dumps(candidate, ensure_ascii=False))
except Exception as exc:
    print(f"bridge error: {exc}", file=sys.stderr)
    raise SystemExit(1)
PY
}

orca_workflow_bridge_output_tail() {
  python3 -c '
import json
import sys

data = json.load(sys.stdin)
output = data.get("output")
if output is None:
    output = ""
elif not isinstance(output, str):
    output = json.dumps(output, ensure_ascii=False)
lines = output.splitlines()[-5:]
sys.stdout.write("\n".join(line[:120] for line in lines))
'
}

orca_workflow_bridge_normalize_result() {
  local workflow="$1"
  local started_at="$2"
  local finished_at="$3"

  python3 -c '
import json
import sys

workflow, started_at, finished_at = sys.argv[1:4]
try:
    data = json.load(sys.stdin)
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
        raise ValueError("result JSON must contain a boolean ok field")
except Exception as exc:
    print(f"bridge error: cannot normalize result JSON: {exc}", file=sys.stderr)
    raise SystemExit(1)

duration = data.get("duration_sec")
if isinstance(duration, bool) or not isinstance(duration, (int, float)):
    duration = None

steps = data.get("steps_executed")
if steps is None:
    steps = data.get("steps")
if isinstance(steps, bool) or not isinstance(steps, int):
    steps = None

error = data.get("error")
if error is not None and not isinstance(error, str):
    error = json.dumps(error, ensure_ascii=False)

if data["ok"]:
    error_code = "E_OK"
else:
    error_text = (error or "").lower()
    drift_blocked = (
        ("drift" in error_text or "漂移" in (error or ""))
        and ("block" in error_text or "擋下" in (error or "") or "阻擋" in (error or ""))
    )
    error_code = "E_DRIFT_ABORT" if drift_blocked else "E_UNKNOWN"

result = {
    "ok": data["ok"],
    "workflow": data.get("workflow") or workflow,
    "started_at": started_at,
    "finished_at": finished_at,
    "duration_sec": duration,
    "steps": steps,
    "error_code": error_code,
    "error": error,
}
print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
' "$workflow" "$started_at" "$finished_at"
}

orca_workflow_bridge_error_result() {
  local workflow="$1"
  local started_at="$2"
  local finished_at="$3"
  local error_code="$4"
  local error_message="$5"

  python3 -c '
import json
import sys

workflow, started_at, finished_at, error_code, error = sys.argv[1:6]
print(json.dumps({
    "ok": False,
    "workflow": workflow,
    "started_at": started_at,
    "finished_at": finished_at,
    "duration_sec": None,
    "steps": None,
    "error_code": error_code,
    "error": error,
}, ensure_ascii=False, separators=(",", ":")))
' "$workflow" "$started_at" "$finished_at" "$error_code" "$error_message"
}

orca_workflow_bridge_classify_runner_failure() {
  local stderr_file="$1"

  if [[ ! -s "$stderr_file" ]]; then
    printf 'E_NO_RESULT\n'
    return 0
  fi
  if grep -Eq '找不到.*workflow|workflow.*找不到' "$stderr_file"; then
    printf 'E_WORKFLOW_NOT_FOUND\n'
    return 0
  fi
  if grep -Eq 'Preflight|preflight|engine not found|python3 not found|mktemp' "$stderr_file"; then
    printf 'E_PREFLIGHT\n'
    return 0
  fi
  printf 'E_NO_RESULT\n'
}

orca_workflow_bridge_try_lock_once() {
  local lock_fd="$1"

  python3 -c '
import fcntl
import sys

try:
    fcntl.flock(int(sys.argv[1]), fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    raise SystemExit(1)
' "$lock_fd"
}

orca_workflow_bridge_acquire_lock() {
  local lock_file="${TMPDIR:-/tmp}/orca_bridge.lock"
  local attempt

  if ! exec 9>>"$lock_file"; then
    return 1
  fi
  for attempt in 1 2; do
    if orca_workflow_bridge_try_lock_once 9; then
      return 0
    fi
    if [[ "$attempt" -eq 1 ]]; then
      sleep 3
    fi
  done
  return 1
}

orca_workflow_bridge_complete() {
  local result_json="$1"
  local exit_code="$2"
  local output_tail="$3"
  local workflow="$4"
  local var_count="$5"
  local log_file="$6"
  local validation_error=""

  if ! validation_error="$(printf '%s\n' "$result_json" | orca_workflow_bridge_validate_v2 2>&1)"; then
    local fallback_finished_at
    fallback_finished_at="$(orca_workflow_bridge_utc_now)"
    result_json="$(
      orca_workflow_bridge_error_result \
        "$workflow" \
        "$(orca_workflow_bridge_utc_now)" \
        "$fallback_finished_at" \
        E_UNKNOWN \
        "WORKFLOW_RESULT v2 validation failed: $validation_error"
    )"
    output_tail=""
    exit_code=2
  fi

  printf 'WORKFLOW_RESULT: %s\n' "$result_json"
  if [[ -n "$output_tail" ]]; then
    printf 'OUTPUT_TAIL: %s\n' "$output_tail"
  fi

  printf '%s\n' "$result_json" | python3 -c '
import json
import sys

record = json.load(sys.stdin)
record["args"] = {"workflow": sys.argv[1], "var_count": int(sys.argv[2])}
print(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
' "$workflow" "$var_count" >>"$log_file"

  return "$exit_code"
}

orca_workflow_bridge_main() {
  local workflow=""
  local var_values=()
  local runner_args=()
  local stderr_file=""
  local stdout_file=""
  local temp_dir=""
  local script_dir=""
  local repo_root=""
  local log_dir=""
  local log_file=""
  local started_at=""
  local finished_at=""
  local extracted_json=""
  local result_json=""
  local output_tail=""
  local runner_rc=0
  local final_rc=0
  local run_rc=0
  local list_only=false

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --list)
        list_only=true
        shift
        ;;
      --workflow)
        [[ $# -ge 2 ]] || { orca_workflow_bridge_usage; return 1; }
        workflow="$2"
        shift 2
        ;;
      --var)
        [[ $# -ge 2 ]] || { orca_workflow_bridge_usage; return 1; }
        [[ "$2" == *=* ]] || { orca_workflow_bridge_usage; return 1; }
        runner_args+=(--var "$2")
        var_values+=("$2")
        shift 2
        ;;
      *)
        orca_workflow_bridge_usage
        return 1
        ;;
    esac
  done

  script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  repo_root="$(cd "$script_dir/.." && pwd)"
  if [[ "$list_only" == true ]]; then
    command -v python3 >/dev/null 2>&1 || { echo "bridge error: python3 not found" >&2; return 1; }
    python3 "$script_dir/workflow_registry.py" \
      "$repo_root/saved_workflows" \
      "$repo_root/logs/orca_bridge_log.jsonl" || return $?
    return 0
  fi

  [[ -n "$workflow" ]] || { orca_workflow_bridge_usage; return 1; }
  command -v python3 >/dev/null 2>&1 || { echo "bridge error: python3 not found" >&2; return 1; }

  log_dir="$repo_root/logs"
  log_file="$log_dir/orca_bridge_log.jsonl"
  if ! mkdir -p "$log_dir"; then
    echo "bridge error: cannot create $log_dir" >&2
    return 1
  fi

  started_at="$(orca_workflow_bridge_utc_now)"
  if ! orca_workflow_bridge_acquire_lock; then
    finished_at="$(orca_workflow_bridge_utc_now)"
    result_json="$(
      orca_workflow_bridge_error_result \
        "$workflow" \
        "$started_at" \
        "$finished_at" \
        E_UNKNOWN \
        "另一個工作流執行中"
    )"
    orca_workflow_bridge_complete \
      "$result_json" 3 "" "$workflow" "${#var_values[@]}" "$log_file" || final_rc=$?
    exit "$final_rc"
  fi

  local runner="$script_dir/run_0tokens.sh"
  if ! temp_dir="$(mktemp -d "${TMPDIR:-/tmp}/orca_workflow_bridge.XXXXXXXX")"; then
    finished_at="$(orca_workflow_bridge_utc_now)"
    result_json="$(
      orca_workflow_bridge_error_result \
        "$workflow" \
        "$started_at" \
        "$finished_at" \
        E_PREFLIGHT \
        "mktemp failed"
    )"
    orca_workflow_bridge_complete \
      "$result_json" 1 "" "$workflow" "${#var_values[@]}" "$log_file" || final_rc=$?
    exit "$final_rc"
  fi
  stdout_file="$temp_dir/stdout"
  stderr_file="$temp_dir/stderr"
  trap 'rm -rf "${temp_dir:-}"' EXIT

  if [[ ! -f "$runner" ]]; then
    finished_at="$(orca_workflow_bridge_utc_now)"
    result_json="$(
      orca_workflow_bridge_error_result \
        "$workflow" \
        "$started_at" \
        "$finished_at" \
        E_PREFLIGHT \
        "runner not found: $runner"
    )"
    orca_workflow_bridge_complete \
      "$result_json" 1 "" "$workflow" "${#var_values[@]}" "$log_file" || final_rc=$?
    exit "$final_rc"
  fi

  if [[ ${#runner_args[@]} -eq 0 ]]; then
    runner_args=(--workflow "$workflow")
  else
    runner_args=(--workflow "$workflow" "${runner_args[@]}")
  fi
  set +e
  LC_ALL=C LANG=C bash "$runner" "${runner_args[@]}" >"$stdout_file" 2>"$stderr_file"
  runner_rc=$?
  set -e
  finished_at="$(orca_workflow_bridge_utc_now)"

  if ! extracted_json="$(orca_workflow_bridge_extract_result_json "$stdout_file")"; then
    local error_code
    error_code="$(orca_workflow_bridge_classify_runner_failure "$stderr_file")"
    result_json="$(
      orca_workflow_bridge_error_result \
        "$workflow" \
        "$started_at" \
        "$finished_at" \
        "$error_code" \
        "run_0tokens.sh did not print a parseable result JSON (rc=$runner_rc)"
    )"
    if [[ -s "$stderr_file" ]]; then
      cat "$stderr_file" >&2
    fi
    final_rc=1
    if [[ "$error_code" == "E_WORKFLOW_NOT_FOUND" || "$error_code" == "E_PREFLIGHT" ]]; then
      final_rc=1
    fi
  else
    output_tail="$(printf '%s\n' "$extracted_json" | orca_workflow_bridge_output_tail)"
    if ! result_json="$(printf '%s\n' "$extracted_json" | orca_workflow_bridge_normalize_result "$workflow" "$started_at" "$finished_at")"; then
      result_json="$(
        orca_workflow_bridge_error_result \
          "$workflow" \
          "$started_at" \
          "$finished_at" \
          E_NO_RESULT \
          "run_0tokens.sh result JSON failed v2 normalization"
      )"
      final_rc=1
    elif printf '%s' "$result_json" | python3 -c '
import json
import sys

raise SystemExit(0 if json.load(sys.stdin).get("ok") is True else 1)
' >/dev/null 2>&1; then
      final_rc=0
    else
      final_rc=1
    fi
  fi

  orca_workflow_bridge_complete \
    "$result_json" "$final_rc" "$output_tail" "$workflow" "${#var_values[@]}" "$log_file" || final_rc=$?
  exit "$final_rc"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  orca_workflow_bridge_main "$@"
fi
