"""Deterministic trend summaries over verified-apply runtime history.

The history file already records individual before/after evidence.  This module
turns a bounded tail of that JSONL into stable facts a human, the UI, or an
agent can use: repeated canary regressions, rollback outcomes, current status
streaks, and whether recent evidence is limited by missing core reloads.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_LIMIT = 20
MAX_LIMIT = 200

_MISSING = "no verified apply events recorded"


def _read_tail_lines(path: Path, *, max_bytes: int = 1024 * 1024) -> list[str]:
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - max_bytes), os.SEEK_SET)
        return fh.read().decode("utf-8", "replace").splitlines()


def read_verified_apply_events(path: str | Path, *, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """Read newest-first verified-apply events from a runtime-history JSONL tail."""
    history = Path(path).expanduser()
    limit = max(1, int(limit))
    events: list[dict[str, Any]] = []
    for line in reversed(_read_tail_lines(history)):
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if isinstance(raw, dict) and raw.get("type") == "verified-apply":
            events.append(raw)
        if len(events) >= limit:
            break
    return events


def _ids(items: list[dict[str, Any]]) -> list[str]:
    return [str(item.get("id")) for item in items if isinstance(item, dict) and item.get("id")]


def _status(event: dict[str, Any]) -> str:
    return str(event.get("status") or "unknown")


def _source(event: dict[str, Any]) -> str:
    return str(event.get("source") or "manual")


def _rollback_status(event: dict[str, Any]) -> str | None:
    rollback = event.get("auto_rollback") or {}
    if not isinstance(rollback, dict) or not rollback:
        return None
    return "restored" if rollback.get("ok") else "failed"


def compute_trends(
    events: list[dict[str, Any]],
    *,
    path: str | Path | None = None,
    requested_limit: int = DEFAULT_LIMIT,
    exists: bool = True,
    error: str | None = None,
) -> dict[str, Any]:
    """Compute stable aggregate facts over newest-first verified-apply events."""
    status_counts = Counter(_status(event) for event in events)
    source_counts = Counter(_source(event) for event in events)
    regression_ids = Counter()
    improvement_ids = Counter()
    regression_events = 0
    improvement_events = 0
    regression_total = 0
    improvement_total = 0
    changed_events = 0
    changed_total = 0
    limitation_events = 0
    rollback_attempted = 0
    rollback_restored = 0
    rollback_failed = 0

    for event in events:
        regressions = event.get("regressions")
        improvements = event.get("improvements")
        changed = event.get("changed")
        regressions = regressions if isinstance(regressions, list) else []
        improvements = improvements if isinstance(improvements, list) else []
        changed = changed if isinstance(changed, list) else []
        if regressions:
            regression_events += 1
            regression_total += len(regressions)
            regression_ids.update(_ids(regressions))
        if improvements:
            improvement_events += 1
            improvement_total += len(improvements)
            improvement_ids.update(_ids(improvements))
        if changed:
            changed_events += 1
            changed_total += len(changed)
        if event.get("limitations"):
            limitation_events += 1
        rollback = _rollback_status(event)
        if rollback:
            rollback_attempted += 1
            if rollback == "restored":
                rollback_restored += 1
            else:
                rollback_failed += 1

    latest = events[0] if events else {}
    latest_status = _status(latest) if latest else None
    streak = 0
    if latest_status:
        for event in events:
            if _status(event) != latest_status:
                break
            streak += 1

    repeated = [
        {"id": check_id, "count": count}
        for check_id, count in sorted(regression_ids.items(), key=lambda item: (-item[1], item[0]))
        if count >= 2
    ]

    alerts: list[str] = []
    if not events:
        alerts.append(_MISSING)
    else:
        if latest_status == "fail":
            alerts.append("latest verified apply ended with runtime regressions")
        if repeated:
            preview = ", ".join(f"{item['id']}×{item['count']}" for item in repeated[:3])
            alerts.append(f"repeated regression canary: {preview}")
        if rollback_failed:
            alerts.append(f"auto-rollback failed in {rollback_failed} event(s)")
        if len(events) >= 4 and status_counts.get("fail", 0) * 2 >= len(events):
            alerts.append("half or more of the analyzed verified applies regressed")
        if len(events) >= 4 and limitation_events * 2 >= len(events):
            alerts.append("half or more of the analyzed verified applies have limited evidence")
        if latest.get("limitations"):
            alerts.append("latest evidence is limited because the after sample may not exercise the new rules")

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "ai-rulec-runtime-trends",
        "path": str(path) if path is not None else None,
        "exists": bool(exists),
        "error": error,
        "window": {
            "requested": requested_limit,
            "events": len(events),
            "newest_checked_at": latest.get("checked_at") if latest else None,
            "oldest_checked_at": events[-1].get("checked_at") if events else None,
        },
        "latest": {
            "checked_at": latest.get("checked_at") if latest else None,
            "status": latest_status,
            "source": _source(latest) if latest else None,
        },
        "status_counts": dict(sorted(status_counts.items())),
        "current_streak": {"status": latest_status, "events": streak},
        "regressions": {
            "events": regression_events,
            "total": regression_total,
            "by_check": dict(sorted(regression_ids.items())),
            "repeated": repeated,
        },
        "improvements": {
            "events": improvement_events,
            "total": improvement_total,
            "by_check": dict(sorted(improvement_ids.items())),
        },
        "changed": {"events": changed_events, "total": changed_total},
        "limitations": {"events": limitation_events},
        "auto_rollback": {
            "attempted": rollback_attempted,
            "restored": rollback_restored,
            "failed": rollback_failed,
        },
        "sources": dict(sorted(source_counts.items())),
        "alerts": alerts,
    }


def load_trends(path: str | Path, *, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Load and summarize runtime history; malformed lines are ignored as data noise."""
    bounded = max(1, min(int(limit), MAX_LIMIT))
    history = Path(path).expanduser()
    if not history.is_file():
        return compute_trends([], path=history, requested_limit=bounded, exists=False)
    try:
        events = read_verified_apply_events(history, limit=bounded)
    except OSError as exc:
        return compute_trends(
            [],
            path=history,
            requested_limit=bounded,
            exists=True,
            error=f"{type(exc).__name__}: {exc}",
        )
    return compute_trends(events, path=history, requested_limit=bounded, exists=True)


