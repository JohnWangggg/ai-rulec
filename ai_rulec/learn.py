"""Learn AI-service domain candidates from mihomo's runtime connections.

The learner is intentionally advisory.  It samples ``GET /connections`` from the
external controller configured in the client's runtime ``config.yaml``, keeps a
small aggregate in the watch state file, and writes ``learned-domains.json`` for
human review.  It never edits rule providers or profiles.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import yaml

from . import defaults, platforms
from .packs import PackError, load_packs

LEARNED_FILE = "learned-domains.json"
DISMISSED_FILE = "learned-dismissed.json"
MAX_SAMPLES = 5


def load_dismissed(path: str | Path) -> dict[str, str]:
    """Read the dismissed-domain map (domain -> ISO timestamp).

    The file is operator-managed review state, not a cache: a missing or
    malformed file simply means nothing has been dismissed yet.
    """
    data = _load_json(Path(path).expanduser())
    dismissed = data.get("dismissed")
    if not isinstance(dismissed, dict):
        return {}
    return {str(key): str(value) for key, value in dismissed.items()}


def write_dismissed(path: str | Path, dismissed: dict[str, str]) -> None:
    """Persist the dismissed-domain map atomically, next to the learned file."""
    payload = {"version": 1, "dismissed": dict(sorted(dismissed.items()))}
    _write_json(Path(path).expanduser(), payload)


def dismiss_domain(path: str | Path, domain: str, *, now: str | None = None) -> dict[str, str]:
    """Record one dismissed domain; returns the updated map."""
    normalized = normalize_host(domain)
    if not normalized:
        raise ValueError(f"not a valid domain: {domain!r}")
    target = Path(path).expanduser()
    dismissed = load_dismissed(target)
    dismissed.setdefault(normalized, now or _now())
    write_dismissed(target, dismissed)
    return dismissed

# A tiny public-suffix heuristic.  This is not a replacement for the PSL; it only
# keeps common second-level suffixes from producing useless one-label "apexes".
_COMMON_SECOND_LEVEL = {
    "ac.uk",
    "co.jp",
    "co.kr",
    "co.nz",
    "co.uk",
    "com.au",
    "com.br",
    "com.cn",
    "com.hk",
    "com.mx",
    "com.sg",
    "com.tw",
    "gov.uk",
    "net.au",
    "net.cn",
    "org.au",
    "org.cn",
    "org.uk",
    "or.jp",
}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        platforms.atomic_replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)


def load_service_catalog(
    services_path: str | None = None,
    *,
    packs_path: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Load AI + dev service metadata for brand keywords and known suffixes."""
    if services_path:
        path = Path(services_path).expanduser()
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        services = data.get("services")
        return services if isinstance(services, dict) else {}

    registry = packs_path or defaults.resolve("packs")
    try:
        services, _packs = load_packs(None, registry_path=registry)
        return services
    except (PackError, OSError, yaml.YAMLError):
        # A partially installed older version may lack the dev pack registry.  The
        # AI catalog alone is still useful, and learning must never stop watch.
        try:
            path = Path(defaults.resolve("services"))
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            services = data.get("services")
            return services if isinstance(services, dict) else {}
        except (OSError, yaml.YAMLError):
            return {}


def normalize_host(value: Any) -> str:
    """Normalize a mihomo metadata host; return ``""`` when it is not a DNS name."""
    if not isinstance(value, str):
        return ""
    host = value.strip().lower().rstrip(".")
    if not host:
        return ""
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    elif host.count(":") == 1:
        # Some clients include a port in host-like metadata; mihomo normally does
        # not, but accepting it costs nothing and avoids bogus one-shot labels.
        name, port = host.rsplit(":", 1)
        if port.isdigit():
            host = name
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        pass
    else:
        return ""
    if not re.fullmatch(r"[a-z0-9_.-]+", host):
        return ""
    return host.strip(".")


def apex_domain(host: str) -> str:
    """Best-effort registrable apex for display/review (not a full PSL)."""
    labels = [label for label in host.split(".") if label]
    if len(labels) <= 2:
        return host
    last_two = ".".join(labels[-2:])
    if last_two in _COMMON_SECOND_LEVEL and len(labels) >= 3:
        return ".".join(labels[-3:])
    return last_two


