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
# bounded for catalogs with a dozen aliases. Domains of one service almost
# always share a rule group — hence the same exit — so 3 well-chosen domains
# (distinct registrable apexes preferred) catch a split rule nearly as well
# as 8, while cutting the fan-out — and with it the number of blackholed
# probes that each burn a full timeout — by more than half. This is a
# deliberate semantic trade-off: at most MAX_TRACE_DOMAINS domains per
# service are ever probed.
MAX_TRACE_DOMAINS = 3
# Every endpoint this module talks to (CF trace, ipify, ip-api) answers in
# well under a second on a healthy path; a probe still hanging at 2s is a
# blackhole, and waiting longer only burns wall-clock on the same verdict.
# Callers may ask for a longer timeout, but no single fetch is allowed to
# exceed this cap — shorter caller timeouts are always honoured.
FETCH_TIMEOUT_CAP = 2.0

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
    """Return (body, error_type). Never raises: transport trouble is data.

    The effective timeout is ``min(timeout, FETCH_TIMEOUT_CAP)`` — see the
    cap's comment for why no echo-endpoint probe may wait longer.
    """
    timeout = min(timeout, FETCH_TIMEOUT_CAP)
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
    exits = probe_traces(services, proxy_url=proxy_url, timeout=timeout, workers=workers)
    report = _exit_report(services, exits, baseline, proxy_url=proxy_url, timeout=timeout)
    report["latency_ms"] = _latency(started)
    return report


def _apex(domain: str) -> str:
    """Best-effort registrable apex: the last two labels.

    ``co.uk``-style suffixes make this a heuristic rather than a correct public
    -suffix computation, but it only steers sampling diversity — a wrong guess
    costs nothing beyond probing two sibling domains.
    """
    parts = domain.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else domain


def select_trace_domains(domains: list[str], cap: int = MAX_TRACE_DOMAINS) -> list[str]:
    """Pick up to ``cap`` probe domains, preferring distinct apexes.

    Domains sharing a rule group share an exit, and domains sharing an apex
    almost always share a rule group — so covering as many different apexes
    as possible maximises the chance of catching a split rule within the cap.
    Original catalog order is preserved within each diversity tier.
    """
    picked: list[str] = []
    seen_apexes: set[str] = set()
    rest: list[str] = []
    for domain in domains:
        apex = _apex(domain)
        if apex not in seen_apexes:
            seen_apexes.add(apex)
            picked.append(domain)
        else:
            rest.append(domain)
    return (picked + rest)[:cap]


def probe_traces(
    services: dict[str, dict[str, Any]],
    *,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
) -> dict[str, dict[str, Any]]:
    """Fan out CF trace probes over catalog domains; pure network phase.

    Returns ``{service: {"ips": {domain: ip}, "skipped": [...],
    "unreachable": [...]}}`` with no pass/fail judgement attached, so the
    probing can overlap the baseline lookup in :func:`audit_consistency`.
    """
    tasks: list[tuple[str, str]] = []
    for name, cfg in services.items():
        domains = [str(d).strip(".") for d in cfg.get("known_domains", [])]
        for domain in select_trace_domains(domains):
            tasks.append((name, domain))

    def probe(task: tuple[str, str]) -> tuple[str, str, str | None, str | None]:
        name, domain = task
        body, error = _fetch(f"https://{domain}{TRACE_PATH}", proxy_url, timeout)
        return name, domain, _parse_trace(body), (None if body is not None else error)

    exits: dict[str, dict[str, Any]] = {}
    if tasks:
        # Blackholed domains each burn the full fetch cap, so the wall-clock
        # shape is rounds × timeout: with fewer workers than tasks the stragglers
        # queue behind each other and multiply the tail. The fan-out is small
        # and hard-bounded by catalog size × MAX_TRACE_DOMAINS, so the pool
        # scales to one thread per task (32 at most); `workers` still acts as
        # the ceiling for larger catalogs or a higher explicit setting.
        parallelism = min(len(tasks), max(workers, min(len(tasks), 32)))
        with ThreadPoolExecutor(max_workers=max(1, parallelism)) as pool:
            for name, domain, ip, error in pool.map(probe, tasks):
                entry = exits.setdefault(name, {"ips": {}, "skipped": [], "unreachable": []})
                if ip:
                    entry["ips"][domain] = ip
                elif error:
                    entry["unreachable"].append(domain)
                else:
                    entry["skipped"].append(domain)
    return exits