def render_text(trends: dict[str, Any]) -> str:
    """Render a compact human report; machine consumers should use --json."""
    window = trends.get("window") or {}
    count = int(window.get("events") or 0)
    latest = trends.get("latest") or {}
    if trends.get("error"):
        lines = [f"runtime trends: error reading history: {trends['error']}"]
    elif not count:
        lines = ["runtime trends: no verified apply events recorded"]
    else:
        lines = [
            "runtime trends: "
            f"{count} event(s), latest {latest.get('checked_at') or 'unknown'} "
            f"status={latest.get('status') or 'unknown'}"
        ]
    status_counts = trends.get("status_counts") or {}
    if count:
        lines.append(
            "status: " + ", ".join(f"{name}={value}" for name, value in status_counts.items())
        )
        streak = trends.get("current_streak") or {}
        lines.append(f"current streak: {streak.get('status')} × {streak.get('events')}")
        regressions = trends.get("regressions") or {}
        improvements = trends.get("improvements") or {}
        changed = trends.get("changed") or {}
        rollback = trends.get("auto_rollback") or {}
        lines.append(
            "regressions: "
            f"{regressions.get('total', 0)} total across {regressions.get('events', 0)} event(s); "
            f"improvements: {improvements.get('total', 0)}; changed: {changed.get('total', 0)}"
        )
        repeated = regressions.get("repeated") or []
        if repeated:
            lines.append(
                "repeated regression canaries: "
                + ", ".join(f"{item['id']}×{item['count']}" for item in repeated)
            )
        lines.append(
            "auto-rollback: "
            f"{rollback.get('restored', 0)} restored, {rollback.get('failed', 0)} failed; "
            f"limited-evidence events: {(trends.get('limitations') or {}).get('events', 0)}"
        )
        sources = trends.get("sources") or {}
        if sources:
            lines.append("sources: " + ", ".join(f"{name}={value}" for name, value in sources.items()))
    alerts = trends.get("alerts") or []
    if alerts:
        lines.append("alerts:")
        lines.extend(f"- {item}" for item in alerts)
    return "\n".join(lines)
