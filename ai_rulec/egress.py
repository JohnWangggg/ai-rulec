"""Service-level egress policy shared by build, apply, status and agent-plan.

Only locally verifiable decisions become enforcement fields: whether
mid-session exit-IP changes are acceptable, and whether a service may bypass
the managed proxy path through DIRECT.  Advisories that cannot be verified
locally (for example whether an exit is residential) belong in notes/docs,
not in fake machine-enforced fields.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

EGRESS_POLICY_KEY = "x-ai-rulec-egress-policies"
EGRESS_STABILITIES = {"required", "preferred", "optional"}
DIRECT_POLICIES = {"forbid", "warn", "allow"}
DEFAULT_EGRESS_POLICY = {"stability": "required", "direct": "forbid"}
_POLICY_FIELDS = {"stability", "direct", "notes"}


def normalize_egress_policy(raw: Any, *, service: str = "service") -> dict[str, Any]:
    """Validate and normalize one service egress policy.

    Missing policy means ``stability=required`` and ``direct=forbid``: this
    preserves conservative behaviour for existing and custom services.  A
    service must explicitly opt down or opt in to weaker guarantees.
    """
    if raw is None:
        return dict(DEFAULT_EGRESS_POLICY)
    if not isinstance(raw, dict):
        raise ValueError(f"{service}: egress_policy must be a mapping")
    unknown = sorted(set(raw) - _POLICY_FIELDS)
    if unknown:
        raise ValueError(
            f"{service}: unknown egress_policy field(s): {', '.join(unknown)}"
        )
    stability = raw.get("stability", "required")
    if not isinstance(stability, str) or stability not in EGRESS_STABILITIES:
        raise ValueError(
            f"{service}: egress_policy.stability must be one of "
            + ", ".join(sorted(EGRESS_STABILITIES))
        )
    direct = raw.get("direct", "forbid")
    if not isinstance(direct, str) or direct not in DIRECT_POLICIES:
        raise ValueError(
            f"{service}: egress_policy.direct must be one of "
            + ", ".join(sorted(DIRECT_POLICIES))
        )
    policy: dict[str, Any] = {"stability": stability, "direct": direct}
    notes = raw.get("notes")
    if notes is not None:
        if not isinstance(notes, str):
            raise ValueError(f"{service}: egress_policy.notes must be a string")
        notes = notes.strip()
        if len(notes) > 300:
            raise ValueError(f"{service}: egress_policy.notes must be at most 300 characters")
        if any(ord(ch) < 32 for ch in notes):
            raise ValueError(f"{service}: egress_policy.notes must be single-line text")
        if notes:
            policy["notes"] = notes
    return policy


def egress_policy_for(
    policies: dict[str, Any] | None, service: str | None
) -> dict[str, Any]:
    """Return the normalized policy for one service, defaulting to required."""
    if policies and service:
        raw = policies.get(service)
        if isinstance(raw, dict):
            stability = raw.get("stability")
            if isinstance(stability, str) and stability in EGRESS_STABILITIES:
                result: dict[str, Any] = {"stability": stability}
                direct = raw.get("direct")
                result["direct"] = (
                    direct if isinstance(direct, str) and direct in DIRECT_POLICIES else "forbid"
                )
                if isinstance(raw.get("notes"), str) and raw["notes"]:
                    result["notes"] = raw["notes"]
                return result
    return dict(DEFAULT_EGRESS_POLICY)


def auto_switch_decision(policy: dict[str, Any]) -> str:
    """Map stability to enforcement: forbid, warn, or allow."""
    stability = policy.get("stability")
    if stability == "optional":
        return "allow"
    if stability == "preferred":
        return "warn"
    return "forbid"


def strongest_auto_switch_decision(
    policies: dict[str, Any] | None, services: list[str] | set[str]
) -> str:
    """Strictest decision across services that share one default egress."""
    if not services:
        return "forbid"
    decisions = {
        auto_switch_decision(egress_policy_for(policies, service))
        for service in services
    }
    if "forbid" in decisions:
        return "forbid"
    if "warn" in decisions:
        return "warn"
    return "allow"


def direct_decision(policy: dict[str, Any]) -> str:
    """Enforcement for bypassing the proxy layer with ``DIRECT``."""
    value = policy.get("direct")
    return value if value in DIRECT_POLICIES else "forbid"


def strongest_direct_decision(
    policies: dict[str, Any] | None, services: list[str] | set[str]
) -> str:
    """Strictest DIRECT policy across services sharing a default egress."""
    if not services:
        return "forbid"
    decisions = {
        direct_decision(egress_policy_for(policies, service))
        for service in services
    }
    if "forbid" in decisions:
        return "forbid"
    if "warn" in decisions:
        return "warn"
    return "allow"


def egress_policies_from_meta(
    meta: dict[str, Any], *, strict: bool = False
) -> dict[str, dict[str, Any]]:
    """Extract normalized per-service policies emitted into mihomo meta."""
    raw = meta.get(EGRESS_POLICY_KEY) or {}
    if not isinstance(raw, dict):
        if strict:
            raise ValueError(f"{EGRESS_POLICY_KEY} must be a mapping")
        return {}
    policies: dict[str, dict[str, Any]] = {}
    for service, value in raw.items():
        if not isinstance(service, str) or not service:
            if strict:
                raise ValueError(f"{EGRESS_POLICY_KEY} service names must be non-empty strings")
            continue
        try:
            policies[service] = normalize_egress_policy(value, service=service)
        except ValueError:
            if strict:
                raise
    return policies


def egress_policies_from_coverage(coverage: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract policies from coverage service summaries."""
    policies: dict[str, dict[str, Any]] = {}
    for service, summary in (coverage.get("services") or {}).items():
        if not isinstance(summary, dict):
            continue
        policies[str(service)] = egress_policy_for(
            {str(service): summary.get("egress_policy")}, str(service)
        )
    return policies


def load_egress_policies(meta_path: str | Path) -> dict[str, dict[str, Any]]:
    """Best-effort policy loader for read-only status/UI paths.

    Missing or malformed meta deliberately falls back to the conservative
    required default rather than making status unusable.
    """
    try:
        data = yaml.safe_load(Path(meta_path).expanduser().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(data, dict):
        return {}
    return egress_policies_from_meta(data, strict=False)
