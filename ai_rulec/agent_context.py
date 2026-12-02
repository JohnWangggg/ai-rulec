"""Redacted control-plane context for local AI agents.

The context command is a read-only boundary: it gives an agent enough stable,
structured evidence to reason about the proxy-rule system without handing it raw
profiles, subscription material, controller secrets, node inventories, or full
traffic metadata.  It is not a sandbox; the honest safety model is documented in
``safety_rules`` in the emitted schema.
"""
from __future__ import annotations

import json
import os
import platform as platform_module
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .catalog import curation_compact
from .coverage_diff import compact_summary as compact_coverage_diff
from .coverage_diff import diff_path_for_out
from .egress import egress_policies_from_meta, egress_policy_for, load_egress_policies
from . import __version__, defaults, paths
from .adopt import adopted_path_for_out, load_adoptions, merge_adopted_services
from .learn import (
    DISMISSED_FILE,
    LEARNED_FILE,
    annotate_candidates,
    discover_controller,
    load_dismissed,
    load_service_catalog,
    read_suggestions,
)
from .merge import AUTO_SWITCH_GROUP_TYPES, BUILTIN_TARGETS
from .profile import list_backups, load_yaml
from .runtime_check import history_path_for_meta, redact_url
from .runtime_trends import load_trends
from .status import profile_status

SCHEMA_VERSION = 1
RUNTIME_EVENT_LIMIT = 5


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def display_path(value: object) -> str | None:
    """Fold the user's home directory in a path without resolving it away."""
    if not isinstance(value, str) or not value:
        return None
    raw = Path(value).expanduser()
    home = Path.home()
    try:
        absolute = raw if raw.is_absolute() else raw.absolute()
        candidates = [absolute, home]
        try:
            candidates = [absolute.resolve(), home.resolve()]
        except OSError:
            pass
        relative = candidates[0].relative_to(candidates[1])
    except (OSError, ValueError):
        try:
            if str(raw) == str(home):
                return "~"
        except (OSError, RuntimeError):
            pass
        return str(raw)
    return "~" if not str(relative) or str(relative) == "." else "~/" + relative.as_posix()


def _redact_home_text(value: str) -> str:
    home_path = Path.home()
    aliases = [str(home_path)]
    try:
        resolved = str(home_path.resolve())
    except OSError:
        resolved = ""
    if resolved and resolved not in aliases:
        aliases.append(resolved)
    for home in sorted(aliases, key=len, reverse=True):
        if not home or home == "/":
            continue
        # Do not fold a suffix that merely appears inside a longer path
        # (/private/var/... when home is /var/...) or a sibling prefix
        # (/home/<other-user> when home is /home/<user>).  macOS commonly
        # exposes /var as a symlink to /private/var, so both spellings matter.
        pattern = re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(home) + r"(?![A-Za-z0-9_.-])")
        value = pattern.sub("~", value)
    return value


