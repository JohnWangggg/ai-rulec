"""Runtime smoke checks around an apply.

The point is not to prove that the Internet is healthy.  It is to compare the
same small set of surfaces immediately before and after a mutation, so a rule
change that breaks ordinary browsing becomes evidence instead of a surprise.
"""
from __future__ import annotations

import json
import os
import shlex
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from .health import check_http, port_open

HISTORY_FILE = "runtime-history.jsonl"
DEFAULT_TIMEOUT = 2.0

# Keep this list small: every probe is an external round trip.  These are
# comparative canaries, not a promise that a service or account is "safe".
DEFAULT_CHECKS: list[dict[str, Any]] = [
    {
        "id": "generate204",
        "url": "https://www.gstatic.com/generate_204",
        "expect": [204],
    },
    {
        "id": "overseas-web",
        "url": "https://www.cloudflare.com/",
        "expect": [200, 301, 302],
    },
    {
        "id": "ai-trace",
        "url": "https://claude.ai/cdn-cgi/trace",
        "expect": [200],
    },
    {
        "id": "domestic-web",
        "url": "https://www.baidu.com/",
        "expect": [200, 301, 302],
    },
]
CUSTOM_EXPECT = [200, 201, 202, 203, 204, 301, 302, 307, 308, 401, 403, 404]


def redact_url(url: object) -> object:
    """Remove credentials/query/fragment before a probe URL can be persisted."""
    if not isinstance(url, str):
        return url
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "<invalid-url>"
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is not None:
        host = f"{host}:{port}"
    query = "redacted=1" if parts.query else ""
    return urlunsplit((parts.scheme, host, parts.path or "/", query, ""))


def parse_check_specs(items: list[str] | None) -> list[dict[str, Any]]:
    """Parse repeated ``name=url`` custom smoke checks."""
    checks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in items or []:
        for entry in raw.split(","):
            entry = entry.strip()
            if not entry:
                continue
            separator = entry.find("=")
            scheme_separator = entry.find("://")
            if separator != -1 and (scheme_separator == -1 or separator < scheme_separator):
                name, url = (part.strip() for part in entry.split("=", 1))
            else:
                url = entry
                name = ""
            try:
                parsed = urlsplit(url)
                port = parsed.port
                valid = (
                    parsed.scheme in {"http", "https"}
                    and bool(parsed.hostname)
                    and (port is None or 0 < port < 65536)
                )
            except ValueError:
                valid = False
            if not valid:
                raise ValueError(
                    f"runtime check expects name=url with valid http(s) URL, got {entry!r}"
                )
            if not name:
                name = str(parsed.hostname)
                if port is not None:
                    name = f"{name}:{port}"
            if name in seen:
                raise ValueError(f"duplicate runtime check name: {name}")
            seen.add(name)
            checks.append({"id": name, "url": url, "expect": list(CUSTOM_EXPECT)})
    return checks


def resolve_checks(items: list[str] | None) -> list[dict[str, Any]]:
    custom = parse_check_specs(items)
    return [dict(item) for item in DEFAULT_CHECKS] + custom


def _summarize(checks: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "total": len(checks),
        "ok": sum(1 for item in checks if item.get("ok")),
        "failed": sum(1 for item in checks if not item.get("ok") and not item.get("skipped")),
        "skipped": sum(1 for item in checks if item.get("skipped")),
    }


