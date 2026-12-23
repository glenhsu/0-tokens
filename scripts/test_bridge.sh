#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BRIDGE="$SCRIPT_DIR/orca_workflow_bridge.sh"
TESTS_RUN=0
TESTS_PASSED=0
TEMP_ROOT=""

cleanup() {
  if [[ -n "$TEMP_ROOT" && -d "$TEMP_ROOT" ]]; then
    rm -rf "$TEMP_ROOT"
  fi
}
trap cleanup EXIT

source "$BRIDGE"

TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/orca_workflow_bridge_test.XXXXXXXX")"

pass() {
  TESTS_PASSED=$((TESTS_PASSED + 1))
  printf 'PASS: %s\n' "$1"
}

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

run_test() {
  TESTS_RUN=$((TESTS_RUN + 1))
  "$@"
}

assert_contains() {
  local haystack="$1"
  local needle="$2"
  local message="$3"
  [[ "$haystack" == *"$needle"* ]] || fail "$message: expected to contain $needle, got: $haystack"
}

assert_rc() {
  local actual="$1"
  local expected="$2"
  local message="$3"
  [[ "$actual" -eq "$expected" ]] || fail "$message: expected rc=$expected, got rc=$actual"
}

json_field() {
  local json="$1"
  local field="$2"
  python3 -c '
import json
import sys

data = json.loads(sys.argv[1])
value = data[sys.argv[2]]
print("" if value is None else value)
' "$json" "$field"
}

test_missing_field_fails() {
  local missing_json='{"ok":true,"workflow":"test","started_at":"2026-12-24T00:00:00Z","finished_at":"2026-12-24T00:00:01Z","duration_sec":1,"steps":1,"error_code":"E_OK"}'
  local output=""
  local rc=0

  set +e
  output="$(printf '%s\n' "$missing_json" | orca_workflow_bridge_validate_v2 2>&1)"
  rc=$?
  set -e

  assert_rc "$rc" 2 "missing required field"
  assert_contains "$output" "error" "missing required field diagnostic"
  pass "validator rejects missing required field"
}

test_complete_fields_pass() {
  local complete_json='{"ok":true,"workflow":"test","started_at":"2026-12-24T00:00:00Z","finished_at":"2026-12-24T00:00:01Z","duration_sec":1.25,"steps":2,"error_code":"E_OK","error":null}'
  local output=""

  output="$(printf '%s\n' "$complete_json" | orca_workflow_bridge_validate_v2)"
  assert_contains "$output" "" "complete valid JSON"
  pass "validator accepts complete v2 JSON"
}

test_runner_failure_maps_unknown() {
  local json='{"ok":false,"workflow":"drift-test","duration_sec":1,"steps_executed":1,"output":"","error":"verification failed"}'
  local result=""

  result="$(printf '%s\n' "$json" | orca_workflow_bridge_normalize_result "drift-test" "2026-12-24T00:00:00Z" "2026-12-24T00:00:01Z")"
  [[ "$(json_field "$result" error_code)" == "E_UNKNOWN" ]] || fail "generic runner failure must map to E_UNKNOWN"
  pass "runner ok=false maps to E_UNKNOWN"
}

test_runner_failure_maps_drift() {
  local json='{"ok":false,"workflow":"drift-test","duration_sec":1,"steps_executed":1,"output":"","error":"[DRIFT] 已擋下（block 模式）"}'
  local result=""

  result="$(printf '%s\n' "$json" | orca_workflow_bridge_normalize_result "drift-test" "2026-12-24T00:00:00Z" "2026-12-24T00:00:01Z")"
  [[ "$(json_field "$result" error_code)" == "E_DRIFT_ABORT" ]] || fail "drift abort must map to E_DRIFT_ABORT"
  pass "runner drift failure maps to E_DRIFT_ABORT"
}

make_bridge_case() {
  local case_name="$1"
  local runner_stdout="$2"
  local runner_stderr="$3"
  local case_dir="$TEMP_ROOT/$case_name"

  mkdir -p "$case_dir/scripts"
  cp "$BRIDGE" "$case_dir/scripts/orca_workflow_bridge.sh"
  cat >"$case_dir/scripts/run_0tokens.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' '$runner_stderr' >&2
printf '%s\n' '$runner_stdout'
EOF
  chmod +x "$case_dir/scripts/run_0tokens.sh" "$case_dir/scripts/orca_workflow_bridge.sh"
  printf '%s' "$case_dir"
}

