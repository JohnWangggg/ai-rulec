"""Consistency audit: do all exits agree with each other?

Account bans in the 2026 wave correlate with self-contradicting signals: one
session appearing to come from several places at once. The agent health sweep
answers "is the endpoint reachable"; this module answers "does every domain of
the same service see the same exit IP, and do IPv6/DNS/timezone tell the same
story". All probes are read-only public echo endpoints; every failure degrades
to ``unknown`` rather than erroring the run.
"""
from __future__ import annotations

import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import yaml

from .health import _error_type, _latency, _now, _opener

USER_AGENT = "ai-rulec-consistency/0.1"
DEFAULT_TIMEOUT = 4.0
DEFAULT_WORKERS = 10
# Trace probing fans out per domain; capping per service keeps the audit
# bounded for catalogs with a dozen aliases while still catching a split rule
# (in practice the hot domains are listed first).
MAX_TRACE_DOMAINS = 8

TRACE_PATH = "/cdn-cgi/trace"
IPIFY_V4 = "https://api.ipify.org"
IPIFY_V6 = "https://api6.ipify.org"
EDNS_URL = "https://edns.ip-api.com/json"
GEO_URL = "http://ip-api.com/json/{ip}?fields=status,country,countryCode,timezone,offset,query"

ALL_CHECKS = ("exit", "ipv6", "dns", "timezone")


