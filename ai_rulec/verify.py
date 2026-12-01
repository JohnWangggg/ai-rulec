from __future__ import annotations

import json
import os
import subprocess
from typing import Any

import yaml

from . import defaults, platforms
from .catalog import curation_compact
from .coverage_diff import compact_summary as compact_coverage_diff
from .coverage_diff import diff_path_for_out
from .egress import (
    egress_policies_from_coverage,
    egress_policies_from_meta,
    egress_policy_for,
)
from .formats import SURGE_PREFIXES
from .packs import load_registry
from .paths import mihomo_binary
from .surge import find_surge_cli

ALLOWED_PREFIXES = (
    "DOMAIN,",
    "DOMAIN-SUFFIX,",
    "DOMAIN-KEYWORD,",
    "PROCESS-NAME,",
    "IP-ASN,",
    "IP-CIDR,",
    "IP-CIDR6,",
    "URL-REGEX,",
)


# Auto-switching group types. AI/Dev traffic is long-lived streaming over a
# pinned connection: when the group re-selects a node mid-session the exit IP
# changes, which breaks the stream and looks like account sharing to the
# service's risk control. These groups must stay `select`/`selector` so the
# user pins one node manually.
MIHOMO_AUTO_SWITCH_TYPES = ("url-test", "fallback", "load-balance")
SINGBOX_AUTO_SWITCH_TYPES = ("urltest",)

# What a group *points at* (e.g. `apply --map` routing AI-openai into a
# subscription's own url-test group) is only visible in the client's merged
# profile — the artifacts here cannot see the referenced target's type, so
# that case is out of scope for verify and must be reviewed in the client UI.


def _pack_prefixes() -> tuple[str, ...]:
    try:
        registry = load_registry(defaults.resolve("packs"))
    except Exception:
        return ("AI", "DEV")
    prefixes = sorted(
        {
            str(pack.get("prefix"))
            for pack in registry.values()
            if isinstance(pack, dict) and pack.get("prefix")
        }
    )
    return tuple(prefixes) or ("AI", "DEV")


def _is_pack_group(name: str, prefixes: tuple[str, ...]) -> bool:
    return name in prefixes or any(
        name.startswith(f"{prefix}-") for prefix in prefixes
    )


def _service_from_pack_group(name: str, prefixes: tuple[str, ...]) -> str | None:
    for prefix in prefixes:
        if name.startswith(f"{prefix}-"):
            return name[len(prefix) + 1 :]
    return None


def _check_mihomo_group_types(
    document: Any,
    source: str,
    warnings: list[str],
    findings: list[str],
    prefixes: tuple[str, ...],
    egress_policies: dict[str, Any] | None = None,
) -> None:
    if not isinstance(document, dict):
        return
    for group in document.get("proxy-groups") or []:
        if not isinstance(group, dict):
            continue
        name = str(group.get("name", ""))
        group_type = str(group.get("type", ""))
        if not (_is_pack_group(name, prefixes) and group_type in MIHOMO_AUTO_SWITCH_TYPES):
            continue
        service = _service_from_pack_group(name, prefixes)
        policy = egress_policy_for(egress_policies, service)
        if policy.get("stability") == "optional":
            continue
        findings.append(f"{source}:{name}")
        warnings.append(
            f"{source}: proxy-group {name} is type {group_type} "
            f"(egress stability {policy.get('stability')}): "
            "auto-switching groups can change the exit IP mid-session, "
            "breaking long-lived responses and tripping service "
            "risk control; pin a node manually with type select instead"
        )


def _check_singbox_outbound_types(
    document: Any,
    warnings: list[str],
    findings: list[str],
    prefixes: tuple[str, ...],
    egress_policies: dict[str, Any] | None = None,
) -> None:
    if not isinstance(document, dict):
        return
    for outbound in document.get("outbounds") or []:
        if not isinstance(outbound, dict):
            continue
        tag = str(outbound.get("tag", ""))
        outbound_type = str(outbound.get("type", ""))
        if not (_is_pack_group(tag, prefixes) and outbound_type in SINGBOX_AUTO_SWITCH_TYPES):
            continue
        service = _service_from_pack_group(tag, prefixes)
        policy = egress_policy_for(egress_policies, service)
        if policy.get("stability") == "optional":
            continue
        findings.append(f"singbox/config.json:{tag}")
        warnings.append(
            f"singbox/config.json: outbound {tag} is type urltest "
            f"(egress stability {policy.get('stability')}): "
            "auto-switching outbounds can change the exit IP mid-session, "
            "breaking long-lived responses and tripping service "
            "risk control; pin a node manually with type selector instead"
        )