def _known_pairs(services: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for service, cfg in services.items():
        for domain in cfg.get("known_domains") or []:
            normalized = normalize_host(domain)
            if normalized:
                pairs.append((normalized, str(service)))
    return sorted(pairs, key=lambda item: len(item[0]), reverse=True)


def covered_by_known_domain(host: str, services: dict[str, dict[str, Any]]) -> str | None:
    """Service key when *host* is already inside a curated DOMAIN-SUFFIX entry."""
    for domain, service in _known_pairs(services):
        if host == domain or host.endswith("." + domain):
            return service
    return None


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def annotate_candidates(
    candidates: list[dict[str, Any]],
    services: dict[str, dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Annotate public candidate dicts in place with read-time derived facts.

    Coverage is deliberately computed at read time rather than stored in the
    report: the catalog changes independently of sampling (adoption, manual
    edits, rebuilds), so a stored flag would go stale between samples.  A
    covered host no longer falls back to the unmanaged path -- it leaves the
    review queue because there is nothing left to review, whatever service
    covers it.  ``days_since_last_seen`` is plain arithmetic on observed
    timestamps, not a decay judgement: whether an old candidate still matters
    is a human decision.  Brand-only candidates whose evidence no longer
    reproduces under the current matching rules are marked ``stale_evidence``
    and leave the active queue as well.  Returns ``{"active": n, "covered": n,
    "stale": n}`` counts.

    *services* must be the effective catalog (curated plus any adoption
    overlay); callers compose that merge, keeping this function pure.
    """
    reference = now or datetime.now(timezone.utc)
    counts = {"active": 0, "covered": 0, "stale": 0}
    for item in candidates:
        if not isinstance(item, dict):
            continue
        host = normalize_host(item.get("domain"))
        covered = bool(host) and covered_by_known_domain(host, services) is not None
        item["covered"] = covered
        # Stale-evidence reconciliation, computed at read time for the same
        # reason as coverage: matching rules evolve (cf. the compound-brand
        # and protocol-token fixes), and a candidate recorded under older
        # rules should not squat in the queue forever.  Only brand-only
        # candidates are re-evaluated -- brand evidence re-matches
        # deterministically, while process evidence is tied to what was
        # observed at sample time and cannot be honestly re-derived.
        evidence = item.get("evidence")
        brand_only = (
            isinstance(evidence, list)
            and "brand" in evidence
            and "process" not in evidence
        )
        stale = bool(host) and brand_only and not brand_matches(host, services)
        item["stale_evidence"] = stale
        seen = _parse_timestamp(item.get("last_seen"))
        if seen is None:
            item["days_since_last_seen"] = None
        else:
            item["days_since_last_seen"] = max(0, (reference - seen).days)
        if covered:
            counts["covered"] += 1
        elif stale:
            counts["stale"] += 1
        else:
            counts["active"] += 1
    return counts


# Tokens that are generic by construction and therefore never count as brand
# evidence, even when a service lists them as an alias.  ``mcp`` is the
# ecosystem-wide subdomain convention for MCP servers of every vendor
# (``mcp.exa.ai``, ``mcp.context7.com``, ...), so a bare ``mcp`` label says
# nothing about which service the host belongs to.  Process evidence is
# unaffected: it can still attribute such a host on its own.
_BRAND_EVIDENCE_BLOCKLIST = {"mcp"}


def brand_matches(
    host: str, services: dict[str, dict[str, Any]]
) -> dict[str, list[str]]:
    """Return service -> matched aliases for brand-looking unknown hosts.

    Long aliases (five chars or more after removing punctuation) may match as a
    substring, which catches names such as ``cdn-claude-x.example``.  Short aliases
    are much too ambiguous for substring matching (``go``, ``gem``, ``meta``), so
    they only match a complete dot-delimited label.  Hyphens do not count as
    boundaries for them: ``cdn-go.cn`` is one compound brand, not a container of
    the word ``go``.  Aliases in ``_BRAND_EVIDENCE_BLOCKLIST`` never match.
    """
    compact_host = re.sub(r"[^a-z0-9]+", "", host)
    host_labels = {label for label in host.lower().split(".") if label}
    matches: dict[str, set[str]] = {}
    for service, cfg in services.items():
        aliases = {str(service), *(str(item) for item in cfg.get("aliases") or [])}
        for alias in aliases:
            alias = alias.strip().lower()
            if not alias:
                continue
            hit = False
            if "." in alias:
                normalized = normalize_host(alias)
                hit = bool(
                    normalized
                    and (host == normalized or host.endswith("." + normalized))
                )
            else:
                compact = re.sub(r"[^a-z0-9]+", "", alias)
                if compact in _BRAND_EVIDENCE_BLOCKLIST:
                    continue
                if len(compact) >= 5:
                    hit = compact in compact_host
                elif compact:
                    hit = compact in host_labels
            if hit:
                matches.setdefault(str(service), set()).add(alias)
    return {service: sorted(values) for service, values in matches.items()}


# Process names that are general-purpose runtimes or transports.  They are
# useful context, but must not by themselves turn every unrelated host they
# contact into a service-domain candidate.
_PROCESS_ONLY_BLOCKLIST = {
    "bash",
    "bun",
    "deno",
    "dotnet",
    "fish",
    "git",
    "java",
    "node",
    "nodejs",
    "perl",
    "php",
    "python",
    "python3",
    "ruby",
    "sh",
    "zsh",
}


def process_basename(value: Any) -> str:
    """Return the executable basename from mihomo's process or processPath."""
    if not isinstance(value, str):
        return ""
    text = value.strip().strip('"')
    if not text:
        return ""
    text = text.replace("\\", "/").rstrip("/")
    if not text:
        return ""
    return text.rsplit("/", 1)[-1].strip()


def observed_processes(metadata: dict[str, Any]) -> list[str]:
    """Ordered unique executable basenames observed on one connection.

    ``processPath`` is used only to recover the executable basename; the full
    path is deliberately never retained because it commonly contains a user
    home directory or other local layout details.
    """
    if not isinstance(metadata, dict):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for key in ("process", "processPath"):
        base = process_basename(metadata.get(key))
        folded = base.lower()
        if base and folded not in seen:
            seen.add(folded)
            result.append(base)
    return result


def _process_key(value: Any) -> str:
    """Canonical process key: case-insensitive, with Windows .exe noise removed."""
    base = process_basename(value).lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base


def process_matches(
    metadata: dict[str, Any], services: dict[str, dict[str, Any]]
) -> dict[str, list[str]]:
    """Return service -> curated process names matching this connection.

    Matching is exact on the executable basename, case-insensitively, with a
    Windows ``.exe`` suffix treated as platform noise.  When a catalog lists
    both ``codex`` and ``codex.exe``, the exact observed spelling wins so the
    evidence does not claim that two variants were seen at once.
    """
    observed = observed_processes(metadata)
    if not observed:
        return {}
    exact_keys = {item.lower() for item in observed}
    canonical_keys = {_process_key(item) for item in observed}
    matches: dict[str, list[str]] = {}
    for service, cfg in services.items():
        selected: dict[str, tuple[str, bool]] = {}
        order: list[str] = []
        for configured in cfg.get("known_processes") or []:
            text = str(configured).strip()
            key = _process_key(text)
            if not key or key not in canonical_keys:
                continue
            exact = process_basename(text).lower() in exact_keys
            if key not in order:
                order.append(key)
            if key not in selected or (exact and not selected[key][1]):
                selected[key] = (text, exact)
        hits = [selected[key][0] for key in order if key in selected]
        if hits:
            matches[str(service)] = hits
    return matches


def _process_only_allowed(matches: dict[str, list[str]]) -> bool:
    keys = {
        _process_key(process)
        for values in matches.values()
        for process in values
    }
    return bool(keys) and not keys.issubset(_PROCESS_ONLY_BLOCKLIST)


def _chains(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item is not None]


def _managed_chain(chains: list[str]) -> bool:
    for chain in chains:
        upper = chain.upper()
        if upper in {"AI", "DEV"} or upper.startswith(("AI-", "DEV-")):
            return True
    return False


def _fallback_hit(chains: list[str], rule: str) -> bool:
    if rule.strip().upper().startswith("MATCH"):
        return True
    upper = {chain.upper() for chain in chains}
    return "DIRECT" in upper or "MATCH" in upper


def connections_from_payload(payload: Any) -> list[dict[str, Any]]:
    """Accept the mihomo ``/connections`` object (or a bare connection list)."""
    if isinstance(payload, dict):
        items = payload.get("connections")
    else:
        items = payload
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def analyze_connections(
    payload: Any, services: dict[str, dict[str, Any]]
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Extract fallback-routed host observations from one sample.

    Hostname brand evidence remains primary.  Curated process evidence can
    attribute an otherwise unbranded host (for example a CDN endpoint) to a
    service, but broad runtimes such as ``node`` are context only: otherwise
    every application interpreted by that runtime would pollute the review
    queue.  Full process paths are never retained.
    """
    connections = connections_from_payload(payload)
    stats = {
        "connections": len(connections),
        "ignored": 0,
        "fallback": 0,
        "covered_chain": 0,
        "covered_domain": 0,
        "candidates": 0,
        "process_present": 0,
        "process_matched": 0,
        "process_evidence": 0,
    }
    observations: dict[str, dict[str, Any]] = {}
    for connection in connections:
        metadata = connection.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        host = normalize_host(metadata.get("host"))
        chains = _chains(connection.get("chains"))
        rule = str(connection.get("rule") or "")
        processes = observed_processes(metadata)
        process_hits = process_matches(metadata, services) if processes else {}
        if processes:
            stats["process_present"] += 1
        if process_hits:
            stats["process_matched"] += 1
        if not host:
            stats["ignored"] += 1
            continue
        if _managed_chain(chains):
            stats["covered_chain"] += 1
            continue
        if not _fallback_hit(chains, rule):
            stats["ignored"] += 1
            continue
        stats["fallback"] += 1
        if covered_by_known_domain(host, services):
            stats["covered_domain"] += 1
            continue

        matches = brand_matches(host, services)
        candidate_services: set[str] = set()
        evidence: set[str] = set()
        if matches:
            # Brand text is more specific than the executable happened to be:
            # Claude Code running as node must not make every Claude hostname
            # an npm candidate merely because dev's npm service owns node.
            candidate_services.update(matches)
            evidence.add("brand")
            if set(matches) & set(process_hits):
                evidence.add("process")
        elif process_hits and _process_only_allowed(process_hits):
            candidate_services.update(process_hits)
            evidence.add("process")
        if not candidate_services:
            stats["ignored"] += 1
            continue

        entry = observations.setdefault(
            host,
            {
                "domain": host,
                "apex": apex_domain(host),
                "services": set(),
                "matches": set(),
                "processes": set(),
                "process_matches": set(),
                "evidence": set(),
                "sample_chains": [],
                "sample_rules": [],
            },
        )
        entry["services"].update(candidate_services)
        entry["evidence"].update(evidence)
        for values in matches.values():
            entry["matches"].update(values)
        entry["processes"].update(processes)
        for values in process_hits.values():
            entry["process_matches"].update(values)
        if chains and chains not in entry["sample_chains"]:
            entry["sample_chains"].append(chains)
            del entry["sample_chains"][MAX_SAMPLES:]
        if rule and rule not in entry["sample_rules"]:
            entry["sample_rules"].append(rule)
            del entry["sample_rules"][MAX_SAMPLES:]

    stats["candidates"] = len(observations)
    stats["process_evidence"] = sum(
        1 for entry in observations.values() if "process" in entry["evidence"]
    )
    return observations, stats


def _merge_unique_list(target: list[Any], value: Any, limit: int = MAX_SAMPLES) -> None:
    if value not in target:
        target.append(value)
        del target[limit:]


def merge_observations(
    stored: dict[str, Any],
    observations: dict[str, dict[str, Any]],
    *,
    now: str,
) -> int:
    """Merge one polling sample into state.  Returns newly discovered hosts.

    ``count`` increments at most once per host per polling sample.  That makes it
    a frequency signal across time instead of a count of simultaneous sockets.
    """
    new_hosts = 0
    for host, observation in sorted(observations.items()):
        current = stored.get(host)
        if not isinstance(current, dict):
            new_hosts += 1
            current = {
                "domain": host,
                "apex": observation.get("apex") or apex_domain(host),
                "services": [],
                "matches": [],
                "count": 0,
                "first_seen": now,
                "last_seen": now,
                "processes": [],
                "process_matches": [],
                "evidence": [],
                "sample_chains": [],
                "sample_rules": [],
            }
            stored[host] = current
        current["count"] = int(current.get("count") or 0) + 1
        current["last_seen"] = now
        current.setdefault("first_seen", now)
        current["apex"] = current.get("apex") or observation.get("apex") or apex_domain(host)
        for service in sorted(observation.get("services") or []):
            _merge_unique_list(current.setdefault("services", []), service, limit=20)
        for match in sorted(observation.get("matches") or []):
            _merge_unique_list(current.setdefault("matches", []), match, limit=20)
        for process in sorted(observation.get("processes") or []):
            _merge_unique_list(current.setdefault("processes", []), process, limit=20)
        for process in sorted(observation.get("process_matches") or []):
            _merge_unique_list(current.setdefault("process_matches", []), process, limit=20)
        for evidence in sorted(observation.get("evidence") or []):
            _merge_unique_list(current.setdefault("evidence", []), evidence, limit=5)
        for chains in observation.get("sample_chains") or []:
            _merge_unique_list(current.setdefault("sample_chains", []), chains)
        for rule in observation.get("sample_rules") or []:
            _merge_unique_list(current.setdefault("sample_rules", []), rule)
    return new_hosts


def _controller_url(raw: Any) -> tuple[str | None, str | None]:
    """Normalize mihomo's external-controller value to a loopback HTTP URL."""
    if isinstance(raw, int):
        raw = str(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None, "external-controller is not configured"
    value = raw.strip()
    if value.startswith("/") or value.endswith(".sock"):
        return None, "unix-socket external controllers are not supported"
    if value.startswith("pipe:") or value.startswith("\\\\"):
        return None, "named-pipe external controllers are not supported"

    scheme = "http"
    if "://" in value:
        parsed = urllib.parse.urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None, f"unsupported external-controller URL: {parsed.scheme or value}"
        scheme = parsed.scheme
        # Userinfo is not part of mihomo's controller syntax, but never carry it
        # into state or reports if a user pasted a URL-shaped value anyway.
        value = parsed.netloc.rsplit("@", 1)[-1]

    if value.startswith(":"):
        host = "127.0.0.1"
        port = value[1:]
    elif value.isdigit():
        host = "127.0.0.1"
        port = value
    else:
        host, separator, port = value.rpartition(":")
        if not separator:
            return None, "external-controller has no port"
        host = host.strip("[]") or "127.0.0.1"
    if not port.isdigit() or not 0 < int(port) < 65536:
        return None, "external-controller has an invalid port"
    if host in {"", "0.0.0.0", "::"}:
        host = "127.0.0.1"
    display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"{scheme}://{display_host}:{int(port)}", None


def discover_controller(config_path: str | Path | None) -> dict[str, Any]:
    """Find external-controller URL and secret in the runtime config.

    The returned ``secret`` is internal-only: callers must not copy it into state,
    result JSON, logs, or the suggestions file.
    """
    result: dict[str, Any] = {
        "configured": False,
        "supported": False,
        "url": None,
        "secret": None,
        "config": str(config_path) if config_path else None,
        "reason": None,
    }
    if not config_path:
        result["reason"] = "runtime config.yaml not found"
        return result
    path = Path(config_path).expanduser()
    result["config"] = str(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        result["reason"] = f"cannot read runtime config: {type(exc).__name__}: {exc}"
        return result
    except yaml.YAMLError as exc:
        result["reason"] = f"invalid runtime config: {type(exc).__name__}: {exc}"
        return result
    if not isinstance(data, dict):
        result["reason"] = "runtime config is not a mapping"
        return result

    secret = data.get("secret")
    result["secret"] = str(secret) if secret not in (None, "") else None
    url, error = _controller_url(data.get("external-controller"))
    if error:
        result["reason"] = error
        return result
    result.update({"configured": True, "supported": True, "url": url})
    return result


def fetch_connections(
    base_url: str,
    *,
    secret: str | None = None,
    timeout: float = 1.5,
) -> dict[str, Any]:
    """Fetch mihomo's ``/connections`` snapshot with optional Bearer auth."""
    url = base_url.rstrip("/") + "/connections"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    if secret:
        request.add_header("Authorization", f"Bearer {secret}")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
    payload = json.loads(body.decode("utf-8", "replace"))
    if not isinstance(payload, dict):
        raise ValueError("/connections returned a non-object JSON payload")
    return payload


def put_config_reload(
    base_url: str,
    *,
    path: str,
    secret: str | None = None,
    timeout: float = 5.0,
) -> None:
    """Ask mihomo to reload the running config, re-reading provider files.

    Existing connections survive the reload; only the rule/provider state is
    refreshed.  Raises on transport/HTTP errors — callers decide how graceful
    they need to be.
    """
    url = base_url.rstrip("/") + "/configs?force=true"
    body = json.dumps({"path": path}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    if secret:
        request.add_header("Authorization", f"Bearer {secret}")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()


def _error_reason(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in {401, 403}:
            return "external-controller unauthorized; check secret"
        return f"external-controller HTTP {exc.code}"
    return f"external-controller unavailable: {type(exc).__name__}: {exc}"


def _public_candidate(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "domain": str(entry.get("domain") or ""),
        "apex": str(entry.get("apex") or ""),
        "services": sorted(str(item) for item in entry.get("services") or []),
        "matches": sorted(str(item) for item in entry.get("matches") or []),
        "processes": sorted(str(item) for item in entry.get("processes") or []),
        "process_matches": sorted(str(item) for item in entry.get("process_matches") or []),
        "evidence": sorted(str(item) for item in entry.get("evidence") or []),
        "count": int(entry.get("count") or 0),
        "first_seen": entry.get("first_seen"),
        "last_seen": entry.get("last_seen"),
        "sample_chains": entry.get("sample_chains") or [],
        "sample_rules": entry.get("sample_rules") or [],
    }


def read_suggestions(path: str | Path) -> dict[str, Any] | None:
    """Read a suggestions file, returning ``None`` when absent or malformed."""
    data = _load_json(Path(path).expanduser())
    if not data or not isinstance(data.get("candidates"), list):
        return None
    return data


def sample_connections(
    config_path: str | Path | None,
    *,
    state_path: str | Path | None,
    out_path: str | Path,
    services: dict[str, dict[str, Any]] | None = None,
    timeout: float = 1.5,
    fetcher: Callable[..., dict[str, Any]] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Take one /connections sample, update aggregate state, and write advice.

    The function is deliberately total: controller absence, connection refusal,
    bad auth, malformed JSON, and unwritable advice files are represented in the
    report instead of escaping as watch-breaking exceptions.
    """
    now = _now()
    output = Path(out_path).expanduser()
    state_file = Path(state_path).expanduser() if state_path else None
    controller = discover_controller(config_path)
    fetch = fetcher or fetch_connections
    if services is None:
        services = load_service_catalog()

    state = _load_json(state_file) if state_file else {}
    learn_state = state.get("learn")
    if not isinstance(learn_state, dict) or learn_state.get("version") != 1:
        learn_state = {"version": 1, "samples": 0, "connections_seen": 0, "candidates": {}}
    candidates = learn_state.setdefault("candidates", {})
    if not isinstance(candidates, dict):
        candidates = {}
        learn_state["candidates"] = candidates

    last_stats = {
        "connections": 0,
        "ignored": 0,
        "fallback": 0,
        "covered_chain": 0,
        "covered_domain": 0,
        "candidates": 0,
        "process_present": 0,
        "process_matched": 0,
        "process_evidence": 0,
    }
    new_candidates = 0
    available = False
    reason: str | None = None

    if not controller.get("configured") or not controller.get("supported"):
        reason = str(controller.get("reason") or "external-controller is not configured")
    else:
        try:
            payload = fetch(
                str(controller["url"]),
                secret=controller.get("secret"),
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001 - the external controller is optional
            reason = _error_reason(exc)
        else:
            observations, last_stats = analyze_connections(payload, services)
            new_candidates = merge_observations(candidates, observations, now=now)
            available = True
            learn_state["samples"] = int(learn_state.get("samples") or 0) + 1
            learn_state["connections_seen"] = int(
                learn_state.get("connections_seen") or 0
            ) + int(last_stats.get("connections") or 0)
            learn_state["last_sample_at"] = now

    learn_state["last_check_at"] = now
    learn_state["controller"] = controller.get("url")
    learn_state["last_error"] = reason
    state["learn"] = learn_state

    write_error: str | None = None
    if not dry_run:
        if state_file:
            try:
                _write_json(state_file, state)
            except OSError as exc:
                write_error = f"state: {type(exc).__name__}: {exc}"

    dismissed = load_dismissed(output.parent / DISMISSED_FILE)
    public_candidates = [
        _public_candidate(candidates[key])
        for key in sorted(candidates)
        if isinstance(candidates.get(key), dict) and key not in dismissed
    ]
    report: dict[str, Any] = {
        "version": 1,
        "generated_at": now,
        "config": controller.get("config"),
        "controller": controller.get("url"),
        "configured": bool(controller.get("configured")),
        "available": available,
        "reason": reason,
        "summary": {
            "candidates": len(public_candidates),
            "new_candidates": new_candidates,
            "samples": int(learn_state.get("samples") or 0),
            "connections_seen": int(learn_state.get("connections_seen") or 0),
            "last_connections": int(last_stats.get("connections") or 0),
            "last_fallback": int(last_stats.get("fallback") or 0),
            "last_candidates": int(last_stats.get("candidates") or 0),
            "last_covered_chain": int(last_stats.get("covered_chain") or 0),
            "last_covered_domain": int(last_stats.get("covered_domain") or 0),
            "last_ignored": int(last_stats.get("ignored") or 0),
            "last_process_present": int(last_stats.get("process_present") or 0),
            "last_process_matched": int(last_stats.get("process_matched") or 0),
            "last_process_evidence": int(last_stats.get("process_evidence") or 0),
        },
        "candidates": public_candidates,
    }
    if write_error:
        report["state_error"] = write_error

    if not dry_run:
        # A client with no external-controller is the common default.  Do not
        # create noise in out/ merely for that environment; once learning has
        # succeeded (or a file already exists), keep the report current so a
        # controller disappearing is visible instead of silently stale.
        should_write = available or bool(public_candidates) or output.exists()
        if should_write:
            try:
                _write_json(output, report)
            except OSError as exc:
                report["output_error"] = f"{type(exc).__name__}: {exc}"

    result = dict(report)
    result["path"] = str(output)
    return result


def render_snippet(
    report: dict[str, Any],
    services: dict[str, dict[str, Any]],
) -> str:
    """Render review candidates as a paste-ready services.yaml fragment.

    The fragment is verbatim observed hosts grouped under their best-guess
    service.  The apex is only mentioned in the evidence comment: widening to an
    apex is exactly the kind of decision a human must make (a shared-CDN apex
    must never become a DOMAIN-SUFFIX entry).  Domains already covered by the
    service's curated ``known_domains`` are dropped defensively.
    """
    candidates = report.get("candidates") or []
    lines: list[str] = []
    for item in candidates:
        domain = str(item.get("domain") or "")
        if not domain:
            continue
        names = sorted(str(n) for n in item.get("services") or [])
        if not names:
            continue
        primary = names[0]
        cfg = services.get(primary) or {}
        known = {
            normalize_host(d) for d in cfg.get("known_domains") or []
        }
        if domain in known or any(
            domain.endswith("." + entry) for entry in known if entry
        ):
            continue
        evidence = (
            f"count={int(item.get('count') or 0)}"
            f" last={item.get('last_seen') or '-'}"
            f" apex={item.get('apex') or '-'}"
        )
        kinds = sorted(str(kind) for kind in item.get("evidence") or [] if kind)
        if kinds:
            evidence += f" via={'+'.join(kinds)}"
        process_hits = [
            re.sub(r"\s+", " ", str(process)).strip()
            for process in item.get("process_matches") or []
        ]
        process_hits = [process for process in process_hits if process]
        if process_hits:
            shown = process_hits[:3]
            evidence += " proc=" + ",".join(shown)
            if len(process_hits) > len(shown):
                evidence += ",…"
        if len(names) > 1:
            evidence += f" also_matches={','.join(names[1:])}"
        lines.append((primary, domain, evidence))

    if not lines:
        return ""
    lines.sort(key=lambda row: (row[0], row[1]))
    out = ["services:"]
    current: str | None = None
    for service, domain, evidence in lines:
        if service != current:
            out.append(f"  {service}:")
            out.append("    known_domains:")
            current = service
        out.append(f"      - {domain}  # learned: {evidence}")
    return "\n".join(out) + "\n"


def compact_report(report: dict[str, Any]) -> dict[str, Any]:
    """Small watch-result projection; never includes candidate connection detail."""
    summary = report.get("summary") or {}
    return {
        "available": bool(report.get("available")),
        "configured": bool(report.get("configured")),
        "controller": report.get("controller"),
        "candidates": int(summary.get("candidates") or 0),
        "new_candidates": int(summary.get("new_candidates") or 0),
        "samples": int(summary.get("samples") or 0),
        "path": report.get("path"),
        "reason": report.get("reason"),
        "output_error": report.get("output_error"),
        "state_error": report.get("state_error"),
    }