def load_services(path: str) -> dict[str, dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
        raise ValueError(f"{path}: expected a services mapping")
    return data["services"]


def _fetch(url: str, proxy_url: str | None, timeout: float) -> tuple[str | None, str | None]:
    """Return (body, error_type). Never raises: transport trouble is data."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with _opener(proxy_url).open(request, timeout=timeout) as response:
            return response.read(8192).decode("utf-8", "replace"), None
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(8192).decode("utf-8", "replace")
        except OSError:
            body = ""
        return body, "http"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, _error_type(exc)


def _fetch_json(url: str, proxy_url: str | None, timeout: float) -> tuple[dict[str, Any] | None, str | None]:
    import json

    body, error = _fetch(url, proxy_url, timeout)
    if body is None:
        return None, error or "network"
    try:
        parsed = json.loads(body)
    except ValueError:
        return None, "parse"
    return parsed if isinstance(parsed, dict) else None, None if isinstance(parsed, dict) else "parse"


def geo_lookup(ip: str, proxy_url: str | None, timeout: float) -> dict[str, Any] | None:
    data, error = _fetch_json(GEO_URL.format(ip=ip), proxy_url, timeout)
    if not data or data.get("status") != "success":
        return None
    return data


def _parse_trace(body: str | None) -> str | None:
    """Exit IP a Cloudflare edge reports, or None for non-CF/no answer."""
    if not body or "fl=" not in body:
        return None
    for line in body.splitlines():
        if line.startswith("ip="):
            return line[3:].strip() or None
    return None


def baseline_exit(proxy_url: str | None, timeout: float) -> dict[str, Any]:
    """The neutral reference exit: what an echo service sees, plus its geo."""
    started = time.monotonic()
    body, error = _fetch(IPIFY_V4, proxy_url, timeout)
    ip = (body or "").strip()
    if error or not ip or " " in ip or len(ip) > 45:
        return {
            "status": "unknown",
            "ip": None,
            "geo": None,
            "error": error or "parse",
            "latency_ms": _latency(started),
        }
    result: dict[str, Any] = {
        "status": "ok",
        "ip": ip,
        "geo": geo_lookup(ip, proxy_url, timeout),
        "error": None,
        "latency_ms": _latency(started),
    }
    if result["geo"] is None:
        result["status"] = "degraded"
        result["error"] = "geo lookup failed"
    return result


def check_exit_consistency(
    services: dict[str, dict[str, Any]],
    baseline: dict[str, Any],
    *,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
) -> dict[str, Any]:
    """Compare the exit IP each domain of a service reports via CF trace.

    ``/cdn-cgi/trace`` is answered by the Cloudflare edge in front of a domain,
    so the ``ip=`` field is the exit *that service* sees — exactly the signal a
    ban wave keys on. Domains not behind Cloudflare answer HTML or nothing and
    are skipped, which is reported rather than hidden.
    """
    started = time.monotonic()
    tasks: list[tuple[str, str]] = []
    for name, cfg in services.items():
        domains = [str(d).strip(".") for d in cfg.get("known_domains", [])]
        for domain in domains[:MAX_TRACE_DOMAINS]:
            tasks.append((name, domain))

    def probe(task: tuple[str, str]) -> tuple[str, str, str | None, str | None]:
        name, domain = task
        body, error = _fetch(f"https://{domain}{TRACE_PATH}", proxy_url, timeout)
        return name, domain, _parse_trace(body), (None if body is not None else error)

    exits: dict[str, dict[str, Any]] = {}
    if tasks:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(tasks)))) as pool:
            for name, domain, ip, error in pool.map(probe, tasks):
                entry = exits.setdefault(name, {"ips": {}, "skipped": [], "unreachable": []})
                if ip:
                    entry["ips"][domain] = ip
                elif error:
                    entry["unreachable"].append(domain)
                else:
                    entry["skipped"].append(domain)

    baseline_ip = baseline.get("ip")
    baseline_country = (baseline.get("geo") or {}).get("countryCode")
    geo_cache: dict[str, dict[str, Any] | None] = {}

    def geo(ip: str) -> dict[str, Any] | None:
        if ip not in geo_cache:
            geo_cache[ip] = geo_lookup(ip, proxy_url, timeout)
        return geo_cache[ip]

    worst = "unknown"
    service_reports: list[dict[str, Any]] = []
    any_answer = False
    for name in services:
        entry = exits.get(name, {"ips": {}, "skipped": [], "unreachable": []})
        distinct = sorted(set(entry["ips"].values()))
        report: dict[str, Any] = {
            "service": name,
            "exits": entry["ips"],
            "skipped": entry["skipped"],
            "unreachable": entry["unreachable"],
            "distinct_exits": distinct,
        }
        if not distinct:
            report["status"] = "unknown"
            report["reason"] = "no cloudflare trace answer"
        elif len(distinct) > 1:
            report["status"] = "fail"
            offenders = sorted(d for d, ip in entry["ips"].items() if ip != max(distinct, key=list(entry["ips"].values()).count))
            report["reason"] = "divergent exit(s): " + ", ".join(offenders)
            any_answer = True
        else:
            any_answer = True
            only = distinct[0]
            if baseline_ip and only != baseline_ip:
                report["status"] = "fail"
                report["reason"] = f"exit {only} differs from baseline {baseline_ip}"
            elif baseline_ip and baseline_country and (exit_geo := geo(only)):
                report["geo"] = exit_geo
                if exit_geo.get("countryCode") != baseline_country:
                    report["status"] = "fail"
                    report["reason"] = f"exit country {exit_geo.get('countryCode')} != baseline {baseline_country}"
                else:
                    report["status"] = "ok"
                    report["reason"] = None
            else:
                report["status"] = "ok"
                report["reason"] = None
        service_reports.append(report)

    statuses = [item["status"] for item in service_reports]
    if "fail" in statuses:
        worst = "fail"
    elif any_answer:
        worst = "ok"
    return {
        "status": worst,
        "services": service_reports,
        "baseline_ip": baseline_ip,
        "note": "non-cloudflare domains cannot report an exit and are skipped",
        "latency_ms": _latency(started),
    }


def check_ipv6(
    baseline: dict[str, Any],
    *,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """IPv4 exit vs IPv6 exit: a v6 answer from another country is a leak.

    Proxies typically only carry IPv4, so any native IPv6 route bypasses the
    tunnel. No v6 answer at all means there is nothing to leak — that is a
    pass with an explicit note, not an error.
    """
    started = time.monotonic()
    v4 = baseline.get("ip")
    body, error = _fetch(IPIFY_V6, proxy_url, timeout)
    v6 = (body or "").strip() or None
    if v6 and (":" not in v6 or len(v6) > 45):
        v6 = None
    if v6 is None:
        return {
            "status": "ok",
            "ipv4": v4,
            "ipv6": None,
            "leak": False,
            "note": f"ipv6 unreachable ({error or 'no answer'}); no leak possible",
            "latency_ms": _latency(started),
        }
    if v4 is None:
        return {
            "status": "unknown",
            "ipv4": None,
            "ipv6": v6,
            "leak": None,
            "note": "no ipv4 baseline to compare against",
            "latency_ms": _latency(started),
        }
    geo_v4 = baseline.get("geo") or geo_lookup(v4, proxy_url, timeout)
    geo_v6 = geo_lookup(v6, proxy_url, timeout)
    cc_v4 = (geo_v4 or {}).get("countryCode")
    cc_v6 = (geo_v6 or {}).get("countryCode")
    if not cc_v4 or not cc_v6:
        return {
            "status": "warning",
            "ipv4": v4,
            "ipv6": v6,
            "leak": None,
            "note": "ipv6 present but geo lookup incomplete",
            "latency_ms": _latency(started),
        }
    leak = cc_v4 != cc_v6
    return {
        "status": "fail" if leak else "ok",
        "ipv4": v4,
        "ipv6": v6,
        "leak": leak,
        "ipv4_country": cc_v4,
        "ipv6_country": cc_v6,
        "note": "ipv6 exits in a different country" if leak else "ipv6 geo matches ipv4",
        "latency_ms": _latency(started),
    }


def check_dns(
    baseline: dict[str, Any],
    *,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Resolver location vs exit location.

    edns.ip-api.com redirects to a per-client subdomain whose answer names the
    resolver that actually asked — the resolver's country disagreeing with the
    exit country is the classic DNS leak shape.
    """
    started = time.monotonic()
    data, error = _fetch_json(EDNS_URL, proxy_url, timeout)
    dns = (data or {}).get("dns") or {}
    resolver_ip = dns.get("ip")
    if not resolver_ip:
        return {
            "status": "unknown",
            "resolver_ip": None,
            "error": error or "parse",
            "latency_ms": _latency(started),
        }
    geo = geo_lookup(str(resolver_ip), proxy_url, timeout)
    resolver_country = (geo or {}).get("countryCode")
    exit_country = (baseline.get("geo") or {}).get("countryCode")
    if not resolver_country or not exit_country:
        return {
            "status": "unknown",
            "resolver_ip": resolver_ip,
            "resolver_geo": dns.get("geo"),
            "error": "geo lookup incomplete",
            "latency_ms": _latency(started),
        }
    leak = resolver_country != exit_country
    return {
        "status": "warning" if leak else "ok",
        "resolver_ip": resolver_ip,
        "resolver_country": resolver_country,
        "resolver_geo": dns.get("geo"),
        "exit_country": exit_country,
        "leak": leak,
        "error": None,
        "latency_ms": _latency(started),
    }


def check_timezone(baseline: dict[str, Any]) -> dict[str, Any]:
    """Local clock offset vs the exit IP's timezone offset.

    A proxy cannot fix this one — the system clock follows the machine — so a
    mismatch is a hint to the user, never a failure.
    """
    geo = baseline.get("geo") or {}
    exit_offset = geo.get("offset")
    if exit_offset is None:
        return {"status": "unknown", "error": "no exit timezone data"}
    local = datetime.now().astimezone().utcoffset()
    local_offset = int(local.total_seconds()) if local else 0
    match = int(exit_offset) == local_offset
    return {
        "status": "ok" if match else "warning",
        "local_offset": local_offset,
        "exit_offset": int(exit_offset),
        "exit_timezone": geo.get("timezone"),
        "match": match,
        "error": None,
    }


def audit_consistency(
    services: dict[str, dict[str, Any]],
    *,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
    checks: list[str] | None = None,
) -> dict[str, Any]:
    selected = [c for c in (checks or ALL_CHECKS) if c in ALL_CHECKS]
    unknown = [c for c in (checks or []) if c not in ALL_CHECKS]
    if unknown:
        raise ValueError(f"unknown consistency check(s): {', '.join(unknown)}")

    started = time.monotonic()
    baseline = baseline_exit(proxy_url, timeout)
    results: dict[str, Any] = {}

    def need_geo() -> bool:
        return any(c in selected for c in ("exit", "ipv6", "dns", "timezone"))

    if need_geo() and baseline.get("geo") is None and baseline.get("ip"):
        baseline["geo"] = geo_lookup(str(baseline["ip"]), proxy_url, timeout)

    # Independent network checks run concurrently; the trace fan-out already
    # parallelises internally so it runs in the same pool batch.
    def run_exit() -> dict[str, Any]:
        return check_exit_consistency(
            services, baseline, proxy_url=proxy_url, timeout=timeout, workers=workers
        )

    def run_ipv6() -> dict[str, Any]:
        return check_ipv6(baseline, proxy_url=proxy_url, timeout=timeout)

    def run_dns() -> dict[str, Any]:
        return check_dns(baseline, proxy_url=proxy_url, timeout=timeout)

    runners = {"exit": run_exit, "ipv6": run_ipv6, "dns": run_dns}
    active = {name: fn for name, fn in runners.items() if name in selected}
    with ThreadPoolExecutor(max_workers=max(1, len(active) or 1)) as pool:
        for name, result in zip(active, pool.map(lambda fn: fn(), active.values())):
            results[name] = result
    if "timezone" in selected:
        results["timezone"] = check_timezone(baseline)

    statuses = [item.get("status") for item in results.values()]
    ok = "fail" not in statuses
    return {
        "ok": ok,
        "proxy": proxy_url or "direct",
        "checks_requested": selected,
        "baseline": baseline,
        "checks": results,
        "summary": {
            "total": len(results),
            "ok": sum(1 for s in statuses if s == "ok"),
            "warning": sum(1 for s in statuses if s == "warning"),
            "fail": sum(1 for s in statuses if s == "fail"),
            "unknown": sum(1 for s in statuses if s == "unknown"),
        },
        "checked_at": _now(),
        "latency_ms": _latency(started),
    }
