from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any

import yaml

from .egress import EGRESS_POLICY_KEY, egress_policy_for
from .jsformat import flclash_override
from .formats import (
    dump_singbox,
    singbox_document,
    singbox_header,
    singbox_route_fragment,
    surge_fragment,
    surge_list_text,
    surge_profile,
    tower_document,
)
from .normalize import BROAD_ASNS

FORMATS = ("mihomo", "sing-box", "surge", "tower", "flclash")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(path: str, outdir: str) -> str:
    """Lock keys must be portable: Windows would otherwise write backslashes."""
    return os.path.relpath(path, outdir).replace(os.sep, "/")


def _dump_yaml(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120)


def _cidr_type(value: str) -> str:
    return "IP-CIDR6" if ":" in value else "IP-CIDR"


def _provider_lines(
    service: str,
    summary: dict[str, Any],
    behavior: str,
    asn_mode: str = "keep",
) -> list[str]:
    if behavior == "domain":
        # mihomo behavior=domain expects domain-set entries, not classical
        # rule text. "+." is the exact+subdomain form, matching the semantics
        # of the DOMAIN-SUFFIX entries in the classical provider.
        lines = [f"+.{domain}" for domain in summary.get("domains", [])]
    else:
        lines = [f"DOMAIN-SUFFIX,{domain}" for domain in summary.get("domains", [])]
        lines.extend(
            f"PROCESS-NAME,{process}" for process in summary.get("processes", [])
        )
        if asn_mode != "drop":
            lines.extend(f"IP-ASN,{asn}" for asn in summary.get("ip_asns", []))
        lines.extend(
            f"{_cidr_type(cidr)},{cidr},no-resolve"
            for cidr in summary.get("ip_cidrs", [])
        )
    # Keep deterministic order: domains first, then process/IP, dedupe preserving order.
    seen: set[str] = set()
    unique: list[str] = []
    for line in lines:
        if line not in seen:
            seen.add(line)
            unique.append(line)
    return unique


def _write_provider(
    path: str,
    service: str,
    summary: dict[str, Any],
    behavior: str,
    generated_at: str,
    note: str = "",
    asn_mode: str = "keep",
) -> None:
    lines = _provider_lines(service, summary, behavior, asn_mode)
    header = [
        f"# ai-rulec — {service} ({behavior})",
        f"# generated: {generated_at}",
        f"# domains: {len(summary.get('domains', []))}; "
        f"processes: {len(summary.get('processes', []))}; "
        f"ip_asns: {len(summary.get('ip_asns', []))}; "
        f"ip_cidrs: {len(summary.get('ip_cidrs', []))}",
        "# source: see catalog.json source_meta; review flags before production use",
    ]
    if note:
        header.append(note)
    header.append("")
    body = _dump_yaml({"payload": lines})
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(header) + body)


