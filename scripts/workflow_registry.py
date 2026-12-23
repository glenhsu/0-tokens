#!/usr/bin/env python3
import argparse
import json
import sys
from pathlib import Path


EXECUTION_FIELDS = ("ok", "duration_sec", "finished_at")


def _record_identities(record):
    identities = set()
    workflow = record.get("workflow")
    if isinstance(workflow, str) and workflow:
        identities.add(workflow)

    args = record.get("args")
    if isinstance(args, dict):
        workflow = args.get("workflow")
        if isinstance(workflow, str) and workflow:
            identities.add(workflow)
    return identities


def _last_executions(log_path):
    executions = {}
    if not log_path.is_file():
        return executions

    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return executions

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue

        identities = _record_identities(record)
        if not identities:
            continue
        execution = {field: record.get(field) for field in EXECUTION_FIELDS}
        for identity in identities:
            executions[identity] = execution
    return executions


def scan(workflows_dir, log_path=None):
    workflows_path = Path(workflows_dir)
    if log_path is None:
        log_path = workflows_path.parent / "logs" / "orca_bridge_log.jsonl"
    else:
        log_path = Path(log_path)

    executions = _last_executions(log_path)
    rows = []
    if not workflows_path.is_dir():
        return rows

    for workflow_path in sorted(workflows_path.glob("*.json")):
        try:
            workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(workflow, dict):
            continue

        name = workflow.get("name")
        if not isinstance(name, str) or not name.strip():
            name = workflow_path.stem
        else:
            name = name.strip()
        actions = workflow.get("actions")
        actions_count = len(actions) if isinstance(actions, list) else 0

        identities = {name, workflow_path.stem}
        execution = None
        for identity in identities:
            if identity in executions:
                execution = executions[identity]
                break
        if execution is None:
            health = "never"
        elif execution.get("ok") is True:
            health = "ok"
        else:
            health = "fail"

        rows.append(
            {
                "name": name,
                "actions_count": actions_count,
                "last_executed": execution,
                "health": health,
            }
        )
    return rows


def _format_execution(execution):
    if execution is None:
        return "never"

    finished_at = execution.get("finished_at")
    if not isinstance(finished_at, str) or not finished_at:
        finished_at = "-"
    duration = execution.get("duration_sec")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        return finished_at
    return f"{finished_at} ({duration:g}s)"


def _table(rows):
    headers = ("NAME", "STEPS", "LAST_EXECUTED", "HEALTH")
    values = [
        (
            row["name"],
            str(row["actions_count"]),
            _format_execution(row["last_executed"]),
            row["health"],
        )
        for row in rows
    ]
    widths = [
        max(len(headers[index]), *(len(value[index]) for value in values))
        if values
        else len(headers[index])
        for index in range(len(headers))
    ]

    def render(cells):
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells)).rstrip()

    lines = [render(headers), render(["-" * width for width in widths])]
    lines.extend(render(value) for value in values)
    return "\n".join(lines)


def main(argv=None):
    script_dir = Path(__file__).resolve().parent
    repo_root = script_dir.parent
    parser = argparse.ArgumentParser(
        description="Scan saved workflows and report bridge health."
    )
    parser.add_argument(
        "workflows_dir",
        nargs="?",
        type=Path,
        default=repo_root / "saved_workflows",
    )
    parser.add_argument(
        "log_path",
        nargs="?",
        type=Path,
        default=None,
    )
    args = parser.parse_args(argv)

    log_path = args.log_path
    if log_path is None:
        log_path = args.workflows_dir.parent / "logs" / "orca_bridge_log.jsonl"
    print(_table(scan(args.workflows_dir, log_path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