def _replace_text(value: Any, old: str | None, new: str) -> Any:
    """Recursively replace one sensitive literal inside free-form strings."""
    if not old:
        return value
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [_replace_text(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replace_text(item, old, new) for key, item in value.items()}
    return value


def redact_agent_value(value: Any) -> Any:
    """Public recursively home-redacting helper shared by agent-facing commands."""
    return _redact_value(value)


def _redact_value(value: Any) -> Any:
    """Apply the final home-path pass to every string in the document."""
    if isinstance(value, str):
        return _redact_home_text(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    return value


def _service_group_map(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Reconstruct generated service groups without exposing proxy-node names."""
    groups = [
        group
        for group in (data.get("proxy-groups") or [])
        if isinstance(group, dict) and group.get("name")
    ]
    by_name = {str(group["name"]): group for group in groups}
    generated_names: set[str] = set()
    entries: dict[str, dict[str, Any]] = {}

    def classify(target: object) -> dict[str, Any]:
        name = str(target or "")
        if name in BUILTIN_TARGETS:
            return {"type": "builtin", "name": name, "redacted": False}
        group = by_name.get(name)
        if isinstance(group, dict):
            group_type = str(group.get("type") or "unknown")
            return {
                "type": "generated-group" if name in generated_names else "group",
                "name": name,
                "group_type": group_type,
                "auto_switch": group_type.lower() in AUTO_SWITCH_GROUP_TYPES,
                "redacted": False,
            }
        # A concrete subscription node is deliberately never named.  An agent
        # only needs to know that the service is pinned outside a group.
        return {"type": "proxy-node", "redacted": True}

    for rule in data.get("rules") or []:
        parts = [part.strip() for part in str(rule).split(",")]
        if len(parts) != 3 or parts[0].upper() != "RULE-SET":
            continue
        provider, target = parts[1], parts[2]
        service = provider[:-7] if provider.endswith("-domain") else provider
        if target == service or not target.endswith(f"-{service}"):
            continue
        group = by_name.get(target)
        if group is None:
            continue
        prefix = target[: -len(service) - 1] if len(target) > len(service) else ""
        if prefix:
            generated_names.add(prefix)
        generated_names.add(target)
        proxies = [str(item) for item in group.get("proxies") or []]
        egress = classify(proxies[0]) if proxies else {"type": "empty", "redacted": False}
        entries.setdefault(
            service,
            {
                "group": target,
                "prefix": prefix,
                "egress": egress,
                "fallbacks": [classify(item) for item in proxies[1:]],
            },
        )

    if not entries:
        # Hand-copied or partially damaged profiles may have generated groups
        # but no RULE-SET lines.  The built-in AI/DEV convention is still
        # useful evidence; custom prefixes intentionally require rules.
        for name, group in by_name.items():
            if not name.startswith(("AI-", "DEV-")):
                continue
            prefix, service = name.split("-", 1)
            generated_names.add(prefix)
            generated_names.add(name)
            proxies = [str(item) for item in group.get("proxies") or []]
            entries[service] = {
                "group": name,
                "prefix": prefix,
                "egress": classify(proxies[0]) if proxies else {"type": "empty", "redacted": False},
                "fallbacks": [classify(item) for item in proxies[1:]],
            }

    for entry in entries.values():
        egress = entry.get("egress") or {}
        if egress.get("type") == "group" and egress.get("name") in generated_names:
            egress["type"] = "generated-group"
        for fallback in entry.get("fallbacks") or []:
            if fallback.get("type") == "group" and fallback.get("name") in generated_names:
                fallback["type"] = "generated-group"

    return {
        "services": dict(sorted(entries.items())),
        "generated_group_names": sorted(generated_names),
        "available_egress_groups": [
            {
                "name": str(group.get("name")),
                "type": str(group.get("type") or "unknown"),
                "auto_switch": str(group.get("type") or "").lower()
                in AUTO_SWITCH_GROUP_TYPES,
            }
            for group in groups
            if str(group.get("name")) not in generated_names
        ],
    }


def _meta_services(meta: dict[str, Any]) -> list[str]:
    services: set[str] = set()
    for rule in meta.get("rules") or []:
        parts = [part.strip() for part in str(rule).split(",")]
        if len(parts) != 3 or parts[0].upper() != "RULE-SET":
            continue
        provider = parts[1]
        services.add(provider[:-7] if provider.endswith("-domain") else provider)
    return sorted(services)


def _build_section(out: Path, meta_path: Path) -> dict[str, Any]:
    catalog_path = out / "catalog.json"
    coverage_path = out / "coverage.json"
    coverage_diff_path = Path(diff_path_for_out(str(out)))
    catalog = _read_json(catalog_path)
    coverage = _read_json(coverage_path)
    coverage_diff = _read_json(coverage_diff_path)
    section: dict[str, Any] = {
        "out": display_path(str(out)),
        "exists": out.is_dir(),
        "catalog": {"path": display_path(str(catalog_path)), "exists": catalog_path.is_file()},
        "coverage": {"path": display_path(str(coverage_path)), "exists": coverage_path.is_file()},
        "coverage_diff": {
            "path": display_path(str(coverage_diff_path)),
            "exists": coverage_diff_path.is_file(),
        },
        "meta": {"path": display_path(str(meta_path)), "exists": meta_path.is_file()},
    }
    if (
        coverage_diff.get("kind") == "ai-rulec-coverage-diff"
        and coverage_diff.get("schema_version") == 1
    ):
        section["coverage_diff"].update(compact_coverage_diff(coverage_diff))
    elif coverage_diff_path.is_file():
        section["coverage_diff"]["error"] = "invalid or unreadable coverage diff"
    if catalog:
        section["catalog"].update(
            {
                "schema_version": catalog.get("schema_version"),
                "generated_at": catalog.get("generated_at"),
                "counts": {
                    "domains": len(catalog.get("domains") or {}),
                    "processes": len(catalog.get("processes") or {}),
                    "ip_asns": len(catalog.get("ip_asns") or {}),
                    "ip_cidrs": len(catalog.get("ip_cidrs") or {}),
                    "url_regex": len(catalog.get("url_regex") or {}),
                },
                "probe_summary": catalog.get("probe_summary"),
            }
        )
    if coverage:
        services = coverage.get("services") or {}
        section["coverage"].update(
            {
                "schema_version": coverage.get("schema_version"),
                "generated_at": coverage.get("generated_at"),
                "summary": coverage.get("summary") or {},
                "services": sorted(str(name) for name in services),
                "curation_conflicts": curation_compact(
                    (coverage.get("conflicts") or {}).get("curation") or {}
                ),
                "sources": {
                    str(name): {
                        "domain_rules": int(stat.get("domain_rules", 0) or 0),
                        "routed_domains": int(stat.get("routed_domains", 0) or 0),
                        "unrouted_domains": int(stat.get("unrouted_domains", 0) or 0),
                        "empty": bool(stat.get("empty")),
                    }
                    for name, stat in (coverage.get("sources") or {}).items()
                    if isinstance(stat, dict)
                },
            }
        )
    if meta_path.is_file():
        try:
            meta = load_yaml(meta_path)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            section["meta"]["error"] = f"{type(exc).__name__}: {exc}"
        else:
            section["meta"].update(
                {
                    "services": _meta_services(meta),
                    "egress_policies": egress_policies_from_meta(meta),
                    "counts": {
                        "rule_providers": len(meta.get("rule-providers") or {}),
                        "proxy_groups": len(meta.get("proxy-groups") or []),
                        "rules": len(meta.get("rules") or []),
                    },
                }
            )
    return section


def _runtime_event_summary(event: dict[str, Any]) -> dict[str, Any]:
    regressions = event.get("regressions") or []
    improvements = event.get("improvements") or []
    before = (event.get("before") or {}).get("summary") or {}
    after = (event.get("after") or {}).get("summary") or {}
    rollback = event.get("auto_rollback") or {}
    return {
        "checked_at": event.get("checked_at"),
        "status": event.get("status"),
        "regressions": {
            "count": len(regressions),
            "ids": [str(item.get("id")) for item in regressions if item.get("id")],
        },
        "improvements": {
            "count": len(improvements),
            "ids": [str(item.get("id")) for item in improvements if item.get("id")],
        },
        "changed": len(event.get("changed") or []),
        "before_checks": {"ok": before.get("ok"), "total": before.get("total")},
        "after_checks": {"ok": after.get("ok"), "total": after.get("total")},
        "limitations_count": len(event.get("limitations") or []),
        "auto_rollback": "restored" if rollback.get("ok") else "failed" if rollback else None,
    }


def _runtime_history(path: Path, limit: int = RUNTIME_EVENT_LIMIT) -> dict[str, Any]:
    if not path.is_file():
        return {"path": display_path(str(path)), "exists": False, "events": []}
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 1024 * 1024), os.SEEK_SET)
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError as exc:
        return {
            "path": display_path(str(path)),
            "exists": True,
            "error": f"{type(exc).__name__}: {exc}",
            "events": [],
        }
    events: list[dict[str, Any]] = []
    for line in reversed(lines):
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if isinstance(raw, dict) and raw.get("type") == "verified-apply":
            events.append(_runtime_event_summary(raw))
        if len(events) >= limit:
            break
    return {
        "path": display_path(str(path)),
        "exists": True,
        "events": events,
        "latest": events[0] if events else None,
    }


def _agent_plan_event_summary(event: dict[str, Any]) -> dict[str, Any]:
    plan = event.get("plan") or {}
    result = event.get("result") or {}
    validation_errors = result.get("validation_errors") or []
    return {
        "checked_at": event.get("checked_at"),
        "mode": event.get("mode"),
        "ok": event.get("ok"),
        "action": plan.get("action"),
        "summary": plan.get("summary"),
        "mapping": plan.get("mapping") or {},
        "target": plan.get("target"),
        "service": plan.get("service"),
        "adopted_domains": (
            len(plan.get("domains") or [])
            if plan.get("action") == "adopt-learned" and isinstance(plan.get("domains") or [], list)
            else 0
        ),
        "validation_errors": len(validation_errors),
        "error_present": bool(event.get("error")),
    }


def _agent_plan_history(path: Path, limit: int = RUNTIME_EVENT_LIMIT) -> dict[str, Any]:
    if not path.is_file():
        return {"path": display_path(str(path)), "exists": False, "events": []}
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 1024 * 1024), os.SEEK_SET)
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError as exc:
        return {
            "path": display_path(str(path)),
            "exists": True,
            "error": f"{type(exc).__name__}: {exc}",
            "events": [],
        }
    events: list[dict[str, Any]] = []
    for line in reversed(lines):
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if isinstance(raw, dict) and raw.get("type") == "agent-plan":
            events.append(_agent_plan_event_summary(raw))
        if len(events) >= limit:
            break
    return {
        "path": display_path(str(path)),
        "exists": True,
        "events": events,
        "latest": events[0] if events else None,
    }


def _controller_summary(config_path: object) -> dict[str, Any]:
    if not config_path:
        return {"configured": False, "supported": False, "reason": "runtime config.yaml not found"}
    controller = discover_controller(str(config_path))
    result: dict[str, Any] = {
        "configured": bool(controller.get("configured")),
        "supported": bool(controller.get("supported")),
        "reason": controller.get("reason"),
    }
    url = controller.get("url")
    if isinstance(url, str):
        try:
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if host in {"localhost", "127.0.0.1", "::1"}:
                scope = "loopback"
            elif host:
                scope = "non-loopback"
            else:
                scope = "unknown"
            result["endpoint"] = {"scope": scope, "port": parsed.port}
        except ValueError:
            result["endpoint"] = {"scope": "unknown", "port": None}
    return result


def _backup_summary(profile_path: str | Path) -> dict[str, Any]:
    backups = list_backups(profile_path)
    result: dict[str, Any] = {}
    now = time.time()
    for kind in ("profile", "rules"):
        items = backups.get(kind) or []
        latest_age = None
        if items:
            try:
                latest_age = max(0, int(now - Path(items[0]).stat().st_mtime))
            except OSError:
                latest_age = None
        result[kind] = {"count": len(items), "latest_age_seconds": latest_age}
    return result


def _runtime_section(
    status: dict[str, Any] | None,
    *,
    meta_path: Path,
) -> dict[str, Any]:
    history_file = history_path_for_meta(meta_path)
    history = _runtime_history(history_file)
    trends = load_trends(history_file)
    plan_history = _agent_plan_history(paths.agent_plan_history_for_meta(meta_path))
    if status is None:
        return {
            "profile_attached": False,
            "port": None,
            "port_open": None,
            "controller": {"configured": False, "supported": False, "reason": "no profile attached"},
            "provider_cache": {"ok": None, "summary": {}, "rules_files": None},
            "watch": {
                "exists": False,
                "last_run": None,
                "last_seen": None,
                "interval": None,
                "age_seconds": None,
                "stale": None,
                "last_action": None,
                "last_ok": None,
            },
            "backups": {
                "profile": {"count": 0, "latest_age_seconds": None},
                "rules": {"count": 0, "latest_age_seconds": None},
            },
            "verified_apply_history": history,
            "trends": trends,
            "agent_plan_history": plan_history,
        }
    cache = status.get("cache") or {}
    watch = status.get("watch") or {}
    return {
        "profile_attached": True,
        "port": status.get("port"),
        "port_open": status.get("port_open"),
        "controller": _controller_summary(status.get("config")),
        "provider_cache": {
            "ok": cache.get("ok"),
            "summary": cache.get("summary") or {},
            "rules_files": status.get("rules_files"),
        },
        "watch": {
            "exists": watch.get("exists"),
            "last_run": watch.get("last_run"),
            "last_seen": watch.get("last_seen"),
            "interval": watch.get("interval"),
            "age_seconds": watch.get("age_seconds"),
            "stale": watch.get("stale"),
            "last_action": watch.get("last_action"),
            "last_ok": watch.get("last_ok"),
        },
        "backups": _backup_summary(str(status.get("profile"))),
        "verified_apply_history": history,
        "trends": trends,
        "agent_plan_history": plan_history,
    }


def _health_section(
    status: dict[str, Any] | None,
    *,
    agents_path: str | None,
    agent_names: list[str] | None,
    proxy_url: str | None,
    refresh: bool,
    timeout: float,
    workers: int,
) -> dict[str, Any]:
    catalog: dict[str, Any] = {}
    catalog_error = None
    agent_defs: dict[str, dict[str, Any]] = {}
    try:
        from .health import load_agents

        agent_defs = load_agents(defaults.resolve("agents", agents_path))
        for name, agent in sorted(agent_defs.items()):
            catalog[name] = {
                "display_name": agent.get("display_name"),
                "service": agent.get("service"),
                "proxy_behavior": agent.get("proxy_behavior"),
            }
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        catalog_error = f"{type(exc).__name__}: {exc}"

    section: dict[str, Any] = {
        "refreshed": bool(refresh),
        "catalog": catalog,
        "catalog_error": catalog_error,
        "results": None,
    }
    if not refresh:
        section["note"] = "no network requests were made; pass --refresh-health to probe agent endpoints"
        return section

    health = (status or {}).get("health") or {}
    if not health and agent_defs:
        # A missing/unreadable profile must not make --refresh-health useless:
        # endpoint and CLI checks are independent evidence about the machine.
        try:
            from .health import check_agents, proxy_skip

            skip = proxy_skip(proxy_url)
            if skip:
                health = {"ok": None, "skipped": skip, "proxy": proxy_url}
            else:
                health = check_agents(
                    agent_defs,
                    agent_names or list(agent_defs),
                    proxy_url=proxy_url,
                    timeout=timeout,
                    workers=workers,
                )
                items = health.get("agents") or []
                health["down_agents"] = [
                    item["name"] for item in items if item["status"] == "down"
                ]
                health["degraded_agents"] = [
                    item["name"] for item in items if item["status"] == "degraded"
                ]
                health["ok"] = all(item["status"] != "down" for item in items)
        except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
            health = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    agents = []
    for item in health.get("agents") or []:
        agents.append(
            {
                "name": item.get("name"),
                "service": item.get("service"),
                "status": item.get("status"),
                "reason": item.get("reason"),
                "route": item.get("route"),
                "summary": item.get("summary") or {},
            }
        )
    section["results"] = {
        "ok": health.get("ok"),
        "skipped": health.get("skipped"),
        "error": health.get("error"),
        "summary": health.get("summary") or {},
        "down_agents": health.get("down_agents") or [],
        "degraded_agents": health.get("degraded_agents") or [],
        "agents": agents,
    }
    return section


def _learn_section(out: Path, *, include_domains: bool) -> dict[str, Any]:
    learned_path = out / LEARNED_FILE
    dismissed_path = out / DISMISSED_FILE
    report = read_suggestions(learned_path)
    dismissed = load_dismissed(dismissed_path)
    if report is None:
        return {
            "path": display_path(str(learned_path)),
            "exists": False,
            "domains_included": include_domains,
            "candidate_count": 0,
            "covered_count": 0,
            "dismissed_count": len(dismissed),
            "service_counts": {},
            "candidates": [],
        }
    candidates = [
        item
        for item in (report.get("candidates") or [])
        if isinstance(item, dict) and item.get("domain") not in dismissed
    ]
    # Coverage is derived at read time from the effective catalog (curated
    # plus the adoption overlay): a host adopted since the last sample leaves
    # the active queue immediately instead of lingering until the next poll.
    catalog = merge_adopted_services(
        load_service_catalog(),
        load_adoptions(adopted_path_for_out(out)),
    )
    coverage_counts = annotate_candidates(candidates, catalog)
    active = [
        item
        for item in candidates
        if not item.get("covered") and not item.get("stale_evidence")
    ]
    service_counts: dict[str, int] = {}
    for item in active:
        for service in item.get("services") or []:
            key = str(service)
            service_counts[key] = service_counts.get(key, 0) + 1
    public_candidates = []
    if include_domains:
        for item in active:
            public_candidates.append(
                {
                    "domain": item.get("domain"),
                    "apex": item.get("apex"),
                    "services": item.get("services") or [],
                    "evidence": item.get("evidence") or [],
                    "processes": item.get("processes") or [],
                    "process_matches": item.get("process_matches") or [],
                    "count": item.get("count"),
                    "first_seen": item.get("first_seen"),
                    "last_seen": item.get("last_seen"),
                    "days_since_last_seen": item.get("days_since_last_seen"),
                }
            )
    return {
        "path": display_path(str(learned_path)),
        "exists": True,
        "generated_at": report.get("generated_at"),
        "configured": report.get("configured"),
        "available": report.get("available"),
        "reason": report.get("reason"),
        "domains_included": include_domains,
        "candidate_count": len(active),
        "covered_count": coverage_counts["covered"],
        "stale_count": coverage_counts.get("stale", 0),
        "dismissed_count": len(dismissed),
        "service_counts": dict(sorted(service_counts.items())),
        "summary": report.get("summary") or {},
        "candidates": public_candidates,
    }


def build_agent_context(
    profile_path: str | Path | None,
    *,
    out: str | Path | None = None,
    meta: str | Path | None = None,
    state_path: str | None = None,
    agents_path: str | None = None,
    agent_names: list[str] | None = None,
    proxy_url: str | None = None,
    refresh_health: bool = False,
    include_learned_domains: bool = False,
    profile_active: bool | None = None,
    timeout: float = 6.0,
    workers: int = 6,
) -> dict[str, Any]:
    """Build schema-v1 context; network only when ``refresh_health`` is true."""
    out_dir = paths.resolve_out(out)
    meta_path = paths.resolve_meta(meta)
    egress_policies = load_egress_policies(meta_path)
    status = None
    profile_error = None
    if profile_path:
        try:
            status = profile_status(
                profile_path,
                state_path=state_path,
                agents_path=defaults.resolve("agents", agents_path),
                agent_names=agent_names,
                proxy_url=proxy_url,
                check_agents_run=refresh_health,
                timeout=timeout,
                workers=workers,
                egress_policies=egress_policies,
            )
        except (OSError, ValueError, yaml.YAMLError) as exc:
            profile_error = f"{type(exc).__name__}: {exc}"

    profile: dict[str, Any] | None = None
    if status is not None:
        info = status.get("profile_info") or {}
        group_info: dict[str, Any] = {"services": {}, "generated_group_names": [], "available_egress_groups": []}
        try:
            group_info = _service_group_map(load_yaml(str(status.get("profile"))))
        except (OSError, ValueError, yaml.YAMLError) as exc:
            profile_error = f"service egress parse: {type(exc).__name__}: {exc}"
        dangerous = info.get("dangerous_exit_targets") or []
        direct_exit_findings = info.get("direct_exit_targets") or []
        risky_groups = {str(item.get("group")) for item in dangerous}
        direct_groups = {str(item.get("group")) for item in direct_exit_findings}
        services = group_info.get("services") or {}
        for service_name, entry in services.items():
            policy = egress_policy_for(egress_policies, str(service_name))
            entry["egress_policy"] = policy
            direct_targets = [entry.get("egress") or {}, *(entry.get("fallbacks") or [])]
            entry["auto_switch_risk"] = any(
                bool(target.get("auto_switch")) for target in direct_targets
            )
            reasons: list[str] = []
            if str(entry.get("group")) in risky_groups:
                reasons.append("auto-switch")
            if str(entry.get("group")) in direct_groups:
                reasons.append("direct")
            entry["egress_policy_reasons"] = reasons
            entry["egress_policy_violation"] = bool(reasons)
        profile = {
            "ok": status.get("ok"),
            "path": display_path(str(status.get("profile"))),
            "name": info.get("name"),
            "client": info.get("client"),
            "kind": info.get("kind"),
            "active": info.get("active") if info.get("active") is not None else profile_active,
            "managed": info.get("managed"),
            "mtime": info.get("mtime"),
            "counts": {
                "proxies": info.get("proxies"),
                "proxy_groups": info.get("proxy_groups"),
                "providers": info.get("providers"),
                "rules": info.get("rules"),
            },
            "ai_groups": info.get("ai_groups") or [],
            "target_hint": info.get("target_hint"),
            "services": services,
            "available_egress_groups": group_info.get("available_egress_groups") or [],
            "dangerous_exit_targets": dangerous,
            "direct_exit_targets": direct_exit_findings,
            "warnings": status.get("warnings") or [],
            "errors": status.get("errors") or [],
        }
    elif profile_path:
        profile = {"ok": False, "path": display_path(str(profile_path)), "error": profile_error}

    context: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "ai-rulec-agent-context",
        "generated_at": _now(),
        "ok": profile_error is None,
        "tool": {"name": "ai-rulec", "version": __version__},
        "redaction": {
            "level": "standard",
            "learned_domains_included": bool(include_learned_domains),
            "guarantees": [
                "home paths are folded to ~",
                "controller secrets are never emitted",
                "subscription URLs and concrete proxy-node names are never emitted",
                "full process paths are never emitted",
                "runtime probe URLs and backup paths are not emitted",
            ],
            "residual_data": [
                "profile file names and proxy group names",
                "service ownership, counts, warnings, and error text",
                "learned-candidate counts and service attribution",
            ],
        },
        "system": {
            "os": platform_module.system().lower(),
            "arch": platform_module.machine(),
            "python": platform_module.python_version(),
        },
        "profile": profile,
        "build": _build_section(out_dir, meta_path),
        "runtime": _runtime_section(status, meta_path=meta_path),
        "health": _health_section(
            status,
            agents_path=agents_path,
            agent_names=agent_names,
            proxy_url=proxy_url,
            refresh=refresh_health,
            timeout=timeout,
            workers=workers,
        ),
        "learn": _learn_section(out_dir, include_domains=include_learned_domains),
        "capabilities": {
            "read_only": [
                "ai-rulec agent-context --latest",
                "ai-rulec verify",
                "ai-rulec health --list",
                "ai-rulec health --json",
                "ai-rulec learn --json",
                "ai-rulec runtime-trends --json",
                "ai-rulec agent-plan validate PLAN --latest",
            ],
            "mutations": [
                "ai-rulec agent-plan execute PLAN --latest --dry-run",
                "ai-rulec agent-plan execute PLAN --latest --yes",
            ],
            "verified_apply": True,
            "auto_rollback": True,
            "runtime_trends": True,
            "agent_plan": True,
            "agent_plan_actions": ["apply", "doctor", "rollback", "adopt-learned"],
            "agent_plan_commands": [
                "ai-rulec agent-plan validate PLAN --latest",
                "ai-rulec agent-plan execute PLAN --latest --dry-run",
                "ai-rulec agent-plan execute PLAN --latest --yes",
            ],
            "agent_init": True,
            "agent_init_commands": [
                "ai-rulec agent-init --for claude-code",
                "ai-rulec agent-init --for codex",
                "ai-rulec agent-init --for gemini-cli",
                "ai-rulec agent-init --for generic",
            ],
        },
        "safety_rules": [
            "Use this context as evidence, not as proof of account safety or proxy correctness.",
            "Do not edit proxy profiles, rule providers, subscription files, backups, or ai-rulec state files directly.",
            "Propose changes as a validated ai-rulec-plan whenever possible; mutations must go through plan validation, backup, and verified runtime checks.",
            "Do not reference url-test, fallback, or load-balance groups as final service egress when that conflicts with the service's egress_policy; required forbids them, preferred warns, and optional explicitly permits automatic switching.",
            "Do not use DIRECT as a service egress when egress_policy.direct forbids it; direct=forbid is the conservative default because it bypasses the managed proxy path.",
            "Do not send this context, raw profiles, subscription content, controller secrets, node names, or learned traffic metadata to third-party services.",
            "Learned domains are user traffic metadata; they are hidden unless the operator explicitly passed --include-learned-domains.",
            "Use build.coverage_diff as the compact catalog-change summary; do not read the full coverage-diff.json artifact unless the operator explicitly approves detailed catalog-change data; removed entries may include adopted learned hosts.",
            "Catalog adoption is limited to the adopt-learned plan action: exact learner-observed hosts only, never invented domains or apex widening.",
            "ai-rulec cannot technically prevent a shell-capable local agent from bypassing it; this interface is the safer auditable standard path, not a sandbox.",
        ],
    }
    if profile_error and profile is not None and "error" not in profile:
        profile["parse_warning"] = profile_error
    if proxy_url:
        context = _replace_text(context, proxy_url, str(redact_url(proxy_url)))
        try:
            netloc = urlsplit(proxy_url).netloc
        except ValueError:
            netloc = ""
        if "@" in netloc:
            userinfo = netloc.rsplit("@", 1)[0]
            context = _replace_text(context, userinfo, "<redacted-proxy-userinfo>")
    return _redact_value(context)