def _strict_summary(
    service: str,
    summary: dict[str, Any],
    catalog: dict[str, Any],
    strict: bool,
    probe_gate: str,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    if not strict:
        return summary, {"domains": [], "ip_asns": [], "probe_domains": []}
    gate_flags: set[str] = set()
    if probe_gate in ("dns", "both"):
        gate_flags.add("probe_dns_fail")
    if probe_gate in ("mismatch", "both"):
        gate_flags.add("probe_tls_mismatch")
    excluded_domains: list[str] = []
    probe_domains: list[str] = []
    domains: list[str] = []
    for domain in summary.get("domains", []):
        flags = set(catalog.get("domains", {}).get(domain, {}).get("flags", []))
        primary = catalog.get("domains", {}).get(domain, {}).get("primary_service")
        if flags & {"shared_generic", "unknown_service", "reject_set"}:
            excluded_domains.append(domain)
        elif primary and primary != service:
            excluded_domains.append(domain)
        elif gate_flags and flags & gate_flags:
            excluded_domains.append(domain)
            probe_domains.append(domain)
        else:
            domains.append(domain)
    excluded_asns = [a for a in summary.get("ip_asns", []) if a in BROAD_ASNS]
    asns = [a for a in summary.get("ip_asns", []) if a not in BROAD_ASNS]
    filtered = dict(summary)
    filtered["domains"] = domains
    filtered["ip_asns"] = asns
    return filtered, {
        "domains": excluded_domains,
        "ip_asns": excluded_asns,
        "probe_domains": probe_domains,
    }


def emit_all(
    catalog: dict[str, Any],
    coverage: dict[str, Any],
    services: dict[str, Any],
    outdir: str,
    strict: bool = True,
    probes: dict[str, Any] | None = None,
    probes_path: str | None = None,
    probe_gate: str = "both",
    asn_mode: str = "keep",
    formats: tuple[str, ...] = ("mihomo",),
    packs: dict[str, Any] | None = None,
    rebuild: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if asn_mode not in ("keep", "drop"):
        raise ValueError("asn_mode must be 'keep' or 'drop'")
    unknown = [fmt for fmt in formats if fmt not in FORMATS]
    if unknown:
        raise ValueError(f"unknown formats: {', '.join(unknown)}")
    generated_at = catalog.get("generated_at") or datetime.now(timezone.utc).isoformat()
    providers_dir = os.path.join(outdir, "AI-Rules")
    singbox_dir = os.path.join(outdir, "singbox", "AI-Rules")
    surge_dir = os.path.join(outdir, "surge", "AI-Rules")
    tower_dir = os.path.join(outdir, "tower")
    flclash_dir = os.path.join(outdir, "flclash")
    for target in (
        providers_dir if "mihomo" in formats else None,
        singbox_dir if "sing-box" in formats else None,
        surge_dir if "surge" in formats else None,
        tower_dir if "tower" in formats else None,
        flclash_dir if "flclash" in formats else None,
    ):
        if target:
            os.makedirs(target, exist_ok=True)

    artifacts: dict[str, str] = {}
    provider_entries: dict[str, Any] = {}
    domain_rule_lines: list[str] = []
    classical_rule_lines: list[str] = []
    excluded: dict[str, dict[str, list[str]]] = {}
    service_names: list[str] = []
    tower_summaries: dict[str, dict[str, Any]] = {}

    def _prefix(pack_id: str) -> str:
        entry = (packs or {}).get(pack_id) or {}
        return str(entry.get("prefix") or pack_id.upper())

    def _pack_of(service: str) -> str:
        return str((services.get(service) or {}).get("pack") or "ai")

    group_names: dict[str, str] = {}
    pack_children: dict[str, list[str]] = {}

    for service in sorted(services, key=lambda item: (_pack_of(item), item)):
        summary = coverage["services"].get(service)
        if not summary:
            continue
        summary, skipped = _strict_summary(
            service, summary, catalog, strict, probe_gate
        )
        if skipped["domains"] or skipped["ip_asns"] or skipped["probe_domains"]:
            excluded[service] = skipped
        note = (
            f"# strict: excluded {len(skipped['domains'])} domains "
            f"({len(skipped['probe_domains'])} probe-gated), "
            f"{len(skipped['ip_asns'])} broad ASNs"
            if strict
            else "# raw: includes shared/unknown/reject-set domains"
        )
        service_names.append(service)
        pack_id = _pack_of(service)
        group_names[service] = f"{_prefix(pack_id)}-{service}"
        pack_children.setdefault(pack_id, []).append(group_names[service])
        tower_summaries[service] = summary
        if "mihomo" in formats:
            classical_path = os.path.join(providers_dir, f"{service}.yaml")
            domain_path = os.path.join(providers_dir, f"{service}.domain.yaml")
            _write_provider(
                classical_path,
                service,
                summary,
                "classical",
                generated_at,
                note,
                asn_mode,
            )
            _write_provider(
                domain_path, service, summary, "domain", generated_at, note, asn_mode
            )
            artifacts[_rel(classical_path, outdir)] = _sha256(classical_path)
            artifacts[_rel(domain_path, outdir)] = _sha256(domain_path)

            provider_entries[service] = {
                "type": "file",
                "behavior": "classical",
                "format": "yaml",
                "path": f"./AI-Rules/{service}.yaml",
            }
            provider_entries[f"{service}-domain"] = {
                "type": "file",
                "behavior": "domain",
                "format": "yaml",
                "path": f"./AI-Rules/{service}.domain.yaml",
            }
            # Evaluate every service's domain set before any classical set.
            # Classical sets also contain PROCESS-NAME rules; without this
            # two-phase order a broad process match in an earlier service can
            # shadow a later service's exact domain rule (for example git ->
            # github hiding gitlab.com). Domain rules are more specific, so
            # they must win before process-level fallback routing is tried.
            if summary.get("domains"):
                domain_rule_lines.append(
                    f"RULE-SET,{service}-domain,{group_names[service]}"
                )
            classical_rule_lines.append(f"RULE-SET,{service},{group_names[service]}")

        if "sing-box" in formats:
            sb_path = os.path.join(singbox_dir, f"{service}.json")
            with open(sb_path, "w", encoding="utf-8") as fh:
                fh.write(singbox_header(service, summary, generated_at))
                fh.write(dump_singbox(singbox_document(service, summary, asn_mode)))
            artifacts[_rel(sb_path, outdir)] = _sha256(sb_path)

        if "surge" in formats:
            surge_path = os.path.join(surge_dir, f"{service}.list")
            with open(surge_path, "w", encoding="utf-8") as fh:
                fh.write(
                    surge_list_text(service, summary, generated_at, "classical", asn_mode)
                )
            artifacts[_rel(surge_path, outdir)] = _sha256(surge_path)

    rule_lines = domain_rule_lines + classical_rule_lines

    if "sing-box" in formats:
        singbox_config: dict[str, Any] = {
            "log": {"level": "info"},
            "inbounds": [
                {
                    "type": "mixed",
                    "tag": "mixed-in",
                    "listen": "127.0.0.1",
                    "listen_port": 7890,
                }
            ],
            "outbounds": [{"type": "direct", "tag": "direct"}],
        }
        fragment = singbox_route_fragment(
            service_names,
            "direct",
            rules_dir="AI-Rules",
            groups=group_names,
        )
        singbox_config["outbounds"].extend(fragment["outbounds"])
        singbox_config["route"] = fragment["route"]
        sb_config_path = os.path.join(outdir, "singbox", "config.json")
        with open(sb_config_path, "w", encoding="utf-8") as fh:
            fh.write(dump_singbox(singbox_config))
        artifacts[_rel(sb_config_path, outdir)] = _sha256(sb_config_path)

    if "surge" in formats:
        surge_fragment_path = os.path.join(outdir, "surge", "fragment.conf")
        with open(surge_fragment_path, "w", encoding="utf-8") as fh:
            fh.write(surge_fragment(service_names, "Proxy", groups=group_names))
        artifacts[_rel(surge_fragment_path, outdir)] = _sha256(
            surge_fragment_path
        )
        surge_profile_path = os.path.join(outdir, "surge", "profile.conf")
        with open(surge_profile_path, "w", encoding="utf-8") as fh:
            fh.write(
                surge_profile(
                    service_names,
                    "PROXY",
                    generated_at=generated_at,
                    groups=group_names,
                )
            )
        artifacts[_rel(surge_profile_path, outdir)] = _sha256(
            surge_profile_path
        )

    if "tower" in formats:
        tower_path = os.path.join(tower_dir, "ai-rules.yaml")
        document = tower_document(
            service_names, tower_summaries, asn_mode=asn_mode, groups=group_names
        )
        with open(tower_path, "w", encoding="utf-8") as fh:
            fh.write(
                "\n".join(
                    [
                        "# ai-rulec — Tower rule scheme (self-contained Clash YAML)",
                        "# Import in Tower: Rules -> + -> File, then pick this file.",
                        "# rule-providers are inline: Tower's sandbox cannot read loose files.",
                        f"# generated: {generated_at}",
                        "",
                    ]
                )
                + _dump_yaml(document)
            )
        artifacts[_rel(tower_path, outdir)] = _sha256(tower_path)

    if "flclash" in formats:
        js_path = os.path.join(flclash_dir, "ai-rulec.js")
        parent_groups = {pack_id: _prefix(pack_id) for pack_id in pack_children}
        with open(js_path, "w", encoding="utf-8") as fh:
            fh.write(
                "// ai-rulec — FlClash override script\n"
                f"// generated: {generated_at}\n"
                "// FlClash -> Profile -> Override -> Script URL or local file.\n"
                "// Only proxy-groups and rules are touched; nodes/providers pass through.\n\n"
            )
            fh.write(flclash_override(service_names, group_names, parent_groups))
            fh.write("\n")
        artifacts[_rel(js_path, outdir)] = _sha256(js_path)

    if "mihomo" in formats:
        service_groups = [
            {
                "name": group_names[service],
                "type": "select",
                "proxies": ["DIRECT"],
            }
            for service in service_names
        ]
        parent_groups = [
            {
                "name": _prefix(pack_id),
                "type": "select",
                "proxies": children + ["DIRECT"],
            }
            for pack_id, children in pack_children.items()
        ]
        proxy_groups = service_groups + parent_groups

        egress_policies = {
            service: egress_policy_for(
                {service: (coverage.get("services", {}).get(service) or {}).get("egress_policy")},
                service,
            )
            for service in service_names
        }
        meta = {
            "mode": "rule",
            "log-level": "info",
            EGRESS_POLICY_KEY: egress_policies,
            "rule-providers": provider_entries,
            "proxy-groups": proxy_groups,
            "rules": rule_lines + ["MATCH,DIRECT"],
        }
        meta_path = os.path.join(outdir, "mihomo-meta.yaml")
        with open(meta_path, "w", encoding="utf-8") as fh:
            fh.write(
                "\n".join(
                    [
                        "# ai-rulec — mihomo rule-provider fragment",
                        "# Merge rule-providers/proxy-groups/rules into your config, or use mihomo-config.yaml.",
                        f"# generated: {generated_at}",
                        "",
                    ]
                )
                + _dump_yaml(meta)
            )
        artifacts["mihomo-meta.yaml"] = _sha256(meta_path)

        config = {
            "mixed-port": 7890,
            "allow-lan": False,
            "mode": "rule",
            "log-level": "info",
            "proxy-groups": proxy_groups,
            "rule-providers": provider_entries,
            "rules": rule_lines + ["MATCH,DIRECT"],
        }
        config_path = os.path.join(outdir, "mihomo-config.yaml")
        with open(config_path, "w", encoding="utf-8") as fh:
            fh.write(
                "\n".join(
                    [
                        "# ai-rulec — minimal mihomo config for local validation",
                        "# Replace DIRECT with your proxy/group before real use.",
                        f"# generated: {generated_at}",
                        "",
                    ]
                )
                + _dump_yaml(config)
            )
        artifacts["mihomo-config.yaml"] = _sha256(config_path)
    else:
        for stale in ("mihomo-meta.yaml", "mihomo-config.yaml"):
            stale_path = os.path.join(outdir, stale)
            if os.path.exists(stale_path):
                os.remove(stale_path)

    if probes_path and os.path.exists(probes_path):
        artifacts["probes.json"] = _sha256(probes_path)

    return _write_lock(
        outdir,
        generated_at=generated_at,
        strict=strict,
        probe_gate=probe_gate,
        asn_mode=asn_mode,
        formats=formats,
        excluded=excluded,
        probes=probes,
        catalog=catalog,
        artifacts=artifacts,
        packs=packs,
        rebuild=rebuild,
    )


def _write_lock(
    outdir: str,
    *,
    generated_at: str,
    strict: bool,
    probe_gate: str,
    asn_mode: str,
    formats: tuple[str, ...],
    excluded: dict[str, dict[str, list[str]]],
    probes: dict[str, Any] | None,
    catalog: dict[str, Any],
    artifacts: dict[str, str],
    packs: dict[str, Any] | None = None,
    rebuild: dict[str, Any] | None = None,
) -> dict[str, Any]:
    lock = {
        "schema_version": 1,
        "generated_at": generated_at,
        "strict": strict,
        "probe_gate": probe_gate,
        "asn_mode": asn_mode,
        "formats": list(formats),
        "packs": {
            pack_id: {
                "prefix": entry.get("prefix"),
                "display_name": entry.get("display_name"),
            }
            for pack_id, entry in (packs or {}).items()
        },
        "redistributable_only": bool(catalog.get("redistributable_only")),
        "excluded_sources": catalog.get("excluded_sources") or [],
        "excluded": excluded,
        "probes": probes.get("summary") if probes else None,
        "sources": {
            name: {
                "commit": source.get("commit"),
                "license": source.get("license"),
                "redistributable": source.get("redistributable"),
                "files": {
                    path: {
                        "sha256": item.get("sha256"),
                        "last_update": item.get("last_update"),
                        "date_source": item.get("date_source"),
                        "stale": item.get("stale"),
                    }
                    for path, item in source.get("files", {}).items()
                },
            }
            for name, source in catalog.get("source_meta", {}).items()
        },
        "artifacts": artifacts,
    }
    if rebuild:
        lock["rebuild"] = rebuild
    lock_path = os.path.join(outdir, "lock.json")
    with open(lock_path, "w", encoding="utf-8") as fh:
        json.dump(lock, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    return lock
