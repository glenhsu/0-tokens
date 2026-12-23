#!/usr/bin/env bash
#
# 用途：將 0-tokens 工作流包成可由 Orca orchestration worker 派單與結算的橋接命令。
#
# 用法：
#   bash scripts/orca_workflow_bridge.sh --workflow "Gemini 查詢" --var "query=今天台北天氣"
#   bash scripts/orca_workflow_bridge.sh --workflow "既有流程" --var "a=1" --var "b=2"
#
# 依賴：同目錄 run_0tokens.sh、python3；jq 可用時優先用 jq 取出最後一個結果 JSON。

set -euo pipefail

orca_workflow_bridge_usage() {
  echo 'Usage: bash scripts/orca_workflow_bridge.sh --workflow "<name>" [--var "k=v" ...]' >&2
}

orca_workflow_bridge_extract_result_json() {
  local raw_stdout="$1"
  local extracted=""

  if command -v jq >/dev/null 2>&1; then
    extracted="$(
      printf '%s' "$raw_stdout" | jq -c -n '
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
      ' 2>/dev/null || true
    )"
  fi

  if [[ -n "$extracted" && "$extracted" != "null" ]]; then
    printf '%s\n' "$extracted"
    return 0
  fi

  python3 - "$raw_stdout" <<'PY'
import json
import re
import sys

expected_keys = {
    "ok",
    "workflow",
    "duration_sec",
    "steps_executed",
    "output",
    "error",
}

try:
    raw = sys.argv[1]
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

orca_workflow_bridge_format_result() {
  local workflow_fallback="${1:-}"

  python3 -c '
import json
import sys

workflow_fallback = sys.argv[1]

try:
    data = json.load(sys.stdin)
    if not isinstance(data, dict):
        raise ValueError("result JSON must be an object")
except Exception as exc:
    print(f"bridge error: cannot parse result JSON: {exc}", file=sys.stderr)
    raise SystemExit(1)

ok = data.get("ok") is True
summary = {
    "ok": ok,
    "workflow": data.get("workflow") or workflow_fallback or None,
    "duration_sec": data.get("duration_sec"),
    "steps": data.get("steps_executed"),
}
output = data.get("output")
if output is None:
    output = ""
elif not isinstance(output, str):
    output = json.dumps(output, ensure_ascii=False)

lines = output.splitlines()[-5:]
tail = "\n".join(line[:120] for line in lines)
print(f"WORKFLOW_RESULT: {json.dumps(summary, ensure_ascii=False)}")
print(f"OUTPUT_TAIL: {tail}")
raise SystemExit(0 if ok else 1)
' "$workflow_fallback"
}

orca_workflow_bridge_main() {
  local workflow=""
  local runner_args=()
  local raw_stdout=""
  stderr_file=""
  local run_rc=0

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --workflow)
        [[ $# -ge 2 ]] || { orca_workflow_bridge_usage; return 1; }
        workflow="$2"
        shift 2
        ;;
      --var)
        [[ $# -ge 2 ]] || { orca_workflow_bridge_usage; return 1; }
        [[ "$2" == *=* ]] || { orca_workflow_bridge_usage; return 1; }
        runner_args+=(--var "$2")
        shift 2
        ;;
      *)
        orca_workflow_bridge_usage
        return 1
        ;;
    esac
  done

  [[ -n "$workflow" ]] || { orca_workflow_bridge_usage; return 1; }
  command -v python3 >/dev/null 2>&1 || { echo "bridge error: python3 not found" >&2; return 1; }

  local script_dir
  script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  local runner="$script_dir/run_0tokens.sh"
  [[ -f "$runner" ]] || { echo "bridge error: $runner not found" >&2; return 1; }

  if [[ ${#runner_args[@]} -eq 0 ]]; then
    runner_args=(--workflow "$workflow")
  else
    runner_args=(--workflow "$workflow" "${runner_args[@]}")
  fi
  stderr_file="$(mktemp "${TMPDIR:-/tmp}/orca_workflow_bridge.XXXXXX")"
  trap 'rm -f "${stderr_file:-}"' EXIT

  set +e
  raw_stdout="$(bash "$runner" "${runner_args[@]}" 2>"$stderr_file")"
  run_rc=$?
  set -e

  local result_json
  if ! result_json="$(orca_workflow_bridge_extract_result_json "$raw_stdout")"; then
    if [[ -s "$stderr_file" ]]; then
      cat "$stderr_file" >&2
    fi
    return 1
  fi

  printf '%s\n' "$result_json" | orca_workflow_bridge_format_result "$workflow"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  orca_workflow_bridge_main "$@"
fi