def _exit_report(
    services: dict[str, dict[str, Any]],
    exits: dict[str, dict[str, Any]],
    baseline: dict[str, Any],
    *,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Comparison phase of the exit check: pure judgement over probe data."""
    baseline_ip = baseline.get("ip")
    baseline_country = (baseline.get("geo") or {}).get("countryCode")
    geo_cache: dict[str, dict[str, Any] | None] = {}

    def geo(ip: str) -> dict[str, Any] | None:
        if ip not in geo_cache:
            geo_cache[ip] = geo_lookup(ip, proxy_url, timeout)
        return geo_cache[ip]

    # The comparison loop below is serial per service; prefetch every distinct
    # exit geo concurrently so N consistent services don't cost N serial
    # lookups (each up to the fetch cap on a bad path).
    if baseline_ip and baseline_country:
        candidates = {
            ip
            for name in services
            for ip in set(exits.get(name, {}).get("ips", {}).values())
        }
        if len(candidates) > 1:
            with ThreadPoolExecutor(max_workers=min(len(candidates), 8)) as pool:
                list(pool.map(geo, sorted(candidates)))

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
        "latency_ms": 0,  # filled in by the caller, which owns the clock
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
    probe = probe_ipv6(proxy_url=proxy_url, timeout=timeout)
    return _ipv6_evaluate(probe, baseline, started, proxy_url=proxy_url, timeout=timeout)


def probe_ipv6(
    *, proxy_url: str | None = None, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    """Network phase of the ipv6 check: the v6 exit and its geo.

    Nothing here depends on the baseline, so the audit overlaps it with the
    baseline lookup; only the comparison in :func:`_ipv6_evaluate` waits.
    Note the v6 geo lookup now happens even when no v4 baseline exists — one
    extra read-only lookup in that edge case, in exchange for parallelism in
    the common one.
    """
    body, error = _fetch(IPIFY_V6, proxy_url, timeout)
    v6 = (body or "").strip() or None
    if v6 and (":" not in v6 or len(v6) > 45):
        v6 = None
    return {
        "v6": v6,
        "error": error,
        "geo_v6": geo_lookup(v6, proxy_url, timeout) if v6 else None,
    }


def _ipv6_evaluate(
    probe: dict[str, Any],
    baseline: dict[str, Any],
    started: float,
    *,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    v4 = baseline.get("ip")
    v6 = probe["v6"]
    error = probe["error"]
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
    geo_v6 = probe["geo_v6"]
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
    probe = probe_dns(proxy_url=proxy_url, timeout=timeout)
    return _dns_evaluate(probe, baseline, started)


def probe_dns(
    *, proxy_url: str | None = None, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    """Network phase of the dns check: resolver ip and its geo.

    Baseline-independent, so the audit overlaps it with the baseline lookup;
    only the comparison in :func:`_dns_evaluate` waits for the baseline.
    """
    data, error = _fetch_json(EDNS_URL, proxy_url, timeout)
    dns = (data or {}).get("dns") or {}
    resolver_ip = dns.get("ip")
    return {
        "resolver_ip": resolver_ip,
        "resolver_geo": dns.get("geo"),
        "geo": geo_lookup(str(resolver_ip), proxy_url, timeout) if resolver_ip else None,
        "error": error,
    }


def _dns_evaluate(probe: dict[str, Any], baseline: dict[str, Any], started: float) -> dict[str, Any]:
    resolver_ip = probe["resolver_ip"]
    if not resolver_ip:
        return {
            "status": "unknown",
            "resolver_ip": None,
            "error": probe["error"] or "parse",
            "latency_ms": _latency(started),
        }
    geo = probe["geo"]
    resolver_country = (geo or {}).get("countryCode")
    exit_country = (baseline.get("geo") or {}).get("countryCode")
    if not resolver_country or not exit_country:
        return {
            "status": "unknown",
            "resolver_ip": resolver_ip,
            "resolver_geo": probe["resolver_geo"],
            "error": "geo lookup incomplete",
            "latency_ms": _latency(started),
        }
    leak = resolver_country != exit_country
    return {
        "status": "warning" if leak else "ok",
        "resolver_ip": resolver_ip,
        "resolver_country": resolver_country,
        "resolver_geo": probe["resolver_geo"],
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
    results: dict[str, Any] = {}

    def need_geo() -> bool:
        return any(c in selected for c in ("exit", "ipv6", "dns", "timezone"))

    def full_baseline() -> dict[str, Any]:
        result = baseline_exit(proxy_url, timeout)
        if need_geo() and result.get("geo") is None and result.get("ip"):
            result["geo"] = geo_lookup(str(result["ip"]), proxy_url, timeout)
        return result

    # The baseline lookup is two serial echo calls of up to the fetch cap
    # each; the trace fan-out is dozens of probes. Neither depends on the
    # other, so both start at once — only the *comparison* phases wait for
    # the baseline. Pool workers must cover every submitted task because
    # ipv6/dns park on the baseline future inside the same pool.
    task_count = 1 + sum(1 for c in ("exit", "ipv6", "dns") if c in selected)
    with ThreadPoolExecutor(max_workers=max(1, task_count)) as pool:
        baseline_future = pool.submit(full_baseline)
        probe_future = (
            pool.submit(probe_traces, services, proxy_url=proxy_url, timeout=timeout, workers=workers)
            if "exit" in selected
            else None
        )

        # The probe phases are baseline-independent and start at once in
        # their own threads; only the comparisons park on the baseline.
        def run_ipv6() -> dict[str, Any]:
            check_started = time.monotonic()
            probe = probe_ipv6(proxy_url=proxy_url, timeout=timeout)
            return _ipv6_evaluate(
                probe, baseline_future.result(), check_started, proxy_url=proxy_url, timeout=timeout
            )

        def run_dns() -> dict[str, Any]:
            check_started = time.monotonic()
            probe = probe_dns(proxy_url=proxy_url, timeout=timeout)
            return _dns_evaluate(probe, baseline_future.result(), check_started)

        futures = {}
        if "ipv6" in selected:
            futures["ipv6"] = pool.submit(run_ipv6)
        if "dns" in selected:
            futures["dns"] = pool.submit(run_dns)

        baseline = baseline_future.result()
        if probe_future is not None:
            exits = probe_future.result()
            results["exit"] = _exit_report(services, exits, baseline, proxy_url=proxy_url, timeout=timeout)
        for name, future in futures.items():
            results[name] = future.result()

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
