from __future__ import annotations

import copy
import os
from typing import Any

from .egress import (
    auto_switch_decision,
    direct_decision,
    egress_policies_from_meta,
    egress_policy_for,
)


BUILTIN_TARGETS = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE"}
AUTO_SWITCH_GROUP_TYPES = {"url-test", "fallback", "load-balance"}
AUTO_HINTS = ["自动选择", "Auto", "auto", "url-test", "自动", "自动切换"]
SELECT_HINTS = [
    "手动选择",
    "PROXY",
    "Proxy",
    "proxy",
    "节点选择",
    "Select",
    "GLOBAL",
    "Global",
]


def infer_target(data: dict[str, Any]) -> str | None:
    """Pick the profile's main egress group: url-test first, then selectors."""
    groups = [
        group
        for group in (data.get("proxy-groups") or [])
        if isinstance(group, dict) and group.get("name")
    ]
    names = [str(group["name"]) for group in groups]
    auto = {
        str(group["name"])
        for group in groups
        if str(group.get("type", "")).lower() in AUTO_SWITCH_GROUP_TYPES
    }
    for hint in AUTO_HINTS:
        if hint in names and hint in auto:
            return hint
    for hint in SELECT_HINTS:
        if hint in names:
            return hint
    if auto:
        return sorted(auto)[0]
    for name in names:
        lower = name.lower()
        if any(keyword in lower for keyword in ("select", "proxy", "选择", "节点")):
            return name
    return None


def _names(items: Any) -> set[str]:
    names: set[str] = set()
    for item in items or []:
        if isinstance(item, dict) and item.get("name"):
            names.add(str(item["name"]))
    return names


def _target_exists(target: str, proxies: set[str], groups: set[str]) -> bool:
    return target in BUILTIN_TARGETS or target in proxies or target in groups


def parse_target_map(items: list[str] | None) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in items or []:
        for entry in item.split(","):
            entry = entry.strip()
            if not entry:
                continue
            if "=" not in entry:
                raise ValueError(f"--map expects service=target, got {entry!r}")
            service, target = (part.strip() for part in entry.split("=", 1))
            if not service or not target:
                raise ValueError(f"--map expects service=target, got {entry!r}")
            key = service.lower()
            if key in mapping:
                raise ValueError(f"duplicate --map for service {service!r}")
            mapping[key] = target
    return mapping


def _is_generated_rule(rule: str, prefixes: set[str]) -> bool:
    parts = [part.strip() for part in rule.split(",")]
    if len(parts) != 3 or parts[0] != "RULE-SET":
        return False
    provider, target = parts[1], parts[2]
    services = {provider}
    if provider.endswith("-domain"):
        services.add(provider[:-7])
    return any(
        target == f"{prefix}-{service}"
        for prefix in prefixes
        for service in services
    )


def _meta_prefixes(meta: dict[str, Any]) -> set[str]:
    """Group prefixes declared by a generated meta file (AI, DEV, ...)."""
    return {
        prefix
        for _group, prefix in _meta_rule_service_groups(meta).values()
        if prefix
    }


def meta_prefixes(meta: dict[str, Any]) -> set[str]:
    """Public wrapper for generated group prefixes shared with agent-plan validation."""
    return _meta_prefixes(meta)


