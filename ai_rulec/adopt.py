"""Local learned-domain adoption overlay.

The overlay is deliberately small and build-local: ``out/adopted-domains.json``
records exact hosts that were first observed by the learner and then approved
through agent-plan.  A normal ``build`` merges those hosts into the in-memory
service catalog before source attribution, so curated-seed handling in
``catalog.py`` remains the single path that turns them into rule-provider
entries.  The overlay never edits the packaged or repository services.yaml.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from . import platforms
from .learn import normalize_host

ADOPTED_FILE = "adopted-domains.json"
SCHEMA_VERSION = 1


def adopted_path_for_out(out: str | Path) -> Path:
    return Path(out).expanduser() / ADOPTED_FILE


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def empty_adoptions() -> dict[str, Any]:
    return {"version": SCHEMA_VERSION, "services": {}}


def load_adoptions(path: str | Path) -> dict[str, Any]:
    """Read the overlay; malformed or absent content means no adoptions."""
    target = Path(path).expanduser()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_adoptions()
    if not isinstance(data, dict) or data.get("version") != SCHEMA_VERSION:
        return empty_adoptions()
    services = data.get("services")
    if not isinstance(services, dict):
        return empty_adoptions()
    normalized: dict[str, Any] = {"version": SCHEMA_VERSION, "services": {}}
    for raw_service, entry in services.items():
        if not isinstance(raw_service, str) or not isinstance(entry, dict):
            continue
        domains = entry.get("domains")
        if not isinstance(domains, dict):
            continue
        clean: dict[str, dict[str, Any]] = {}
        for raw_domain, meta in domains.items():
            normalized_domain = normalize_host(raw_domain)
            if not normalized_domain:
                continue
            clean[normalized_domain] = meta if isinstance(meta, dict) else {}
        if clean:
            normalized["services"][raw_service] = {"domains": dict(sorted(clean.items()))}
    normalized["services"] = dict(sorted(normalized["services"].items()))
    return normalized


def write_adoptions(path: str | Path, data: dict[str, Any]) -> None:
    """Persist the overlay atomically with user-only permissions."""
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


def adoption_domains(data: dict[str, Any]) -> dict[str, list[str]]:
    """Project overlay data to ``service -> sorted exact domains``."""
    result: dict[str, list[str]] = {}
    services = data.get("services")
    if not isinstance(services, dict):
        return result
    for service, entry in services.items():
        if not isinstance(entry, dict):
            continue
        domains = entry.get("domains")
        if isinstance(domains, dict):
            result[str(service)] = sorted(str(domain) for domain in domains)
    return result


def covered_by_service_domains(host: str, domains: list[str]) -> bool:
    """True when an exact or broader DOMAIN-SUFFIX-style entry already covers host."""
    for domain in domains:
        if host == domain or host.endswith("." + domain):
            return True
    return False


def merge_adopted_services(
    services: dict[str, dict[str, Any]], data: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Return a service catalog copy with adopted exact hosts in known_domains.

    Entries whose service no longer exists are ignored rather than invented:
    adoption may supplement a service, never create a new service or pack.
    """
    adopted = adoption_domains(data)
    if not adopted:
        return services
    merged: dict[str, dict[str, Any]] = {}
    for service, cfg in services.items():
        item = dict(cfg)
        additions = adopted.get(str(service)) or []
        if additions:
            known = [str(domain) for domain in item.get("known_domains") or []]
            normalized_known = [domain.strip().lower() for domain in known]
            for domain in additions:
                if not covered_by_service_domains(domain, normalized_known):
                    known.append(domain)
                    normalized_known.append(domain)
            item["known_domains"] = known
        merged[str(service)] = item
    return merged


def adopt_domains(
    path: str | Path,
    *,
    service: str,
    domains: list[str],
    source: str = "agent-plan",
    now: str | None = None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Add exact domains to the overlay.

    Returns ``(updated_data, added, already_present)``.  Existing entries keep
    their original timestamp/source so retries do not erase provenance.
    """
    data = load_adoptions(path)
    services = data.setdefault("services", {})
    entry = services.setdefault(service, {"domains": {}})
    domain_map = entry.setdefault("domains", {})
    added: list[str] = []
    present: list[str] = []
    stamp = now or _now()
    for domain in domains:
        if domain in domain_map:
            present.append(domain)
            continue
        domain_map[domain] = {"adopted_at": stamp, "source": source}
        added.append(domain)
    if added:
        write_adoptions(path, data)
    return data, added, present
