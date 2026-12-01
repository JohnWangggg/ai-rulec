"""Validated execution boundary for machine-generated ai-rulec plans.

v1 is intentionally narrow: one action per plan, no embedded commands, no raw
backup paths, no concrete proxy-node references, and safe egress validation
before any mutation is attempted.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from . import paths
from .agent_context import display_path, redact_agent_value
from .egress import (
    auto_switch_decision,
    egress_policies_from_meta,
    egress_policy_for,
    strongest_auto_switch_decision,
)
from .merge import AUTO_SWITCH_GROUP_TYPES, infer_target, meta_prefixes
from .profile import (
    apply_profile,
    doctor_profile,
    load_yaml,
    reload_core_for_profile,
    restore_profile,
)
from .runtime_check import (
    append_history,
    capture_sample,
    compare_samples,
    history_path_for_meta,
    redact_url,
    resolve_checks,
    runtime_now,
)
from .health import proxy_url_from_config

PLAN_SCHEMA_VERSION = 1
PLAN_KIND = "ai-rulec-plan"
PLAN_TOP_FIELDS = {"schema_version", "kind", "summary", "actions"}
ACTION_FIELDS = {
    "apply": {"type", "mapping", "target", "verify_runtime", "auto_rollback"},
    "doctor": {"type", "fix"},
    "rollback": {"type", "restore_rules"},
}
SHELLISH_TOKENS = ("`", "$(", "${", "\n", "\r", "\x00", "&&", "||", ";", "|", "<", ">")


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def load_plan(path: str | Path) -> dict[str, Any]:
    try:
        data = json.loads(
            Path(path).expanduser().read_text(encoding="utf-8"),
            object_pairs_hook=_object_without_duplicates,
        )
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot load plan JSON: {type(exc).__name__}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("plan root must be a JSON object")
    return data


def _meta_services(meta: dict[str, Any]) -> set[str]:
    services: set[str] = set()
    for rule in meta.get("rules") or []:
        parts = [part.strip() for part in str(rule).split(",")]
        if len(parts) != 3 or parts[0].upper() != "RULE-SET":
            continue
        provider = parts[1]
        services.add(provider[:-7] if provider.endswith("-domain") else provider)
    return services


def _meta_service_groups(meta: dict[str, Any]) -> dict[str, str]:
    """Expected generated group name for each service in the build meta.

    This mirrors merge_profile's ``<PREFIX>-<service>`` naming.  It is more
    reliable than inferring ownership from already-written RULE-SET lines,
    especially before the first apply has inserted those rules.
    """
    group_names = {
        str(group.get("name"))
        for group in (meta.get("proxy-groups") or [])
        if isinstance(group, dict) and group.get("name")
    }
    result: dict[str, str] = {}
    for rule in meta.get("rules") or []:
        parts = [part.strip() for part in str(rule).split(",")]
        if len(parts) != 3 or parts[0].upper() != "RULE-SET":
            continue
        provider, target = parts[1], parts[2]
        service = provider[:-7] if provider.endswith("-domain") else provider
        # RULE-SET ownership is exact, so hyphenated prefixes/service names do
        # not need ambiguous splitting and a parent group cannot be mistaken
        # for a service group.
        if target in group_names and target.endswith(f"-{service}"):
            result.setdefault(service, target)
    return result


def _target_affected_services(
    profile_data: dict[str, Any],
    meta: dict[str, Any],
    services: set[str],
    mapped_services: set[str],
) -> list[str]:
    """Services whose egress would actually be set from the fallback target.

    agent-plan applies with ``preserve_existing_proxies=True``.  An existing
    generated service group therefore keeps its current non-DIRECT choice even
    when it is absent from the plan mapping.  Only missing generated groups —
    or legacy empty/DIRECT-only groups migrated by merge_profile — inherit the
    explicit or inferred fallback target.
    """
    profile_groups = {
        str(group.get("name")): group
        for group in (profile_data.get("proxy-groups") or [])
        if isinstance(group, dict) and group.get("name")
    }
    meta_groups = _meta_service_groups(meta)
    affected: list[str] = []
    for service in sorted(services - set(mapped_services)):
        group_name = meta_groups.get(service)
        group = profile_groups.get(group_name or "")
        if not isinstance(group, dict):
            affected.append(service)
            continue
        old_proxies = [
            str(proxy)
            for proxy in (group.get("proxies") or [])
            if isinstance(proxy, str)
        ]
        if old_proxies in (["DIRECT"], []):
            affected.append(service)
    return affected


def _existing_auto_switch_warnings(
    profile_data: dict[str, Any],
    meta: dict[str, Any],
    services: set[str],
    mapped_services: set[str],
    egress_policies: dict[str, Any] | None,
) -> list[str]:
    """Warn about pre-existing risky egresses that a partial plan preserves.

    They are not hard validation failures because the plan did not introduce
    them; blocking every unrelated local change until the whole profile is
    clean would make agent-plan unusable.  They still belong in the report so
    the agent cannot mistake "this plan is valid" for "the profile has no
    egress-policy violations".
    """
    profile_groups = {
        str(group.get("name")): group
        for group in (profile_data.get("proxy-groups") or [])
        if isinstance(group, dict) and group.get("name")
    }
    meta_groups = _meta_service_groups(meta)
    warnings: list[str] = []
    for service in sorted(services - set(mapped_services)):
        group_name = meta_groups.get(service)
        group = profile_groups.get(group_name or "")
        if not isinstance(group, dict):
            continue
        seen: set[str] = set()
        for proxy in group.get("proxies") or []:
            if not isinstance(proxy, str) or proxy in seen:
                continue
            seen.add(proxy)
            target_group = profile_groups.get(proxy)
            if not isinstance(target_group, dict):
                continue
            target_type = str(target_group.get("type") or "unknown").lower()
            if target_type not in AUTO_SWITCH_GROUP_TYPES:
                continue
            policy = egress_policy_for(egress_policies, service)
            if auto_switch_decision(policy) == "allow":
                continue
            warnings.append(
                f"existing generated group {group_name!r} preserves {proxy!r}, "
                f"a {target_type} egress for {service} stability={policy.get('stability')}; "
                "this plan does not change that service"
            )
    return warnings


def _group_info(data: dict[str, Any]) -> tuple[dict[str, str], set[str], set[str]]:
    groups: dict[str, str] = {}
    generated: set[str] = set()
    for group in data.get("proxy-groups") or []:
        if not isinstance(group, dict) or not group.get("name"):
            continue
        name = str(group["name"])
        groups[name] = str(group.get("type") or "unknown").lower()
    for rule in data.get("rules") or []:
        parts = [part.strip() for part in str(rule).split(",")]
        if len(parts) != 3 or parts[0].upper() != "RULE-SET":
            continue
        provider, target = parts[1], parts[2]
        service = provider[:-7] if provider.endswith("-domain") else provider
        if target != service and target.endswith(f"-{service}"):
            generated.add(target)
            prefix = target[: -len(service) - 1] if len(target) > len(service) else ""
            if prefix:
                generated.add(prefix)
    proxies = {
        str(item.get("name"))
        for item in data.get("proxies") or []
        if isinstance(item, dict) and item.get("name")
    }
    return groups, generated, proxies


def _shellish(value: str) -> str | None:
    for token in SHELLISH_TOKENS:
        if token in value:
            return repr(token)
    return None


_URL_CREDENTIAL_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@"
)
_SENSITIVE_MESSAGE_KEYS = {"error", "errors", "reason", "history_error", "validation_errors"}


def _agent_safe_text(value: object, *, limit: int = 240) -> str:
    """Compact an internal error for agent-facing JSON without raw multiline data.

    PyYAML and validator errors can quote the offending line.  Profiles may
    contain node names or secrets, so agent-plan never copies multiline parser
    or validator output into stdout.
    """
    text = str(value)
    if "mihomo validation failed" in text:
        return "mihomo validation failed (validator output redacted)"
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    first = _URL_CREDENTIAL_RE.sub(r"\1<redacted>@", first)
    if len(first) > limit:
        return first[: limit - 1] + "…"
    return first


def _agent_exception_message(exc: BaseException) -> str:
    if isinstance(exc, yaml.YAMLError):
        mark = getattr(exc, "problem_mark", None)
        if mark is not None:
            return (
                f"{type(exc).__name__}: invalid YAML at line {mark.line + 1}, "
                f"column {mark.column + 1} (source excerpt redacted)"
            )
        return f"{type(exc).__name__}: invalid YAML (source excerpt redacted)"
    return f"{type(exc).__name__}: {_agent_safe_text(exc)}"


def _sanitize_agent_payload(value: Any, *, key: str | None = None) -> Any:
    """Recursively compact fields that may originate in parser/runtime errors."""
    if isinstance(value, dict):
        return {item_key: _sanitize_agent_payload(item, key=item_key) for item_key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_agent_payload(item, key=key) for item in value]
    if isinstance(value, str) and key in _SENSITIVE_MESSAGE_KEYS:
        return _agent_safe_text(value)
    return value


def _validate_egress(
    target: str,
    *,
    groups: dict[str, str],
    reserved_prefixes: set[str],
    proxies: set[str],
    label: str,
    errors: list[str],
    warnings: list[str],
    egress_policies: dict[str, Any] | None = None,
    service: str | None = None,
    policy_override: dict[str, Any] | None = None,
    subject: str | None = None,
) -> None:
    shell = _shellish(target)
    if shell:
        errors.append(f"{label}: egress target contains shell-like/control token {shell}")
        return
    if target == "DIRECT":
        return
    if any(target == prefix or target.startswith(f"{prefix}-") for prefix in reserved_prefixes):
        errors.append(f"{label}: {target!r} is reserved for ai-rulec-generated groups")
        return
    if target in groups:
        group_type = groups[target]
        if group_type in AUTO_SWITCH_GROUP_TYPES:
            policy = policy_override or egress_policy_for(egress_policies, service)
            decision = auto_switch_decision(policy)
            affected = subject or service or "the default service"
            message = (
                f"{label}: {target!r} is a {group_type} group; mid-session exit-IP changes "
                f"conflict with {affected} stability={policy.get('stability')}"
            )
            if decision == "forbid":
                errors.append(message)
            elif decision == "warn":
                warnings.append(message)
        elif group_type != "select":
            errors.append(f"{label}: {target!r} is a {group_type} group, not a select egress group")
        return
    if target in proxies:
        errors.append(
            f"{label}: concrete proxy-node egress is not allowed in agent-plan v1; use a select group"
        )
        return
    errors.append(f"{label}: egress group {target!r} does not exist in the target profile")


def _bad_action_type(value: Any) -> bool:
    return not isinstance(value, str) or not value.strip()


def validate_plan(
    plan: dict[str, Any],
    *,
    profile_path: str | Path,
    meta_path: str | Path,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Validate one plan against the live profile and current build meta."""
    errors: list[str] = []
    warnings: list[str] = []
    profile_file = Path(profile_path).expanduser()
    meta_file = Path(meta_path).expanduser()

    unknown_top = sorted(set(plan) - PLAN_TOP_FIELDS)
    if unknown_top:
        errors.append(f"unknown top-level field(s): {', '.join(unknown_top)}")
    schema_version = plan.get("schema_version")
    if (
        not isinstance(schema_version, int)
        or isinstance(schema_version, bool)
        or schema_version != PLAN_SCHEMA_VERSION
    ):
        errors.append("schema_version must be integer 1")
    if plan.get("kind") != PLAN_KIND:
        errors.append(f"kind must be {PLAN_KIND!r}")
    summary = plan.get("summary", "")
    if not isinstance(summary, str):
        errors.append("summary must be a string")
    elif len(summary) > 500:
        errors.append("summary must be at most 500 characters")
    elif any(ord(ch) < 32 and ch not in "\t" for ch in summary):
        errors.append("summary must not contain control characters")

    actions = plan.get("actions")
    if not isinstance(actions, list) or not actions:
        errors.append("actions must be a non-empty list")
        actions = []
    if len(actions) != 1:
        errors.append("agent-plan v1 accepts exactly one action per plan")

    try:
        profile_data = load_yaml(profile_file)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        profile_data = {}
        errors.append(f"cannot read profile: {_agent_exception_message(exc)}")
    meta_error = None
    try:
        meta = load_yaml(meta_file)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        meta = {}
        meta_error = f"cannot read build meta: {_agent_exception_message(exc)}"

    groups, generated_groups, proxy_names = _group_info(profile_data)
    services = _meta_services(meta)
    reserved_prefixes = meta_prefixes(meta)
    try:
        egress_policies = egress_policies_from_meta(meta, strict=True)
    except ValueError as exc:
        egress_policies = {}
        errors.append(f"invalid service egress policy metadata: {_agent_safe_text(exc)}")
    normalized: dict[str, Any] | None = None
    action_type = None

    if actions and isinstance(actions[0], dict):
        raw_action = actions[0]
        action_type = raw_action.get("type")
        if _bad_action_type(action_type):
            errors.append("action type must be a non-empty string")
        elif action_type not in ACTION_FIELDS:
            errors.append(f"unknown action type: {action_type!r}")
        else:
            if action_type == "apply" and meta_error:
                errors.append(meta_error)
            unknown_action = sorted(set(raw_action) - ACTION_FIELDS[action_type])
            if unknown_action:
                errors.append(
                    f"unknown field(s) for {action_type} action: {', '.join(unknown_action)}"
                )
            normalized = {"type": action_type}

            if action_type == "apply":
                mapping = raw_action.get("mapping", {})
                target = raw_action.get("target")
                if mapping is None:
                    mapping = {}
                if not isinstance(mapping, dict):
                    errors.append("apply.mapping must be an object of service=egress-group")
                    mapping = {}
                normalized_mapping: dict[str, str] = {}
                for raw_service, raw_target in mapping.items():
                    if not isinstance(raw_service, str) or not isinstance(raw_target, str):
                        errors.append("apply.mapping keys and values must be strings")
                        continue
                    service = raw_service.strip().lower()
                    egress = raw_target.strip()
                    if not service or not egress:
                        errors.append("apply.mapping service and egress values must be non-empty")
                        continue
                    if service != raw_service.strip():
                        errors.append(f"service {raw_service!r} must be lowercase")
                    if _shellish(service):
                        errors.append(f"service {service!r} contains shell-like/control characters")
                    elif services and service not in services:
                        errors.append(f"service {service!r} is not present in the current build meta")
                    if service in normalized_mapping:
                        errors.append(f"duplicate mapping for service {service!r}")
                    normalized_mapping[service] = egress
                    _validate_egress(
                        egress,
                        groups=groups,
                        reserved_prefixes=reserved_prefixes,
                        proxies=proxy_names,
                        label=f"mapping.{service}",
                        errors=errors,
                        warnings=warnings,
                        egress_policies=egress_policies,
                        service=service,
                    )
                warnings.extend(
                    _existing_auto_switch_warnings(
                        profile_data,
                        meta,
                        services,
                        set(normalized_mapping),
                        egress_policies,
                    )
                )
                if target is not None:
                    if not isinstance(target, str) or not target.strip():
                        errors.append("apply.target must be a non-empty string")
                    else:
                        target = target.strip()
                        target_services = (
                            _target_affected_services(
                                profile_data, meta, services, set(normalized_mapping)
                            )
                            if services
                            else []
                        )
                        target_decision = (
                            strongest_auto_switch_decision(egress_policies, target_services)
                            if target_services
                            else "allow"
                        )
                        target_stability = {
                            "forbid": "required",
                            "warn": "preferred",
                            "allow": "optional",
                        }[target_decision]
                        _validate_egress(
                            target,
                            groups=groups,
                            reserved_prefixes=reserved_prefixes,
                            proxies=proxy_names,
                            label="target",
                            errors=errors,
                            warnings=warnings,
                            policy_override={"stability": target_stability},
                            subject="unmapped services",
                        )
                if not normalized_mapping and not target:
                    errors.append("apply requires at least one mapping or an explicit target")
                if target is None and profile_data:
                    inferred = infer_target(profile_data)
                    if inferred and groups.get(inferred) in AUTO_SWITCH_GROUP_TYPES:
                        unmapped = (
                            _target_affected_services(
                                profile_data, meta, services, set(normalized_mapping)
                            )
                            if services
                            else []
                        )
                        decision = (
                            strongest_auto_switch_decision(egress_policies, unmapped)
                            if unmapped
                            else "allow"
                        )
                        if not normalized_mapping:
                            message = (
                                f"apply without target would infer auto-switch group {inferred!r}; "
                                f"strongest affected service policy is {decision}"
                            )
                        elif unmapped:
                            message = (
                                f"unmapped services would inherit auto-switch egress {inferred!r}: "
                                f"{', '.join(unmapped)}; strongest affected service policy is {decision}"
                            )
                        else:
                            message = ""
                        if message and decision == "forbid":
                            errors.append(message + "; pass an explicit safe target or map affected services")
                        elif message and decision == "warn":
                            warnings.append(message)
                verify_runtime = raw_action.get("verify_runtime", True)
                if not isinstance(verify_runtime, bool):
                    errors.append("apply.verify_runtime must be boolean")
                    verify_runtime = True
                elif verify_runtime is not True:
                    errors.append("apply.verify_runtime must be true in agent-plan v1")
                auto_rollback = raw_action.get("auto_rollback", True)
                if not isinstance(auto_rollback, bool):
                    errors.append("apply.auto_rollback must be boolean")
                    auto_rollback = True
                normalized["verify_runtime"] = verify_runtime
                normalized["auto_rollback"] = auto_rollback
                normalized["mapping"] = normalized_mapping
                normalized["target"] = target

            elif action_type == "doctor":
                fix = raw_action.get("fix", True)
                if not isinstance(fix, bool):
                    errors.append("doctor.fix must be boolean")
                    fix = True
                normalized["fix"] = fix
                if not fix:
                    warnings.append("doctor with fix=false is read-only and changes nothing")

            elif action_type == "rollback":
                restore_rules = raw_action.get("restore_rules", True)
                if not isinstance(restore_rules, bool):
                    errors.append("rollback.restore_rules must be boolean")
                    restore_rules = True
                normalized["restore_rules"] = restore_rules
    elif actions:
        errors.append("each action must be an object")

    if normalized is not None and errors:
        normalized = None
    report = {
        "schema_version": 1,
        "kind": "ai-rulec-plan-validation",
        "checked_at": _now(),
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "plan": {
            "summary": summary,
            "actions": len(actions),
            "action_type": action_type,
        },
        "profile": {
            "path": display_path(str(profile_file)),
            "name": profile_file.stem,
            "egress_groups": len(groups),
            "generated_groups": len(generated_groups),
        },
        "build_meta": {
            "path": display_path(str(meta_file)),
            "services": sorted(services),
            "egress_policies": {
                service: egress_policy_for(egress_policies, service)
                for service in sorted(services)
            },
        },
    }
    return redact_agent_value(_sanitize_agent_payload(report)), normalized