test_no_result_and_workflow_mapping() {
  local generic_dir unknown_dir not_found_dir preflight_dir output rc=0 result=""

  generic_dir="$(make_bridge_case "no-result-generic" "not-json" "")"
  set +e
  output="$(TMPDIR="$generic_dir" bash "$generic_dir/scripts/orca_workflow_bridge.sh" --workflow "generic" 2>"$generic_dir/bridge_stderr.log")"
  rc=$?
  set -e
  assert_rc "$rc" 1 "generic no-result bridge"
  result="$(printf '%s\n' "$output" | sed -n 's/^WORKFLOW_RESULT: //p' | head -n 1)"
  [[ -n "$result" ]] || fail "generic no-result output must contain WORKFLOW_RESULT line, got: $output"
  [[ "$(json_field "$result" error_code)" == "E_NO_RESULT" ]] || fail "generic no-result must map to E_NO_RESULT"

  not_found_dir="$(make_bridge_case "workflow-not-found" "not-json" "Preflight 擋下：找不到 workflow 檔案")"
  set +e
  output="$(TMPDIR="$not_found_dir" bash "$not_found_dir/scripts/orca_workflow_bridge.sh" --workflow "missing" 2>"$not_found_dir/bridge_stderr.log")"
  rc=$?
  set -e
  assert_rc "$rc" 1 "workflow-not-found bridge"
  result="$(printf '%s\n' "$output" | sed -n 's/^WORKFLOW_RESULT: //p' | head -n 1)"
  [[ -n "$result" ]] || fail "workflow-not-found output must contain WORKFLOW_RESULT line, got: $output"
  [[ "$(json_field "$result" error_code)" == "E_WORKFLOW_NOT_FOUND" ]] || fail "missing workflow must map to E_WORKFLOW_NOT_FOUND"

  preflight_dir="$(make_bridge_case "preflight" "not-json" "Preflight failed")"
  set +e
  output="$(TMPDIR="$preflight_dir" bash "$preflight_dir/scripts/orca_workflow_bridge.sh" --workflow "bad-coordinates" 2>"$preflight_dir/bridge_stderr.log")"
  rc=$?
  set -e
  assert_rc "$rc" 1 "preflight bridge"
  result="$(printf '%s\n' "$output" | sed -n 's/^WORKFLOW_RESULT: //p' | head -n 1)"
  [[ -n "$result" ]] || fail "preflight output must contain WORKFLOW_RESULT line, got: $output"
  [[ "$(json_field "$result" error_code)" == "E_PREFLIGHT" ]] || fail "preflight failure must map to E_PREFLIGHT"

  pass "no-result, workflow-not-found, and preflight mappings work"
}

test_lock_contention_exits_3() {
  local case_dir="$TEMP_ROOT/lock-contention"
  local lock_file="$case_dir/orca_bridge.lock"
  local ready_file="$case_dir/locked"
  local output=""
  local rc=0
  local holder_pid=""
  local waited=0

  make_bridge_case "lock-contention" '{"ok":true}' "" >/dev/null
  python3 -u -c '
import fcntl
import sys
import time

lock_file = sys.argv[1]
ready_file = sys.argv[2]
handle = open(lock_file, "a+b")
fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
open(ready_file, "w").write("locked\n")
time.sleep(8)
' "$lock_file" "$ready_file" &
  holder_pid=$!

  while [[ ! -s "$ready_file" && "$waited" -lt 40 ]]; do
    sleep 0.05
    waited=$((waited + 1))
  done
  [[ -s "$ready_file" ]] || fail "lock holder did not acquire test lock"

  set +e
  output="$(TMPDIR="$case_dir" bash "$case_dir/scripts/orca_workflow_bridge.sh" --workflow "locked" 2>"$case_dir/bridge_stderr.log")"
  rc=$?
  set -e

  kill "$holder_pid" 2>/dev/null || true
  wait "$holder_pid" 2>/dev/null || true

  assert_rc "$rc" 3 "locked bridge"
  result="$(printf '%s\n' "$output" | sed -n 's/^WORKFLOW_RESULT: //p' | head -n 1)"
  [[ -n "$result" ]] || fail "lock contention output must contain WORKFLOW_RESULT line, got: $output"
  [[ "$(json_field "$result" error_code)" == "E_UNKNOWN" ]] || fail "lock contention must use E_UNKNOWN"
  assert_contains "$output" "另一個工作流執行中" "lock contention message"
  pass "lock contention exits 3 after retry"
}

run_test test_missing_field_fails
run_test test_complete_fields_pass
run_test test_runner_failure_maps_unknown
run_test test_runner_failure_maps_drift
run_test test_no_result_and_workflow_mapping
run_test test_lock_contention_exits_3

printf '\n%d/%d PASS\n' "$TESTS_PASSED" "$TESTS_RUN"
[[ "$TESTS_PASSED" -eq "$TESTS_RUN" ]]