def _load_yaml(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _lock_formats(outdir: str) -> list[str]:
    lock_path = os.path.join(outdir, "lock.json")
    try:
        with open(lock_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return ["mihomo"]
    formats = data.get("formats")
    if isinstance(formats, list) and formats:
        return [str(item) for item in formats]
    return ["mihomo"]


def _verify_singbox(
    outdir: str,
    errors: list[str],
    warnings: list[str],
    checks: dict[str, Any],
    egress_policies: dict[str, Any] | None = None,
) -> None:
    rules_dir = os.path.join(outdir, "singbox", "AI-Rules")
    config_path = os.path.join(outdir, "singbox", "config.json")
    if not os.path.isdir(rules_dir):
        errors.append("missing singbox/AI-Rules")
        return
    files = sorted(name for name in os.listdir(rules_dir) if name.endswith(".json"))
    checks["singbox_rule_sets"] = len(files)
    if not files:
        errors.append("no sing-box rule-sets emitted")
    for name in files:
        path = os.path.join(rules_dir, name)
        try:
            with open(path, encoding="utf-8") as fh:
                body = "\n".join(
                    line
                    for line in fh.read().splitlines()
                    if not line.lstrip().startswith("//")
                )
            doc = json.loads(body)
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"sing-box rule-set {name}: {exc}")
            continue
        if not isinstance(doc, dict) or doc.get("version") != 3:
            errors.append(f"sing-box rule-set {name}: unexpected version")
        for rule in doc.get("rules", []) if isinstance(doc, dict) else []:
            if not isinstance(rule, dict):
                errors.append(f"sing-box rule-set {name}: invalid rule entry")
                break
            if "ip_asn" in rule:
                errors.append(f"sing-box rule-set {name}: ip_asn is unsupported")
    if not os.path.exists(config_path):
        errors.append("missing singbox/config.json")
        return
    findings = checks.setdefault("dangerous_exit_groups", [])
    try:
        with open(config_path, encoding="utf-8") as fh:
            config_doc = json.load(fh)
    except (OSError, json.JSONDecodeError):
        config_doc = None
    if config_doc is not None:
        _check_singbox_outbound_types(
            config_doc, warnings, findings, _pack_prefixes(), egress_policies
        )
    binary = platforms.which_exe("sing-box")
    if not binary:
        checks["singbox"] = {"status": "skipped", "reason": "sing-box not found"}
        return
    try:
        proc = subprocess.run(
            [
                binary,
                "check",
                "-D",
                os.path.abspath(os.path.join(outdir, "singbox")),
                "-c",
                os.path.abspath(config_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        checks["singbox"] = {
            "status": "pass" if proc.returncode == 0 else "fail",
            "returncode": proc.returncode,
            "stderr": proc.stderr.strip()[-2000:],
        }
        if proc.returncode != 0:
            errors.append("sing-box check failed")
    except (OSError, subprocess.TimeoutExpired) as exc:
        checks["singbox"] = {"status": "error", "reason": str(exc)}
        errors.append(f"sing-box check error: {exc}")


def _verify_surge(outdir: str, errors: list[str], checks: dict[str, Any]) -> None:
    rules_dir = os.path.join(outdir, "surge", "AI-Rules")
    profile_path = os.path.join(outdir, "surge", "profile.conf")
    if not os.path.isdir(rules_dir):
        errors.append("missing surge/AI-Rules")
    else:
        files = sorted(name for name in os.listdir(rules_dir) if name.endswith(".list"))
        checks["surge_rule_sets"] = len(files)
        if not files:
            errors.append("no Surge rule-set lists emitted")
        for name in files:
            path = os.path.join(rules_dir, name)
            with open(path, encoding="utf-8") as fh:
                for lineno, line in enumerate(fh, 1):
                    text = line.strip()
                    if not text or text.startswith("#"):
                        continue
                    if text.startswith("FINAL") or "extended-matching" in text:
                        errors.append(f"surge list {name}:{lineno}: invalid {text!r}")
                        break
                    if not text.startswith(SURGE_PREFIXES):
                        errors.append(f"surge list {name}:{lineno}: invalid {text!r}")
                        break
    if not os.path.exists(profile_path):
        errors.append("missing surge/profile.conf")
        return
    binary = find_surge_cli()
    if not binary:
        checks["surge"] = {"status": "skipped", "reason": "surge-cli not found"}
        return
    try:
        proc = subprocess.run(
            [binary, "--check", profile_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        checks["surge"] = {
            "status": "pass" if proc.returncode == 0 else "fail",
            "returncode": proc.returncode,
            "stderr": proc.stderr.strip()[-2000:],
        }
        if proc.returncode != 0:
            errors.append("surge-cli --check failed")
    except (OSError, subprocess.TimeoutExpired) as exc:
        checks["surge"] = {"status": "error", "reason": str(exc)}
        errors.append(f"surge-cli --check error: {exc}")


def _verify_flclash(outdir: str, errors: list[str], checks: dict[str, Any]) -> None:
    script = os.path.join(outdir, "flclash", "ai-rulec.js")
    if not os.path.isfile(script):
        errors.append("missing flclash/ai-rulec.js")
        return
    try:
        text = open(script, encoding="utf-8").read()
    except OSError as exc:
        errors.append(f"flclash/ai-rulec.js: {exc}")
        return
    if "const main" not in text:
        errors.append("flclash/ai-rulec.js: no main() export")
    checks["flclash"] = {"bytes": len(text.encode("utf-8"))}
    node = platforms.which_exe("node")
    if node:
        proc = subprocess.run(
            [node, "--check", script],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        checks["flclash"]["node"] = {
            "status": "ok" if proc.returncode == 0 else "error",
            "returncode": proc.returncode,
        }
        if proc.returncode != 0:
            errors.append(f"flclash/ai-rulec.js: node --check failed: {proc.stderr[-500:]}")


def _verify_tower(outdir: str, errors: list[str], checks: dict[str, Any]) -> None:
    """Check the Tower scheme against the constraints its Clash reader enforces."""
    path = os.path.join(outdir, "tower", "ai-rules.yaml")
    if not os.path.exists(path):
        errors.append("missing tower/ai-rules.yaml")
        return
    try:
        document = _load_yaml(path)
    except yaml.YAMLError as exc:
        errors.append(f"tower/ai-rules.yaml: {exc}")
        return
    if not isinstance(document, dict):
        errors.append("tower/ai-rules.yaml is not a mapping")
        return

    providers = document.get("rule-providers") or {}
    groups = document.get("proxy-groups") or []
    rules = document.get("rules") or []
    checks["tower"] = {
        "providers": len(providers),
        "groups": len(groups),
        "rules": len(rules),
    }
    if not providers:
        errors.append("tower: no rule-providers")
    if not groups:
        errors.append("tower: no proxy-groups (Tower rejects a scheme without groups)")
    if not rules:
        errors.append("tower: no rules (Tower rejects a scheme without rules)")

    group_names = {g.get("name") for g in groups if isinstance(g, dict)}
    for name, provider in providers.items():
        if not isinstance(provider, dict):
            errors.append(f"tower: provider {name} is not a mapping")
            continue
        if provider.get("type") != "inline":
            errors.append(
                f"tower: provider {name} must be type inline "
                "(Tower cannot read type:file providers)"
            )
        for forbidden in ("url", "path", "header", "headers", "exclude-filter"):
            if forbidden in provider:
                errors.append(f"tower: provider {name} carries unsupported '{forbidden}'")
        payload = provider.get("payload") or []
        if not payload:
            errors.append(f"tower: provider {name} has an empty payload")
        for line in payload:
            if not isinstance(line, str) or not line.startswith(ALLOWED_PREFIXES):
                errors.append(f"tower: provider {name} has an unsupported line: {line!r}")

    for rule in rules:
        if not isinstance(rule, str):
            errors.append(f"tower: rule is not a string: {rule!r}")
            continue
        fields = [f.strip() for f in rule.split(",")]
        if fields[0].upper() == "RULE-SET":
            if len(fields) < 3:
                errors.append(f"tower: malformed rule: {rule}")
                continue
            if fields[1] not in providers:
                errors.append(f"tower: rule references unknown provider: {fields[1]}")
            if fields[2] not in group_names and fields[2].upper() not in (
                "DIRECT",
                "REJECT",
            ):
                errors.append(f"tower: rule targets unknown group: {fields[2]}")
        elif fields[0].upper() not in ("MATCH", "FINAL"):
            errors.append(f"tower: bare rule is not Tower-importable: {rule}")

    mihomo, hint = mihomo_binary()
    if not mihomo:
        checks["tower"]["mihomo"] = {"status": "skipped", "reason": hint}
        return
    try:
        proc = subprocess.run(
            [mihomo, "-t", "-f", os.path.abspath(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        checks["tower"]["mihomo"] = {"status": "error", "reason": str(exc)}
        errors.append(f"mihomo -t (tower) error: {exc}")
        return
    checks["tower"]["mihomo"] = {
        "status": "ok" if proc.returncode == 0 else "failed",
        "returncode": proc.returncode,
    }
    if proc.returncode != 0:
        errors.append(f"mihomo -t rejected tower/ai-rules.yaml: {proc.stderr[-400:]}")


def _collect_warnings(
    coverage: dict[str, Any],
    probes: dict[str, Any] | None,
    warnings: list[str],
    checks: dict[str, Any],
) -> None:
    if isinstance(probes, dict):
        probe_summary = probes.get("summary", {})
        checks["probes"] = probe_summary
        issues = int(probe_summary.get("issues", 0) or 0)
        if issues:
            warnings.append(
                f"probe issues: {issues}/{probe_summary.get('total', 0)} domains"
            )
        for status in ("dns_fail", "tls_fail", "tls_mismatch", "parked"):
            count = int(probe_summary.get("by_status", {}).get(status, 0) or 0)
            if count:
                warnings.append(f"probe {status}: {count} domains")

    conflicts = coverage.get("conflicts", {})
    if conflicts.get("shared_domains"):
        warnings.append(
            f"shared domains present: {len(conflicts['shared_domains'])} "
            "(review before routing)"
        )
    if conflicts.get("broad_asns"):
        warnings.append(
            f"broad ASNs present: {', '.join(conflicts['broad_asns'])} "
            "(high false-positive risk)"
        )
    if conflicts.get("reject_set_domains"):
        warnings.append(
            f"domains also in reject set: {len(conflicts['reject_set_domains'])}"
        )
    if conflicts.get("mitm_rules"):
        warnings.append(
            f"MITM URL-REGEX rules present: {len(conflicts['mitm_rules'])} "
            "(not emitted; requires CA)"
        )
    stale = coverage.get("summary", {}).get("stale_sources", [])
    if stale:
        warnings.append(f"stale sources: {', '.join(stale)}")

    source_stats = coverage.get("sources")
    if isinstance(source_stats, dict):
        empty_sources = sorted(
            name for name, stat in source_stats.items()
            if isinstance(stat, dict) and stat.get("empty")
        )
        checks["sources"] = {
            "total": len(source_stats),
            "empty": len(empty_sources),
        }
        if empty_sources:
            warnings.append(
                f"sources contributed no rules: {', '.join(empty_sources)} "
                "(fetch failure or empty upstream files)"
            )

    curation = conflicts.get("curation", {})
    if isinstance(curation, dict):
        checks["curation"] = curation_compact(curation)
        duplicates = curation.get("duplicate_known_domains") or {}
        if duplicates:
            warnings.append(
                f"curation duplicate known_domains: {len(duplicates)} host(s) "
                "claimed by multiple services (see coverage.json conflicts.curation)"
            )
        overclaims = curation.get("shared_apex_overclaims") or {}
        if overclaims:
            warnings.append(
                f"curation shared-apex overclaims: {len(overclaims)} host(s) "
                "(curating shared infrastructure claims unrelated tenants)"
            )
        collisions = curation.get("alias_collisions") or {}
        if collisions:
            warnings.append(
                f"curation alias collisions: {len(collisions)} alias(es) "
                "claimed by multiple services (attribution is ambiguous)"
            )


def _collect_coverage_diff_warnings(
    outdir: str, warnings: list[str], checks: dict[str, Any]
) -> None:
    path = diff_path_for_out(outdir)
    if not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8") as fh:
            diff = json.load(fh)
    except (OSError, ValueError) as exc:
        checks["coverage_diff"] = {"status": "invalid"}
        warnings.append(f"coverage-diff.json unreadable: {exc}")
        return
    if (
        not isinstance(diff, dict)
        or diff.get("kind") != "ai-rulec-coverage-diff"
        or diff.get("schema_version") != 1
    ):
        checks["coverage_diff"] = {"status": "invalid"}
        warnings.append("coverage-diff.json is not an ai-rulec coverage diff")
        return
    checks["coverage_diff"] = compact_coverage_diff(diff)
    baseline = diff.get("baseline") if isinstance(diff.get("baseline"), dict) else {}
    if baseline.get("status") == "invalid":
        warnings.append("coverage diff: previous coverage.json was invalid; no comparison performed")
    alerts = diff.get("alerts") if isinstance(diff.get("alerts"), list) else []
    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        service = str(alert.get("service") or "unknown")
        alert_type = str(alert.get("type") or "unknown")
        if alert_type == "service_removed":
            warnings.append(f"coverage diff: service removed from catalog: {service}")
        elif alert_type == "service_lost_all_domains":
            warnings.append(f"coverage diff: service lost all domains: {service}")
        else:
            warnings.append(f"coverage diff alert {alert_type}: {service}")


def _mihomo_less_report(
    errors: list[str],
    warnings: list[str],
    checks: dict[str, Any],
    coverage: dict[str, Any],
    probes: dict[str, Any] | None,
    outdir: str,
) -> dict[str, Any]:
    _collect_coverage_diff_warnings(outdir, warnings, checks)
    _collect_warnings(coverage, probes, warnings, checks)
    return {
        "ok": not errors,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
    }


def verify_outputs(
    outdir: str,
    coverage: dict[str, Any],
    probes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}

    if probes is None:
        probe_path = os.path.join(outdir, "probes.json")
        if os.path.exists(probe_path):
            try:
                with open(probe_path, encoding="utf-8") as fh:
                    probes = json.load(fh)
            except (OSError, json.JSONDecodeError) as exc:
                warnings.append(f"probes.json unreadable: {exc}")
                probes = None

    meta_path = os.path.join(outdir, "mihomo-meta.yaml")
    config_path = os.path.abspath(os.path.join(outdir, "mihomo-config.yaml"))
    formats = _lock_formats(outdir)
    checks["formats"] = formats
    coverage_policies = egress_policies_from_coverage(coverage)
    if "sing-box" in formats:
        _verify_singbox(outdir, errors, warnings, checks, coverage_policies)
    if "surge" in formats:
        _verify_surge(outdir, errors, checks)
    if "tower" in formats:
        _verify_tower(outdir, errors, checks)
    if "flclash" in formats:
        _verify_flclash(outdir, errors, checks)
    if "mihomo" not in formats:
        return _mihomo_less_report(errors, warnings, checks, coverage, probes, outdir)

    if not os.path.exists(meta_path):
        errors.append("missing mihomo-meta.yaml")
        meta = {}
    else:
        try:
            meta = _load_yaml(meta_path)
        except yaml.YAMLError as exc:
            errors.append(f"mihomo-meta.yaml: {exc}")
            meta = {}

    config_doc: Any = None
    if not os.path.exists(config_path):
        errors.append("missing mihomo-config.yaml")
    else:
        try:
            config_doc = _load_yaml(config_path)
        except yaml.YAMLError as exc:
            errors.append(f"mihomo-config.yaml: {exc}")

    prefixes = _pack_prefixes()
    meta_policies = (
        egress_policies_from_meta(meta, strict=False) if isinstance(meta, dict) else {}
    )
    egress_policies = meta_policies or coverage_policies
    checks["egress_policies"] = {
        service: policy.get("stability")
        for service, policy in sorted(egress_policies.items())
    }
    checks["egress_policy_details"] = {
        service: {
            "stability": policy.get("stability"),
            "direct": policy.get("direct"),
        }
        for service, policy in sorted(egress_policies.items())
    }
    findings = checks.setdefault("dangerous_exit_groups", [])
    _check_mihomo_group_types(
        meta, "mihomo-meta.yaml", warnings, findings, prefixes, egress_policies
    )
    _check_mihomo_group_types(
        config_doc, "mihomo-config.yaml", warnings, findings, prefixes, egress_policies
    )

    providers = meta.get("rule-providers", {}) if isinstance(meta, dict) else {}
    checks["provider_count"] = len(providers)
    if not providers:
        errors.append("no rule-providers in mihomo-meta.yaml")

    for name, provider in providers.items():
        if not isinstance(provider, dict):
            errors.append(f"provider {name}: not a mapping")
            continue
        rel = str(provider.get("path", ""))
        path = os.path.normpath(os.path.join(outdir, rel))
        if not os.path.exists(path):
            errors.append(f"provider {name}: missing file {rel}")
            continue
        try:
            data = _load_yaml(path)
        except yaml.YAMLError as exc:
            errors.append(f"provider {name}: {exc}")
            continue
        payload = data.get("payload") if isinstance(data, dict) else data
        if not isinstance(payload, list):
            errors.append(f"provider {name}: payload is not a list")
            continue
        behavior = str(provider.get("behavior", "classical"))
        for line in payload:
            if not isinstance(line, str):
                errors.append(f"provider {name}: invalid rule {line!r}")
                continue
            if behavior == "domain":
                # behavior=domain consumes mihomo domain-set syntax. Classical
                # text such as DOMAIN-SUFFIX,example.com is accepted by YAML
                # but can never match a real hostname. Generated providers use
                # +.example.com to preserve exact+subdomain suffix semantics.
                if not line.startswith("+.") or "," in line or "/" in line:
                    errors.append(f"provider {name}: invalid domain-set entry {line!r}")
                continue
            if not line.startswith(ALLOWED_PREFIXES):
                errors.append(f"provider {name}: invalid rule {line!r}")

    groups = meta.get("proxy-groups", []) if isinstance(meta, dict) else []
    group_names = {g.get("name") for g in groups if isinstance(g, dict)}

    rules = meta.get("rules", []) if isinstance(meta, dict) else []
    checks["rule_count"] = len(rules)
    for rule in rules:
        if not isinstance(rule, str):
            errors.append(f"invalid rule: {rule!r}")
            continue
        if rule.startswith("RULE-SET,"):
            parts = rule.split(",")
            if len(parts) < 3:
                errors.append(f"invalid RULE-SET: {rule}")
                continue
            provider_name = parts[1]
            if provider_name not in providers:
                errors.append(f"RULE-SET references unknown provider: {provider_name}")
            target_group = parts[2]
            if target_group not in group_names:
                errors.append(
                    f"RULE-SET {provider_name} references unknown group: {target_group}"
                )
        elif rule.startswith("MATCH"):
            continue
        else:
            errors.append(f"unexpected rule: {rule}")

    checks["proxy_groups"] = sorted(name for name in group_names if name)
    if not any("-" in name for name in group_names):
        errors.append("missing per-service proxy-groups")
    missing_groups = []
    for service in coverage.get("services", {}):
        if not isinstance(service, str):
            continue
        if not any(name == service or name.endswith(f"-{service}") for name in group_names):
            missing_groups.append(service)
    if missing_groups:
        errors.append(f"missing proxy-groups: {', '.join(sorted(missing_groups))}")

    _collect_coverage_diff_warnings(outdir, warnings, checks)
    _collect_warnings(coverage, probes, warnings, checks)

    mihomo, mihomo_hint = mihomo_binary()
    if not mihomo:
        checks["mihomo"] = {"status": "skipped", "reason": mihomo_hint}
        warnings.append(mihomo_hint)
    else:
        try:
            proc = subprocess.run(
                [mihomo, "-t", "-f", config_path],
                cwd=outdir,
                capture_output=True,
                text=True,
                timeout=30,
            )
            checks["mihomo"] = {
                "status": "pass" if proc.returncode == 0 else "fail",
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip()[-2000:],
                "stderr": proc.stderr.strip()[-2000:],
            }
            if proc.returncode != 0:
                errors.append("mihomo -t failed")
        except (OSError, subprocess.TimeoutExpired) as exc:
            checks["mihomo"] = {"status": "error", "reason": str(exc)}
            errors.append(f"mihomo -t error: {exc}")

    return {
        "ok": not errors,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
    }