def capture_sample(
    *,
    proxy_url: str | None,
    checks: list[dict[str, Any]] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    fetcher: Callable[..., dict[str, Any]] | None = None,
    port_checker: Callable[[str | None], bool | None] | None = None,
) -> dict[str, Any]:
    """Capture one bounded smoke sample; network failures are data, not raises."""
    started = time.monotonic()
    checks = checks or resolve_checks(None)
    fetch = fetcher or check_http
    port_ok = (port_checker or port_open)(proxy_url) if proxy_url else None
    results: list[dict[str, Any]] = []
    unavailable = proxy_url is not None and port_ok is False
    display_proxy = redact_url(proxy_url) if proxy_url else "direct"

    def probe_one(check: dict[str, Any]) -> dict[str, Any]:
        if unavailable:
            return {
                "id": check.get("id"),
                "url": redact_url(check.get("url")),
                "ok": False,
                "skipped": True,
                "status": None,
                "error": f"{display_proxy} is not listening",
                "error_type": "proxy_down",
                "latency_ms": 0,
            }
        probe = dict(check)
        # Canaries are comparative; one retry smooths a dropped packet without
        # turning apply into a multi-minute network audit.
        probe["retries"] = min(int(probe.get("retries", 1)), 1)
        raw = fetch(probe, proxy_url=proxy_url, default_timeout=timeout)
        return {
            "id": raw.get("id") or check.get("id"),
            "url": redact_url(raw.get("url") or check.get("url")),
            "ok": bool(raw.get("ok")),
            "skipped": False,
            "status": raw.get("status"),
            "error": raw.get("error"),
            "error_type": raw.get("error_type"),
            "latency_ms": raw.get("latency_ms"),
        }

    if unavailable or len(checks) <= 1:
        results = [probe_one(check) for check in checks]
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(checks))) as pool:
            results = list(pool.map(probe_one, checks))
    return {
        "proxy": display_proxy,
        "proxy_listening": port_ok,
        "proxy_unavailable": unavailable,
        "checks": results,
        "summary": _summarize(results),
        "latency_ms": int((time.monotonic() - started) * 1000),
    }


def compare_samples(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    before_by_id = {str(item.get("id")): item for item in before.get("checks") or []}
    after_by_id = {str(item.get("id")): item for item in after.get("checks") or []}
    for check_id in sorted(set(before_by_id) & set(after_by_id)):
        old = before_by_id[check_id]
        new = after_by_id[check_id]
        transition = {
            "id": check_id,
            "before_ok": bool(old.get("ok")),
            "after_ok": bool(new.get("ok")),
            "before_status": old.get("status"),
            "after_status": new.get("status"),
            "before_error": old.get("error_type") or old.get("error"),
            "after_error": new.get("error_type") or new.get("error"),
        }
        if old.get("ok") and not new.get("ok"):
            regressions.append(transition)
        elif not old.get("ok") and new.get("ok"):
            improvements.append(transition)
        elif old.get("ok") and new.get("ok") and old.get("status") != new.get("status"):
            changed.append(transition)

    if before.get("proxy_listening") is True and after.get("proxy_listening") is False:
        regressions.append({"id": "proxy-port", "before_ok": True, "after_ok": False})
    elif before.get("proxy_listening") is False and after.get("proxy_listening") is True:
        improvements.append({"id": "proxy-port", "before_ok": False, "after_ok": True})

    if regressions:
        status = "fail"
    elif after.get("proxy_unavailable") or not (after.get("summary") or {}).get("ok"):
        status = "warning"
    else:
        status = "ok"
    return {
        "status": status,
        "ok": status != "fail",
        "regressions": regressions,
        "improvements": improvements,
        "changed": changed,
    }


def history_path_for_meta(meta_path: str | Path) -> Path:
    return Path(meta_path).expanduser().resolve().parent / HISTORY_FILE


def runtime_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def append_history(path: str | Path, record: dict[str, Any]) -> None:
    """Append one JSONL event, keeping potentially private URLs user-only."""
    history = Path(path).expanduser().resolve()
    history.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(history, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    finally:
        try:
            os.chmod(history, 0o600)
        except OSError:
            pass


def rollback_command(report: dict[str, Any]) -> str | None:
    backup = report.get("backup") or {}
    profile_backup = backup.get("profile")
    if not profile_backup:
        return None
    parts = [
        "ai-rulec",
        "rollback",
        shlex.quote(str(report.get("profile") or "")),
        "--backup",
        shlex.quote(str(profile_backup)),
    ]
    rules_backup = backup.get("rules")
    if rules_backup:
        parts.extend(["--rules-backup", shlex.quote(str(rules_backup))])
    return " ".join(parts)