def _runtime_summary(verification: dict[str, Any] | None) -> dict[str, Any] | None:
    if not verification:
        return None
    regressions = verification.get("regressions") or []
    improvements = verification.get("improvements") or []
    before = (verification.get("before") or {}).get("summary") or {}
    after = (verification.get("after") or {}).get("summary") or {}
    rollback = verification.get("auto_rollback") or {}
    return {
        "status": verification.get("status"),
        "regressions": {
            "count": len(regressions),
            "ids": [str(item.get("id")) for item in regressions if item.get("id")],
        },
        "improvements": {
            "count": len(improvements),
            "ids": [str(item.get("id")) for item in improvements if item.get("id")],
        },
        "changed": len(verification.get("changed") or []),
        "before_checks": {"ok": before.get("ok"), "total": before.get("total")},
        "after_checks": {"ok": after.get("ok"), "total": after.get("total")},
        "limitations_count": len(verification.get("limitations") or []),
        "auto_rollback": "restored" if rollback.get("ok") else "failed" if rollback else None,
    }


def _require_mihomo_validator() -> None:
    """agent-plan apply is stricter than manual apply: never mutate unvalidated."""
    binary, hint = paths.mihomo_binary()
    if not binary:
        raise ValueError(
            "mihomo validation is required before agent-plan apply can mutate a profile; "
            + (hint or "mihomo binary not found")
        )


