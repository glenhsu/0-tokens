#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REGISTRY="$SCRIPT_DIR/workflow_registry.py"
BRIDGE="$SCRIPT_DIR/orca_workflow_bridge.sh"
TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/orca_workflow_registry_test.XXXXXXXX")"
TESTS_RUN=0
TESTS_PASSED=0

cleanup() {
  if [[ -n "$TEMP_ROOT" && -d "$TEMP_ROOT" ]]; then
    rm -rf "$TEMP_ROOT"
  fi
}
trap cleanup EXIT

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

setup_fixtures() {
  local fixture_root="$1"

  mkdir -p "$fixture_root/saved_workflows" "$fixture_root/logs" "$fixture_root/scripts"
  cat >"$fixture_root/saved_workflows/alpha.json" <<'JSON'
{
  "name": "Alpha",
  "actions": [
    {"type": "wait", "duration_ms": 1},
    {"type": "wait", "duration_ms": 2}
  ]
}
JSON
  cat >"$fixture_root/saved_workflows/beta.json" <<'JSON'
{
  "name": "Beta",
  "actions": [
    {"type": "wait", "duration_ms": 3}
  ]
}
JSON
  cat >"$fixture_root/logs/orca_bridge_log.jsonl" <<'JSONL'
{"ok":false,"workflow":"Alpha","started_at":"2026-12-24T00:00:00Z","finished_at":"2026-12-24T00:00:01Z","duration_sec":0.5,"steps":2,"error_code":"E_UNKNOWN","error":"old failure","args":{"workflow":"Alpha","var_count":0}}
not-json
{"ok":true,"workflow":"Alpha","started_at":"2026-12-24T01:00:00Z","finished_at":"2026-12-24T01:00:02Z","duration_sec":1.5,"steps":2,"error_code":"E_OK","error":null,"args":{"workflow":"Alpha","var_count":0}}
JSONL
}

test_scan_fields_and_health() {
  local fixture_root="$TEMP_ROOT/scan"
  local output=""

  setup_fixtures "$fixture_root"
  output="$(python3 - "$REGISTRY" "$fixture_root/saved_workflows" "$fixture_root/logs/orca_bridge_log.jsonl" <<'PY'
import importlib.util
import json
import sys

registry_path, workflows_dir, log_path = sys.argv[1:]
spec = importlib.util.spec_from_file_location("workflow_registry", registry_path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
rows = module.scan(workflows_dir, log_path)
print(json.dumps(rows, ensure_ascii=False, sort_keys=True))
PY
  )"

  assert_contains "$output" '"actions_count": 2' "scan actions count"
  assert_contains "$output" '"actions_count": 1' "scan second actions count"
  assert_contains "$output" '"health": "ok"' "scan latest successful health"
  assert_contains "$output" '"health": "never"' "scan workflow without log record"
  assert_contains "$output" '"finished_at": "2026-12-24T01:00:02Z"' "scan latest execution timestamp"
  pass "scan reports fields and ok/never health"
}

test_cli_outputs_two_rows() {
  local fixture_root="$TEMP_ROOT/cli"
  local output=""

  setup_fixtures "$fixture_root"
  output="$(python3 "$REGISTRY" "$fixture_root/saved_workflows" "$fixture_root/logs/orca_bridge_log.jsonl")"

  assert_contains "$output" "Alpha" "CLI first workflow"
  assert_contains "$output" "Beta" "CLI second workflow"
  assert_contains "$output" "2026-12-24T01:00:02Z" "CLI latest execution"
  assert_contains "$output" "ok" "CLI successful health"
  assert_contains "$output" "never" "CLI missing health"
  pass "registry CLI prints a two-workflow table"
}

test_bridge_list_does_not_execute() {
  local fixture_root="$TEMP_ROOT/bridge"
  local output=""
  local rc=0
  local log_before=""
  local log_after=""

  setup_fixtures "$fixture_root"
  cp "$BRIDGE" "$fixture_root/scripts/orca_workflow_bridge.sh"
  cp "$REGISTRY" "$fixture_root/scripts/workflow_registry.py"
  cat >"$fixture_root/scripts/run_0tokens.sh" <<'SH'
#!/usr/bin/env bash
printf 'MUST_NOT_RUN\n'
exit 97
SH
  chmod +x "$fixture_root/scripts/run_0tokens.sh" "$fixture_root/scripts/orca_workflow_bridge.sh"
  log_before="$(cat "$fixture_root/logs/orca_bridge_log.jsonl")"

  set +e
  output="$(bash "$fixture_root/scripts/orca_workflow_bridge.sh" --list 2>&1)"
  rc=$?
  set -e
  log_after="$(cat "$fixture_root/logs/orca_bridge_log.jsonl")"

  [[ "$rc" -eq 0 ]] || fail "bridge --list exit code: expected 0, got $rc"
  [[ "$output" != *MUST_NOT_RUN* ]] || fail "bridge --list must not execute runner: $output"
  [[ "$log_before" == "$log_after" ]] || fail "bridge --list must not append workflow results"
  assert_contains "$output" "Alpha" "bridge list first workflow"
  assert_contains "$output" "Beta" "bridge list second workflow"
  pass "bridge --list exits 0 without running workflows"
}

run_test test_scan_fields_and_health
run_test test_cli_outputs_two_rows
run_test test_bridge_list_does_not_execute

printf '\n%d/%d PASS\n' "$TESTS_PASSED" "$TESTS_RUN"
[[ "$TESTS_PASSED" -eq "$TESTS_RUN" ]]
