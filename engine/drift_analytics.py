#!/usr/bin/env python3
"""讀取 drift JSONL 事件，統計誤報候選比例並給出模式建議。"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Optional, Union

DEFAULT_EVENT_PATH = Path("logs/drift_events.jsonl")
VALID_ACTIONS = {"logged", "blocked", "retried"}


def _parse_timestamp(value: Any) -> Optional[dt.datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def analyze(path: Union[str, Path] = DEFAULT_EVENT_PATH) -> dict:
    """統計事件；無效行會略過，檔案不存在時回傳零值統計。"""
    event_path = Path(path)
    mode_counts: Counter[str] = Counter()
    action_counts: Counter[str] = Counter()
    timestamps: list[dt.datetime] = []

    try:
        with event_path.open("r", encoding="utf-8") as stream:
            for raw_line in stream:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict) or event.get("action") not in VALID_ACTIONS:
                    continue
                mode = event.get("mode")
                if mode in {"observe", "block"}:
                    mode_counts[mode] += 1
                action_counts[str(event["action"])] += 1
                timestamp = _parse_timestamp(event.get("ts"))
                if timestamp is not None:
                    timestamps.append(timestamp)
    except OSError:
        pass

    total_events = sum(action_counts.values())
    blocked_count = action_counts["blocked"]
    timestamps.sort()
    time_span_seconds = (
        (timestamps[-1] - timestamps[0]).total_seconds()
        if len(timestamps) >= 2
        else 0.0
    )
    return {
        "total_events": total_events,
        "mode_counts": dict(mode_counts),
        "action_counts": dict(action_counts),
        "blocked_count": blocked_count,
        "false_positive_rate": blocked_count / total_events if total_events else 0.0,
        "time_span": time_span_seconds,
        "time_span_seconds": time_span_seconds,
        "started_at": timestamps[0].isoformat() if timestamps else None,
        "ended_at": timestamps[-1].isoformat() if timestamps else None,
    }


def recommend(stats: Mapping[str, Any]) -> str:
    """依樣本數與 blocked 比例給出固定規則建議。"""
    total_events = int(stats.get("total_events", 0))
    action_counts = stats.get("action_counts", {})
    blocked_count = int(action_counts.get("blocked", 0)) if isinstance(action_counts, Mapping) else 0
    if total_events < 20:
        return "數據不足，繼續觀察"
    if blocked_count / total_events > 0.10:
        return "誤報偏高，保持 observe"
    return "可考慮 DRIFT_MODE=block"


def _cli() -> int:
    parser = argparse.ArgumentParser(description="漂移事件統計與模式建議")
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT_EVENT_PATH)
    args = parser.parse_args()
    stats = analyze(args.path)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"建議：{recommend(stats)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