def _apply_action(
    action: dict[str, Any],
    *,
    profile_path: str,
    meta_path: Path,
    dry_run: bool,
    plan_summary: str = "",
) -> dict[str, Any]:
    verify_runtime = bool(action.get("verify_runtime", True)) and not dry_run
    auto_rollback = bool(action.get("auto_rollback", True))
    if not dry_run:
        _require_mihomo_validator()
    before = None
    proxy_url = None
    checks = None
    if verify_runtime:
        profile_data = load_yaml(profile_path)
        proxy_url = proxy_url_from_config(profile_data)
        checks = resolve_checks(None)
        before = capture_sample(proxy_url=proxy_url, checks=checks, timeout=2.0)

    report = apply_profile(
        profile_path,
        str(meta_path),
        target=action.get("target"),
        mapping=action.get("mapping") or {},
        preserve_existing_proxies=True,
        backup=True,
        copy_rules=True,
        repair_cache=True,
        dry_run=dry_run,
    )
    result: dict[str, Any] = {
        "mutation": {
            "groups_added": report.get("groups_added"),
            "groups_replaced": report.get("groups_replaced"),
            "rules_added": report.get("rules_added"),
            "rules_removed": report.get("rules_removed"),
            "providers_added": report.get("providers_added"),
            "providers_replaced": report.get("providers_replaced"),
        },
        "backup_created": bool((report.get("backup") or {}).get("profile")),
        "warnings": report.get("warnings") or [],
    }
    if dry_run:
        result["runtime"] = {"status": "skipped", "reason": "dry-run does not change the runtime"}
        return result

    core_reload = reload_core_for_profile(report["output"])
    result["core_reload"] = {
        "reloaded": bool(core_reload.get("reloaded")),
        "reason": core_reload.get("reason"),
    }
    if not verify_runtime:
        result["runtime"] = {"status": "skipped", "reason": "verify_runtime disabled"}
        return result

    time.sleep(1.0)
    after = capture_sample(proxy_url=proxy_url, checks=checks, timeout=2.0)
    verification = compare_samples(before or {}, after)
    verification.update({"before": before, "after": after})
    limitations: list[str] = []
    if not core_reload.get("reloaded"):
        limitations.append(
            f"core was not reloaded ({core_reload.get('reason') or 'reason unavailable'}); after sample may not exercise the new rules"
        )
    if limitations:
        verification["limitations"] = limitations
        if verification.get("status") == "ok":
            verification["status"] = "warning"
            verification["ok"] = True

    if auto_rollback and verification.get("regressions"):
        backup = report.get("backup") or {}
        try:
            restore_report = restore_profile(
                report["profile"],
                backup_path=backup.get("profile"),
                rules_backup=backup.get("rules"),
                restore_rules=bool(backup.get("rules")),
            )
            rollback_reload = reload_core_for_profile(report["output"])
            after_rollback = capture_sample(proxy_url=proxy_url, checks=checks, timeout=2.0)
            verification["auto_rollback"] = {
                "ok": True,
                "core_reload": rollback_reload,
                "after_rollback": after_rollback,
                "restored": bool(restore_report.get("ok")),
            }
        except (ValueError, OSError) as exc:
            verification["auto_rollback"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    history = history_path_for_meta(meta_path)
    record = {
        "type": "verified-apply",
        "checked_at": runtime_now(),
        "profile": report.get("profile"),
        "output": report.get("output"),
        "proxy": redact_url(proxy_url) if proxy_url else "direct",
        "status": verification.get("status"),
        "apply": result["mutation"],
        "backup": report.get("backup") or {},
        "regressions": verification.get("regressions") or [],
        "improvements": verification.get("improvements") or [],
        "changed": verification.get("changed") or [],
        "before": before,
        "after": after,
        "source": "agent-plan",
        "plan": {
            "summary": plan_summary,
            "action": "apply",
            "mapping": action.get("mapping") or {},
            "target": action.get("target"),
        },
    }
    if verification.get("limitations"):
        record["limitations"] = verification["limitations"]
    if verification.get("auto_rollback"):
        record["auto_rollback"] = verification["auto_rollback"]
    try:
        append_history(history, record)
    except OSError as exc:
        result["history_error"] = f"{type(exc).__name__}: {exc}"
    result["runtime"] = _runtime_summary(verification)
    result["runtime_failed"] = verification.get("status") == "fail"
    return result


def _append_plan_audit(
    meta_path: Path,
    *,
    profile_path: str | Path,
    plan: dict[str, Any],
    action: dict[str, Any],
    mode: str,
    ok: bool,
    action_result: dict[str, Any] | None = None,
    error: str | None = None,
) -> str | None:
    """Append an attribution record for every agent-plan execute invocation."""
    record: dict[str, Any] = {
        "type": "agent-plan",
        "checked_at": runtime_now(),
        "mode": mode,
        "ok": ok,
        "profile": str(Path(profile_path).expanduser().resolve()),
        "plan": {
            "summary": plan.get("summary") if isinstance(plan.get("summary"), str) else "",
            "action": action.get("type"),
        },
    }
    if action.get("type") == "apply":
        record["plan"]["mapping"] = action.get("mapping") or {}
        record["plan"]["target"] = action.get("target")
    elif action.get("type") == "doctor":
        record["plan"]["fix"] = bool(action.get("fix", True))
    elif action.get("type") == "rollback":
        record["plan"]["restore_rules"] = bool(action.get("restore_rules", True))
    if action_result is not None:
        record["result"] = action_result
    if error:
        record["error"] = error
    try:
        append_history(paths.agent_plan_history_for_meta(meta_path), record)
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def execute_plan(
    plan: dict[str, Any],
    *,
    profile_path: str | Path,
    meta_path: str | Path | None = None,
    yes: bool = False,
) -> dict[str, Any]:
    """Validate and execute one plan; without ``yes`` it is always a dry-run."""
    meta_file = paths.resolve_meta(meta_path)
    validation, action = validate_plan(plan, profile_path=profile_path, meta_path=meta_file)
    dry_run = not yes
    result: dict[str, Any] = {
        "schema_version": 1,
        "kind": "ai-rulec-plan-execution",
        "checked_at": _now(),
        "valid": validation.get("valid"),
        "mode": "execute" if yes else "dry-run",
        "yes_required": not yes,
        "ok": False,
        "validation": {
            "errors": validation.get("errors") or [],
            "warnings": validation.get("warnings") or [],
        },
        "profile": {"path": display_path(str(profile_path)), "name": Path(profile_path).stem},
    }
    if action is None:
        result["error"] = "plan validation failed"
        raw_type = None
        raw_actions = plan.get("actions")
        if isinstance(raw_actions, list) and raw_actions and isinstance(raw_actions[0], dict):
            candidate = raw_actions[0].get("type")
            raw_type = candidate if isinstance(candidate, str) else None
        audit_error = _append_plan_audit(
            meta_file,
            profile_path=profile_path,
            plan=plan,
            action={"type": raw_type or "invalid"},
            mode=result["mode"],
            ok=False,
            action_result={"validation_errors": validation.get("errors") or []},
            error=result["error"],
        )
        if audit_error:
            result["history_error"] = audit_error
        return redact_agent_value(_sanitize_agent_payload(result))

    action_type = action["type"]
    result["action"] = {"type": action_type}
    try:
        if action_type == "apply":
            action_result = _apply_action(
                action,
                profile_path=str(profile_path),
                meta_path=meta_file,
                dry_run=dry_run,
                plan_summary=plan.get("summary") if isinstance(plan.get("summary"), str) else "",
            )
            result["action"].update(
                {
                    "mapping": action.get("mapping") or {},
                    "target": action.get("target"),
                }
            )
        elif action_type == "doctor":
            report = doctor_profile(
                profile_path,
                fix=bool(action.get("fix", True)),
                dry_run=dry_run,
            )
            summary = ((report.get("cache") or {}).get("summary") or {})
            action_result = {
                "ok": report.get("ok"),
                "cache": {
                    "ok": (report.get("cache") or {}).get("ok"),
                    "summary": summary,
                },
                "repaired": len(((report.get("repair") or {}).get("repaired") or [])),
                "warnings": report.get("warnings") or [],
                "errors": report.get("errors") or [],
            }
        elif action_type == "rollback":
            report = restore_profile(
                profile_path,
                restore_rules=bool(action.get("restore_rules", True)),
                dry_run=dry_run,
            )
            action_result = {
                "restored": bool(report.get("ok")),
                "rules_restored": bool(report.get("rules_restored_from")),
                "backup_created": bool((report.get("backup") or {}).get("profile")),
            }
            if not dry_run:
                reload_result = reload_core_for_profile(profile_path)
                action_result["core_reload"] = {
                    "reloaded": bool(reload_result.get("reloaded")),
                    "reason": reload_result.get("reason"),
                }
        else:  # validate_plan rejects this; keep execution total.
            raise ValueError(f"unsupported action type: {action_type}")
    except (ValueError, OSError, subprocess.TimeoutExpired, yaml.YAMLError) as exc:
        result["error"] = _agent_exception_message(exc)
        audit_error = _append_plan_audit(
            meta_file,
            profile_path=profile_path,
            plan=plan,
            action=action,
            mode=result["mode"],
            ok=False,
            error=result["error"],
        )
        if audit_error:
            result["history_error"] = audit_error
        return redact_agent_value(_sanitize_agent_payload(result))

    result["result"] = action_result
    result["ok"] = bool(
        action_result.get("ok", True)
        and not action_result.get("runtime_failed")
        and not action_result.get("errors")
    )
    audit_error = _append_plan_audit(
        meta_file,
        profile_path=profile_path,
        plan=plan,
        action=action,
        mode=result["mode"],
        ok=bool(result["ok"]),
        action_result=action_result,
    )
    if audit_error:
        result["history_error"] = audit_error
    return redact_agent_value(_sanitize_agent_payload(result))


def execute_plan_file(
    plan_path: str | Path,
    *,
    profile_path: str | Path,
    meta_path: str | Path | None = None,
    yes: bool = False,
) -> dict[str, Any]:
    plan = load_plan(plan_path)
    return execute_plan(plan, profile_path=profile_path, meta_path=meta_path, yes=yes)