def _meta_rule_service_groups(meta: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Map service -> (generated group name, pack prefix) from meta rules.

    Deriving ownership from RULE-SET lines avoids guessing where a hyphenated
    pack prefix ends and cannot mistake a parent group for a service group.
    """
    group_names = {
        str(group.get("name"))
        for group in (meta.get("proxy-groups") or [])
        if isinstance(group, dict) and group.get("name")
    }
    result: dict[str, tuple[str, str]] = {}
    for rule in meta.get("rules") or []:
        parts = [part.strip() for part in str(rule).split(",")]
        if len(parts) != 3 or parts[0].upper() != "RULE-SET":
            continue
        provider, target = parts[1], parts[2]
        service = provider[:-7] if provider.endswith("-domain") else provider
        suffix = f"-{service}"
        if target in group_names and target.endswith(suffix) and len(target) > len(suffix):
            result.setdefault(service, (target, target[: -len(suffix)]))
    return result


def _service_from_generated_group(name: str) -> str | None:
    if "-" not in name:
        return None
    _prefix, service = name.split("-", 1)
    return service or None


def _auto_switch_exit_targets(
    service_groups: list[dict[str, Any]],
    base_groups: dict[str, dict[str, Any]],
    egress_policies: dict[str, Any] | None = None,
    group_services: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Direct references from generated groups to client-side auto-switching groups.

    The generated AI/DEV groups themselves are always ``select``.  The remaining
    risk is a direct reference: ``apply --map openai=自动选择`` (or a preserved
    re-apply) can point them at a subscription group that re-picks a node and
    changes the exit IP mid-session.  That target belongs to the client's base
    profile, so artifact-level ``verify`` cannot see it; the merge can.
    """
    findings: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for group in service_groups:
        group_name = str(group.get("name") or "")
        service = (group_services or {}).get(group_name) or _service_from_generated_group(group_name)
        policy = egress_policy_for(egress_policies, service)
        decision = auto_switch_decision(policy)
        if decision == "allow":
            continue
        for proxy in group.get("proxies") or []:
            target = str(proxy)
            target_group = base_groups.get(target)
            if not isinstance(target_group, dict):
                continue
            target_type = str(target_group.get("type", "")).lower()
            if target_type not in AUTO_SWITCH_GROUP_TYPES:
                continue
            key = (group_name, target)
            if key in seen:
                continue
            seen.add(key)
            finding = {
                "group": group_name,
                "target": target,
                "type": target_type,
                "service": service or "",
                "stability": str(policy.get("stability") or "required"),
                "enforcement": decision,
            }
            if policy.get("notes"):
                finding["notes"] = str(policy["notes"])
            findings.append(finding)
    return findings


def auto_switch_exit_warning(item: dict[str, str]) -> str:
    """Human warning shared by apply/watch/status for one risky egress hop."""
    stability = item.get("stability") or "required"
    requirement = (
        "requires a stable egress"
        if stability == "required"
        else "prefers a stable egress"
    )
    return (
        f"{item['group']} {requirement} but can route through {item['target']}, "
        f"a {item['type']} proxy-group: auto-switching can change the exit IP mid-session, "
        "breaking long-lived responses and tripping service risk control; "
        "map the service to a select group or pin a node instead"
    )


def _direct_exit_targets(
    service_groups: list[dict[str, Any]],
    egress_policies: dict[str, Any] | None = None,
    group_services: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Primary DIRECT hops in generated groups.

    Only the first proxy is the effective default egress.  The trailing DIRECT
    fallback that ai-rulec keeps inside every select group is an explicit escape
    hatch and is not a violation by itself.
    """
    findings: list[dict[str, str]] = []
    for group in service_groups:
        proxies = [str(item) for item in (group.get("proxies") or [])]
        if not proxies or proxies[0] != "DIRECT":
            continue
        group_name = str(group.get("name") or "")
        service = (group_services or {}).get(group_name) or _service_from_generated_group(group_name)
        policy = egress_policy_for(egress_policies, service)
        decision = direct_decision(policy)
        if decision == "allow":
            continue
        finding = {
            "group": group_name,
            "target": "DIRECT",
            "type": "direct",
            "service": service or "",
            "stability": str(policy.get("stability") or "required"),
            "direct": str(policy.get("direct") or "forbid"),
            "enforcement": decision,
        }
        if policy.get("notes"):
            finding["notes"] = str(policy["notes"])
        findings.append(finding)
    return findings


def direct_exit_warning(item: dict[str, str]) -> str:
    """Human warning for a generated service whose primary egress is DIRECT."""
    requirement = (
        "forbids direct egress"
        if item.get("enforcement") == "forbid"
        else "prefers a proxied egress"
    )
    return (
        f"{item['group']} {requirement} but its primary egress is DIRECT; "
        "direct routing bypasses the proxy path this catalog is meant to manage. "
        "Map the service to a select group, or set egress_policy.direct explicitly "
        "when direct access is intentional"
    )


def _profile_service_groups(
    data: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, str]]:
    """Reconstruct generated service groups in an already merged profile."""
    groups = [
        group
        for group in (data.get("proxy-groups") or [])
        if isinstance(group, dict) and group.get("name")
    ]
    by_name = {str(group["name"]): group for group in groups}
    service_groups: list[dict[str, Any]] = []
    group_services: dict[str, str] = {}
    seen: set[str] = set()
    for rule in data.get("rules") or []:
        parts = [part.strip() for part in str(rule).split(",")]
        if len(parts) != 3 or parts[0].upper() != "RULE-SET":
            continue
        provider, target = parts[1], parts[2]
        service = provider[:-7] if provider.endswith("-domain") else provider
        if (
            target in seen
            or target == service
            or not target.endswith(f"-{service}")
        ):
            continue
        group = by_name.get(target)
        if group is None:
            continue
        seen.add(target)
        group_services[target] = service
        service_groups.append(group)
    if not service_groups:
        for name, group in by_name.items():
            if name.startswith(("AI-", "DEV-")):
                service_groups.append(group)
    return service_groups, by_name, group_services


def find_profile_auto_switch_exit_targets(
    data: dict[str, Any],
    egress_policies: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Find generated groups that reference client-side auto-switching groups."""
    service_groups, by_name, group_services = _profile_service_groups(data)
    return _auto_switch_exit_targets(service_groups, by_name, egress_policies, group_services)


def find_profile_direct_exit_targets(
    data: dict[str, Any],
    egress_policies: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Find generated groups whose primary target is DIRECT."""
    service_groups, _by_name, group_services = _profile_service_groups(data)
    return _direct_exit_targets(service_groups, egress_policies, group_services)


def merge_profile(
    base: dict[str, Any],
    meta: dict[str, Any],
    *,
    target: str | None = None,
    mapping: dict[str, str] | None = None,
    providers_dir: str | None = None,
    output_dir: str | None = None,
    replace_existing: bool = False,
    preserve_existing_proxies: bool = True,
    rules_position: str = "before-match",
) -> tuple[dict[str, Any], dict[str, Any]]:
    if rules_position not in {"before-match", "top"}:
        raise ValueError("rules_position must be 'before-match' or 'top'")
    mapping = {key.lower(): value for key, value in (mapping or {}).items()}
    merged = copy.deepcopy(base)
    base_proxies = _names(merged.get("proxies"))
    base_groups = _names(merged.get("proxy-groups"))
    target_source = "explicit"
    if target is None:
        target = infer_target(merged) or "DIRECT"
        target_source = "inferred" if target != "DIRECT" else "fallback"
    if not _target_exists(target, base_proxies, base_groups):
        raise ValueError(
            f"target {target!r} is not a builtin, proxy, or proxy-group in the base config"
        )
    for service, service_target in mapping.items():
        if not _target_exists(service_target, base_proxies, base_groups):
            raise ValueError(
                f"mapping for {service!r} points to unknown target {service_target!r}"
            )
    for target_name in {target, *mapping.values()}:
        if any(
        target_name == prefix or target_name.startswith(f"{prefix}-")
        for prefix in _meta_prefixes(meta)
    ):
            raise ValueError(
                f"target {target_name!r} is reserved for ai-rulec groups"
            )

    meta_providers = meta.get("rule-providers") or {}
    if not isinstance(meta_providers, dict):
        raise ValueError("meta rule-providers must be a mapping")
    providers: dict[str, Any] = {}
    for name, provider in meta_providers.items():
        if not isinstance(provider, dict):
            raise ValueError(f"meta provider {name!r} must be a mapping")
        item = copy.deepcopy(provider)
        path = item.get("path")
        if path and not os.path.isabs(str(path)):
            if not providers_dir:
                raise ValueError(
                    f"provider {name!r} has a relative path; pass providers_dir"
                )
            target_path = os.path.join(
                providers_dir, os.path.basename(str(path))
            )
            target_path = os.path.relpath(
                target_path, output_dir or providers_dir
            )
            target_path = target_path.replace(os.sep, "/")
            if not target_path.startswith(".") and not os.path.isabs(target_path):
                target_path = "./" + target_path
            item["path"] = target_path
        providers[str(name)] = item

    base_providers = merged.get("rule-providers") or {}
    if not isinstance(base_providers, dict):
        raise ValueError("base rule-providers must be a mapping")
    collisions = sorted(set(providers) & set(base_providers))
    if collisions and not replace_existing:
        raise ValueError(f"rule-provider name collision: {', '.join(collisions)}")
    for name in collisions:
        old = base_providers[name]
        old_path = str(old.get("path", "")) if isinstance(old, dict) else ""
        if "AI-Rules" not in old_path:
            raise ValueError(
                f"provider {name!r} exists and is not ai-rulec-generated; "
                "refusing to replace it"
            )

    meta_groups = meta.get("proxy-groups") or []
    if not isinstance(meta_groups, list):
        raise ValueError("meta proxy-groups must be a list")
    group_entries = [
        group
        for group in (merged.get("proxy-groups") or [])
        if isinstance(group, dict)
    ]
    existing_groups = {
        str(group.get("name")): group
        for group in group_entries
        if group.get("name")
    }

    service_groups: list[dict[str, Any]] = []
    service_group_services: dict[str, str] = {}
    service_names: list[str] = []
    replaced_groups: list[str] = []
    service_prefix: dict[str, str] = {}
    meta_service_groups = _meta_rule_service_groups(meta)
    group_service_prefix = {
        group: (service, prefix)
        for service, (group, prefix) in meta_service_groups.items()
    }
    for group in meta_groups:
        if not isinstance(group, dict):
            raise ValueError("meta proxy-group entries must be mappings")
        name = str(group.get("name", ""))
        parsed = group_service_prefix.get(name)
        if parsed is None:
            continue
        service, prefix = parsed
        service_names.append(service)
        service_group_services[name] = service
        service_prefix[service] = prefix
        existing = existing_groups.get(name)
        if existing is not None:
            if not replace_existing:
                raise ValueError(f"proxy-group name collision: {name}")
            if existing.get("type") != "select":
                raise ValueError(
                    f"proxy-group {name!r} exists but is not a select group"
                )
            replaced_groups.append(name)
            old_proxies = [
                str(proxy)
                for proxy in (existing.get("proxies") or [])
                if isinstance(proxy, str)
            ]
            if service not in mapping and preserve_existing_proxies:
                if old_proxies in (["DIRECT"], []) and target != "DIRECT":
                    # Older ai-rulec runs defaulted to DIRECT; without this
                    # migration a re-apply would keep AI traffic on the
                    # blocked direct route forever.
                    proxies = [target, "DIRECT"]
                else:
                    proxies = old_proxies or [target, "DIRECT"]
            else:
                proxies = [mapping.get(service, target)]
                if "DIRECT" not in proxies:
                    proxies.append("DIRECT")
        else:
            proxies = [mapping.get(service, target)]
            if "DIRECT" not in proxies:
                proxies.append("DIRECT")
        service_groups.append(
            {"name": name, "type": "select", "proxies": proxies}
        )

    if not service_groups:
        raise ValueError("meta config has no <PREFIX>-<service> proxy-groups")
    unknown_mappings = sorted(set(mapping) - set(service_names))
    if unknown_mappings:
        raise ValueError(
            f"mapping targets unknown services: {', '.join(unknown_mappings)}"
        )

    prefixes: dict[str, list[str]] = {}
    for group in service_groups:
        name = str(group["name"])
        service = service_group_services.get(name, "")
        prefix = service_prefix.get(service, name.split("-", 1)[0])
        prefixes.setdefault(prefix, []).append(name)
    parents: list[dict[str, Any]] = []
    for prefix, children in prefixes.items():
        parents.append(
            {
                "name": prefix,
                "type": "select",
                "proxies": children + ["DIRECT"],
            }
        )
        existing_parent = existing_groups.get(prefix)
        if existing_parent is not None:
            if not replace_existing:
                raise ValueError(f"proxy-group name collision: {prefix}")
            if existing_parent.get("type") != "select":
                raise ValueError(
                    f"proxy-group {prefix!r} exists but is not a select group"
                )
            replaced_groups.append(prefix)

    meta_rules = [
        str(rule)
        for rule in (meta.get("rules") or [])
        if not str(rule).upper().startswith("MATCH,")
    ]
    base_rules = [str(rule) for rule in (merged.get("rules") or [])]
    removed_rules: list[str] = []
    prefix_set = set(prefixes)
    if replace_existing:
        removed_rules = [
            rule for rule in base_rules if _is_generated_rule(rule, prefix_set)
        ]
        base_rules = [
            rule for rule in base_rules if not _is_generated_rule(rule, prefix_set)
        ]
    match_index = next(
        (
            index
            for index, rule in enumerate(base_rules)
            if rule.upper().startswith("MATCH,")
        ),
        None,
    )
    if match_index is None:
        base_rules.append("MATCH,DIRECT")
        match_index = len(base_rules) - 1

    if rules_position == "top":
        combined = meta_rules + base_rules
    else:
        combined = base_rules[:match_index] + meta_rules + base_rules[match_index:]
    rules: list[str] = []
    seen: set[str] = set()
    for rule in combined:
        if rule not in seen:
            seen.add(rule)
            rules.append(rule)

    new_groups = {str(group["name"]): group for group in service_groups}
    for parent in parents:
        new_groups[str(parent["name"])] = parent
    existing_group_names = set(existing_groups)
    merged_groups: list[Any] = []
    for group in merged.get("proxy-groups") or []:
        if not isinstance(group, dict):
            merged_groups.append(group)
            continue
        name = str(group.get("name", ""))
        merged_groups.append(new_groups.get(name, group))
    for group in service_groups + parents:
        if str(group["name"]) not in existing_group_names:
            merged_groups.append(group)

    merged.setdefault("mode", "rule")
    merged["rule-providers"] = {**base_providers, **providers}
    merged["proxy-groups"] = merged_groups
    merged["rules"] = rules

    provider_replaced = len(collisions)
    dangerous_targets = _auto_switch_exit_targets(
        service_groups,
        existing_groups,
        egress_policies_from_meta(meta, strict=True),
        service_group_services,
    )
    direct_targets = _direct_exit_targets(
        service_groups,
        egress_policies_from_meta(meta, strict=True),
        service_group_services,
    )
    warnings = [auto_switch_exit_warning(item) for item in dangerous_targets]
    warnings.extend(direct_exit_warning(item) for item in direct_targets)
    report = {
        "target": target,
        "target_source": target_source,
        "mapping": mapping,
        "providers_added": len(providers) - provider_replaced,
        "providers_replaced": provider_replaced,
        "groups_added": len(
            [
                group
                for group in service_groups + parents
                if str(group["name"]) not in existing_group_names
            ]
        ),
        "groups_replaced": len(set(replaced_groups)),
        "rules_added": len(meta_rules),
        "rules_removed": len(removed_rules),
        "rules_total": len(rules),
        "rules_position": rules_position,
        "services": service_names,
        "dangerous_exit_targets": dangerous_targets,
        "direct_exit_targets": direct_targets,
        "warnings": warnings,
    }
    return merged, report
