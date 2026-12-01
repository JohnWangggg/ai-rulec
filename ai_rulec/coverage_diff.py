"""Deterministic coverage diffs between consecutive catalog builds.

``coverage.json`` is overwritten on every build.  Without keeping a deterministic
comparison of the previous artifact, upstream rule removals disappear silently:
the new catalog is internally valid, but a service may have lost half of its
coverage.  This module compares only stable set-valued coverage fields; it does
not score quality or infer intent.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from . import platforms

SCHEMA_VERSION = 1
DIFF_FILENAME = "coverage-diff.json"

TRACKED_LISTS = ("domains", "processes", "ip_asns", "ip_cidrs", "sources")


def _string_set(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {item for item in value if isinstance(item, str)}


def load_baseline(path: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """Load the previous coverage artifact before it is overwritten."""
    if not os.path.exists(path):
        return None, "missing", None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return None, "invalid", f"{type(exc).__name__}: {exc}"
    if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
        return None, "invalid", "coverage.json does not contain a services mapping"
    if data.get("schema_version") != 1:
        return None, "invalid", "coverage.json schema_version is unsupported"
    return data, "compared", None


def _empty_totals() -> dict[str, Any]:
    totals: dict[str, Any] = {
        "services": {"added": 0, "removed": 0, "changed": 0}
    }
    for key in TRACKED_LISTS:
        totals[key] = {"added": 0, "removed": 0}
    return totals


def compare_coverage(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
    *,
    baseline_status: str | None = None,
    baseline_error: str | None = None,
) -> dict[str, Any]:
    """Compare stable service coverage sets without treating order as change."""
    if baseline_status is None:
        baseline_status = "compared" if isinstance(previous, dict) else "missing"
    previous_services = (
        previous.get("services", {}) if isinstance(previous, dict) else {}
    )
    current_services = current.get("services", {})
    if not isinstance(previous_services, dict):
        previous_services = {}
    if not isinstance(current_services, dict):
        current_services = {}
    if baseline_status != "compared" or not isinstance(previous, dict):
        previous_services = dict(current_services)

    previous_names = set(previous_services)
    current_names = set(current_services)
    services_added = sorted(current_names - previous_names)
    services_removed = sorted(previous_names - current_names)

    changed: dict[str, Any] = {}
    totals = _empty_totals()
    totals["services"]["added"] = len(services_added)
    totals["services"]["removed"] = len(services_removed)

    alerts: list[dict[str, Any]] = []
    for service in services_removed:
        alerts.append({"type": "service_removed", "service": service})

    intersection_changes = 0
    for service in sorted(previous_names | current_names):
        before_entry = previous_services.get(service)
        after_entry = current_services.get(service)
        before_entry = before_entry if isinstance(before_entry, dict) else {}
        after_entry = after_entry if isinstance(after_entry, dict) else {}
        entry: dict[str, Any] = {}
        changed_service = False
        for key in TRACKED_LISTS:
            before = _string_set(before_entry.get(key))
            after = _string_set(after_entry.get(key))
            added = sorted(after - before)
            removed = sorted(before - after)
            entry[f"{key}_added"] = added
            entry[f"{key}_removed"] = removed
            totals[key]["added"] += len(added)
            totals[key]["removed"] += len(removed)
            if added or removed:
                changed_service = True
            if key == "domains":
                entry["domain_count"] = {"before": len(before), "after": len(after)}
                if service in previous_names and service in current_names and before and not after:
                    alerts.append(
                        {
                            "type": "service_lost_all_domains",
                            "service": service,
                            "before": len(before),
                        }
                    )
        if service not in previous_names or service not in current_names:
            changed[service] = entry
        elif changed_service:
            intersection_changes += 1
            changed[service] = entry

    totals["services"]["changed"] = intersection_changes
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "ai-rulec-coverage-diff",
        "generated_at": current.get("generated_at"),
        "baseline": {
            "status": baseline_status,
            "generated_at": previous.get("generated_at") if isinstance(previous, dict) else None,
            "error": baseline_error,
        },
        "totals": totals,
        "services_added": services_added,
        "services_removed": services_removed,
        "services": dict(sorted(changed.items())),
        "alerts": alerts,
    }


def diff_path_for_out(outdir: str) -> str:
    return os.path.join(outdir, DIFF_FILENAME)


def write_diff(path: str | Path, data: dict[str, Any]) -> None:
    """Persist the diff atomically with user-only permissions.

    Removed entries can include hosts originally learned from local traffic and
    later adopted.  They are useful for audit, but they are not public catalog
    data and therefore get the same permission boundary as adoption state.
    """
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        try:
            os.chmod(temp_path, 0o600)
        except OSError:
            pass
        platforms.atomic_replace(temp_path, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)


def compact_summary(diff: dict[str, Any]) -> dict[str, Any]:
    """Small build-report/agent-safe summary; no domain or process values."""
    totals = diff.get("totals") if isinstance(diff.get("totals"), dict) else {}
    services = totals.get("services") if isinstance(totals.get("services"), dict) else {}
    domains = totals.get("domains") if isinstance(totals.get("domains"), dict) else {}
    raw_services = diff.get("services") if isinstance(diff.get("services"), dict) else {}
    service_details: dict[str, Any] = {}
    for service, entry in sorted(raw_services.items()):
        if not isinstance(entry, dict):
            continue
        detail: dict[str, Any] = {}
        for key in TRACKED_LISTS:
            added = entry.get(f"{key}_added")
            removed = entry.get(f"{key}_removed")
            detail[f"{key}_added"] = len(added) if isinstance(added, list) else 0
            detail[f"{key}_removed"] = len(removed) if isinstance(removed, list) else 0
        domain_count = entry.get("domain_count")
        if isinstance(domain_count, dict):
            detail["domain_count"] = {
                "before": domain_count.get("before"),
                "after": domain_count.get("after"),
            }
        service_details[str(service)] = detail
    raw_alerts = diff.get("alerts") if isinstance(diff.get("alerts"), list) else []
    alerts = []
    for alert in raw_alerts:
        if not isinstance(alert, dict):
            continue
        item = {
            "type": alert.get("type"),
            "service": alert.get("service"),
        }
        if alert.get("before") is not None:
            item["before"] = alert.get("before")
        alerts.append(item)
    return {
        "baseline": (diff.get("baseline") or {}).get("status")
        if isinstance(diff.get("baseline"), dict)
        else None,
        "services_added": int(services.get("added") or 0),
        "services_removed": int(services.get("removed") or 0),
        "services_changed": int(services.get("changed") or 0),
        "domains_added": int(domains.get("added") or 0),
        "domains_removed": int(domains.get("removed") or 0),
        "services": service_details,
        "alert_count": len(alerts),
        "alerts": alerts,
    }
