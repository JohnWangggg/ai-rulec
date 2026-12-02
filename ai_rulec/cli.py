from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import yaml

from . import __version__, defaults, paths
from . import service as service_backend
from .agent_context import build_agent_context
from .agent_integration import TARGETS as AGENT_INTEGRATION_TARGETS
from .agent_integration import (
    IntegrationError,
    install_hint,
    render_instructions,
    write_instructions,
)
from .agent_plan import execute_plan, load_plan, validate_plan
from .adopt import (
    adopted_path_for_out,
    adoption_domains,
    load_adoptions,
    merge_adopted_services,
)
from .catalog import build_catalog, curation_compact
from .coverage_diff import (
    compact_summary as compact_coverage_diff,
    compare_coverage,
    diff_path_for_out,
    load_baseline as load_coverage_baseline,
    write_diff as write_coverage_diff,
)
from .egress import load_egress_policies
from .emit import emit_all
from .consistency import audit_consistency, load_services
from .health import (
    check_agents,
    diagnose,
    load_agents,
    port_open,
    proxy_skip,
    resolve_proxy_url,
    proxy_url_from_config,
)
from .learn import LEARNED_FILE, annotate_candidates, load_service_catalog, read_suggestions
from .merge import merge_profile, parse_target_map
from .probe import load_probes, probe_domains
from .profile import (
    apply_profile,
    discover_profiles,
    doctor_profile,
    list_backups,
    pick_profile,
    restore_profile,
)
from .runtime_check import (
    append_history,
    capture_sample,
    compare_samples,
    history_path_for_meta,
    resolve_checks,
    redact_url,
    rollback_command,
    runtime_now,
)
from .runtime_trends import DEFAULT_LIMIT as RUNTIME_TRENDS_LIMIT
from .runtime_trends import MAX_LIMIT as RUNTIME_TRENDS_MAX_LIMIT
from .runtime_trends import load_trends, render_text as render_runtime_trends
from .sources import load_rules
from .surge import discover_surge_profiles
from .status import profile_status
from .verify import verify_outputs
from .watch import watch as watch_config


def _load_yaml(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: expected a mapping")
    return data


def _write_json(path: str, data: Any) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")


def _latest_profile(discovered: dict[str, Any], command: str) -> str:
    """Resolve --latest: the client's selected profile, not the newest file."""
    picked = pick_profile(discovered["profiles"])
    if picked is None:
        raise SystemExit(f"{command}: no profiles discovered")
    return str(picked["path"])


def _health_proxy(value: str) -> str | None:
    """Resolve --proxy without deciding whether the route is alive."""
    if not value or value == "direct":
        return None
    if value != "auto":
        return value
    return resolve_proxy_url()


def _probe_proxy(value: str) -> str | None:
    """Resolve --probe-proxy: direct -> None, auto -> local mihomo if listening."""
    if not value or value == "direct":
        return None
    if value != "auto":
        return value
    proxy_url = resolve_proxy_url()
    if not proxy_url:
        return None
    return proxy_url if port_open(proxy_url) else None


def _build(args: argparse.Namespace) -> int:
    sources_path = defaults.resolve("sources", args.sources)
    services_path: str | None = None
    registry_path: str | None = None
    if args.services:
        services_path = defaults.resolve("services", args.services)
        services = _load_yaml(services_path).get("services", {})
        packs: dict[str, Any] = {"ai": {"prefix": "AI", "display_name": "AI"}}
        if not services:
            raise SystemExit(f"{services_path}: no services")
    else:
        from .packs import PackError, load_packs

        registry_path = defaults.resolve("packs", args.packs)
        names = None if args.pack == "all" else [p for p in args.pack.split(",")]
        try:
            services, packs = load_packs(names, registry_path=registry_path)
        except PackError as exc:
            raise SystemExit(f"build: {exc}") from exc
    sources = _load_yaml(sources_path)
    excluded_sources: list[str] = []
    if args.redistributable_only:
        from .sources import filter_redistributable

        try:
            sources, excluded_sources = filter_redistributable(sources)
        except ValueError as exc:
            raise SystemExit(f"build: {exc}") from exc

    formats = tuple(
        ("mihomo", "sing-box", "surge", "tower", "flclash")
        if "all" in args.formats
        else args.formats
    )
    # build always means "write here, now": only an explicit --out moves it.
    # Reading commands use paths.resolve_out(), which also knows the last build.
    out_dir = Path(args.out).expanduser() if args.out else Path.cwd() / "out"
    args.out = str(out_dir)
    os.makedirs(args.out, exist_ok=True)

    adoptions = load_adoptions(adopted_path_for_out(out_dir))
    adopted = adoption_domains(adoptions)
    adopted_count = sum(len(domains) for domains in adopted.values())
    if adopted_count:
        services = merge_adopted_services(services, adoptions)

    source_root = os.environ.get("SOURCE_ROOT") or str(
        sources.get("default_root") or ".sources"
    )
    rebuild_info: dict[str, Any] = {
        "sources": paths.portable_path(sources_path),
        "source_root": paths.portable_path(source_root),
        "max_age_days": int(args.max_age_days),
    }
    if services_path:
        rebuild_info["services"] = paths.portable_path(services_path)
    if registry_path:
        rebuild_info["packs"] = paths.portable_path(registry_path)
        rebuild_info["pack"] = args.pack

    try:
        rules, source_meta = load_rules(sources, services, args.max_age_days)
    except FileNotFoundError as exc:
        raise SystemExit(f"build: {exc}") from exc
    catalog, coverage = build_catalog(rules, services, source_meta)

    probe_path = os.path.join(args.out, "probes.json")
    probe_results: dict[str, Any] | None = None
    if args.probe:
        probe_results = probe_domains(
            catalog["domains"],
            timeout=args.probe_timeout,
            workers=args.probe_workers,
            proxy_url=_probe_proxy(args.probe_proxy),
        )
        _write_json(probe_path, probe_results)
        catalog, coverage = build_catalog(
            rules, services, source_meta, probes=probe_results["domains"]
        )
    elif args.reuse_probes:
        probe_results = load_probes(probe_path)
        if probe_results is None:
            raise SystemExit(f"{probe_path}: not found; run build --probe first")
        catalog, coverage = build_catalog(
            rules, services, source_meta, probes=probe_results["domains"]
        )

    if args.redistributable_only:
        # Re-apply after the probe rebuild: build_catalog returns a fresh dict.
        catalog["redistributable_only"] = True
        catalog["excluded_sources"] = excluded_sources

    catalog_path = os.path.join(args.out, "catalog.json")
    coverage_path = os.path.join(args.out, "coverage.json")
    coverage_diff_path = diff_path_for_out(args.out)
    previous_coverage, coverage_baseline_status, coverage_baseline_error = load_coverage_baseline(
        coverage_path
    )
    _write_json(catalog_path, catalog)
    _write_json(coverage_path, coverage)
    coverage_diff = compare_coverage(
        previous_coverage,
        coverage,
        baseline_status=coverage_baseline_status,
        baseline_error=coverage_baseline_error,
    )
    write_coverage_diff(coverage_diff_path, coverage_diff)
    emit_all(
        catalog,
        coverage,
        services,
        args.out,
        strict=not args.raw,
        probes=probe_results,
        probes_path=probe_path if probe_results else None,
        probe_gate=args.probe_gate,
        asn_mode=args.asn_mode,
        formats=formats,
        packs=packs,
        rebuild=rebuild_info,
    )

    report: dict[str, Any] = {
        "ok": True,
        "strict": not args.raw,
        "formats": list(formats),
        "packs": {
            pack_id: {
                "prefix": entry.get("prefix"),
                "display_name": entry.get("display_name"),
                "services": sum(
                    1 for s in services.values() if s.get("pack") == pack_id
                ),
            }
            for pack_id, entry in packs.items()
        },
        "redistributable_only": bool(args.redistributable_only),
        "excluded_sources": excluded_sources,
        "adopted_domains": adopted_count,
        "summary": coverage["summary"],
        "coverage_diff": compact_coverage_diff(coverage_diff),
        "curation_conflicts": curation_compact(
            (coverage.get("conflicts") or {}).get("curation") or {}
        ),
        "sources": coverage.get("sources") or {},
        "outputs": {
            "catalog": catalog_path,
            "coverage": coverage_path,
            "coverage_diff": coverage_diff_path,
            "lock": os.path.join(args.out, "lock.json"),
        },
    }
    if "mihomo" in formats:
        report["outputs"]["providers"] = os.path.join(args.out, "AI-Rules")
        report["outputs"]["mihomo_config"] = os.path.join(
            args.out, "mihomo-config.yaml"
        )
    if "sing-box" in formats:
        report["outputs"]["singbox"] = os.path.join(args.out, "singbox")
    if "surge" in formats:
        report["outputs"]["surge"] = os.path.join(args.out, "surge")
    if "tower" in formats:
        report["outputs"]["tower"] = os.path.join(args.out, "tower")
    if "flclash" in formats:
        report["outputs"]["flclash"] = os.path.join(args.out, "flclash")
    if os.path.exists(probe_path):
        report["outputs"]["probes"] = probe_path
    if not args.skip_verify:
        verification = verify_outputs(args.out, coverage, probes=probe_results)
        report["verification"] = verification
        report["ok"] = bool(verification["ok"])
        if verification["warnings"]:
            report["warnings"] = verification["warnings"]
    if report["ok"]:
        paths.record_build(args.out)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def _probe(args: argparse.Namespace) -> int:
    args.out = str(paths.resolve_out(args.out))
    catalog_path = os.path.join(args.out, "catalog.json")
    if not os.path.exists(catalog_path):
        raise SystemExit(f"{catalog_path}: not found; run build first")
    with open(catalog_path, encoding="utf-8") as fh:
        catalog = json.load(fh)
    domains = sorted(catalog.get("domains", {}))
    if args.limit:
        domains = domains[: args.limit]
    if not domains:
        raise SystemExit("no domains to probe")
    result = probe_domains(
        domains,
        timeout=args.timeout,
        workers=args.workers,
        proxy_url=_probe_proxy(args.proxy),
    )
    probe_path = os.path.join(args.out, "probes.json")
    _write_json(probe_path, result)
    print(
        json.dumps(
            {"ok": True, "summary": result["summary"], "path": probe_path},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _fetch_sources(args: argparse.Namespace) -> int:
    from .fetch_sources import fetch_sources

    report = fetch_sources(args.root, force=args.force)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for repo in report["repos"]:
            line = f"{repo['status']}: {repo['name']}"
            if repo.get("commit"):
                line += f" ({repo['commit'][:12]})"
            if repo.get("error"):
                line += f" — {repo['error']}"
            print(line)
        for item in report["files"]:
            line = f"{item['status']}: {item['path']}"
            if item.get("error"):
                line += f" — {item['error']}"
            print(line)
    return 0 if report["ok"] else 1


def _merge(args: argparse.Namespace) -> int:
    meta_path = paths.resolve_meta(args.meta)
    if not meta_path.is_file():
        raise SystemExit(
            f"merge: {meta_path} not found; run 'ai-rulec build' (or pass --meta)"
        )
    base = _load_yaml(args.base)
    meta = _load_yaml(str(meta_path))
    providers_dir = args.rules_dir or str(meta_path.parent / "AI-Rules")
    out_path = os.path.abspath(args.out)
    out_dir = os.path.dirname(out_path)
    try:
        mapping = parse_target_map(args.map)
        merged, report = merge_profile(
            base,
            meta,
            target=args.target,
            mapping=mapping,
            providers_dir=providers_dir,
            output_dir=out_dir,
            rules_position=args.rules_position,
        )
    except ValueError as exc:
        raise SystemExit(f"merge: {exc}") from exc
    os.makedirs(out_dir, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("# merged by ai-rulec\n")
        yaml.safe_dump(
            merged,
            fh,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        )
    report["output"] = out_path
    report["providers_dir"] = os.path.abspath(providers_dir)

    mihomo, mihomo_hint = paths.mihomo_binary(args.mihomo)
    if not mihomo:
        report["warnings"] = [*(report.get("warnings") or []), mihomo_hint]
    if mihomo:
        proc = subprocess.run(
            [mihomo, "-t", "-f", out_path],
            capture_output=True,
            text=True,
        )
        report["mihomo"] = {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "output": (proc.stdout + proc.stderr).strip()[-2000:],
        }
    else:
        report["mihomo"] = {
            "ok": None,
            "warning": f"runtime validation skipped: {mihomo_hint}",
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["mihomo"]["ok"] is not False else 1


def _discover(args: argparse.Namespace) -> int:
    result = discover_profiles(extra=args.root)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    profiles = result["profiles"]
    if not profiles:
        print("no mihomo/FlClash profiles found")
        for error in result["errors"]:
            print(f"  error: {error['path']}: {error['error']}")
        return 1
    for profile in profiles:
        managed = " managed" if profile["managed"] else ""
        active = " active" if profile.get("active") else ""
        print(f"{profile['path']}  [{profile['kind']}{active}{managed}]")
        print(
            "  "
            f"proxies={profile['proxies']} groups={profile['proxy_groups']} "
            f"rules={profile['rules']} target={profile['target_hint']}"
        )
    if result["errors"]:
        print(f"errors: {len(result['errors'])}")
    return 0


def _runtime_proxy_for_profile(profile_path: str, value: str | None) -> str | None:
    """Resolve verified-apply's probe route without guessing another profile."""
    if value == "direct":
        return None
    if value and value != "auto":
        return value
    data = _load_yaml(profile_path)
    return proxy_url_from_config(data)


def _runtime_exit_code(report: dict[str, Any]) -> int:
    verification = report.get("runtime_verification") or {}
    return 1 if verification.get("status") == "fail" else 0


def _run_runtime_verification(
    args: argparse.Namespace,
    report: dict[str, Any],
    *,
    meta_path: Path,
    before: dict[str, Any],
    proxy_url: str | None,
    checks: list[dict[str, Any]],
) -> dict[str, Any]:
    if args.runtime_wait > 0:
        time.sleep(args.runtime_wait)
    after = capture_sample(
        proxy_url=proxy_url,
        checks=checks,
        timeout=args.runtime_timeout,
    )
    comparison = compare_samples(before, after)
    verification: dict[str, Any] = {
        **comparison,
        "proxy": redact_url(proxy_url) if proxy_url else "direct",
        "before": before,
        "after": after,
        "rollback_command": rollback_command(report),
    }
    limitations: list[str] = []
    if args.no_reload:
        limitations.append("core reload disabled; after sample may not exercise the new rules")
    else:
        core_reload = report.get("core_reload") or {}
        if not core_reload.get("reloaded"):
            reason = core_reload.get("reason") or "core reload result unavailable"
            limitations.append(f"core was not reloaded ({reason}); after sample may not exercise the new rules")
    if limitations:
        verification["limitations"] = limitations
        if verification.get("status") == "ok":
            verification["status"] = "warning"
            verification["ok"] = True

    if args.auto_rollback and verification.get("regressions"):
        backup = report.get("backup") or {}
        if not backup.get("profile"):
            verification["auto_rollback"] = {
                "ok": False,
                "error": "no profile backup was created; cannot auto-rollback",
            }
        else:
            try:
                restore_report = restore_profile(
                    report["profile"],
                    backup_path=backup.get("profile"),
                    rules_backup=backup.get("rules"),
                    restore_rules=bool(backup.get("rules")),
                    verify_mihomo=args.mihomo,
                )
                rollback_result: dict[str, Any] = {
                    "ok": True,
                    "restored_from": restore_report.get("restored_from"),
                    "rules_restored_from": restore_report.get("rules_restored_from"),
                }
                if not args.no_reload:
                    from .profile import reload_core_for_profile

                    rollback_result["core_reload"] = reload_core_for_profile(report["output"])
                verification["auto_rollback"] = rollback_result
                if args.runtime_wait > 0:
                    time.sleep(args.runtime_wait)
                verification["after_rollback"] = capture_sample(
                    proxy_url=proxy_url,
                    checks=checks,
                    timeout=args.runtime_timeout,
                )
                rollback_result["after_rollback_summary"] = verification["after_rollback"].get(
                    "summary"
                )
            except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                verification["auto_rollback"] = {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }

    history = history_path_for_meta(meta_path)
    verification["history"] = str(history)
    record = {
        "type": "verified-apply",
        "checked_at": runtime_now(),
        "profile": report.get("profile"),
        "output": report.get("output"),
        "proxy": verification["proxy"],
        "status": verification["status"],
        "apply": {
            "groups_added": report.get("groups_added"),
            "groups_replaced": report.get("groups_replaced"),
            "rules_added": report.get("rules_added"),
            "rules_removed": report.get("rules_removed"),
            "providers_added": report.get("providers_added"),
            "providers_replaced": report.get("providers_replaced"),
        },
        "backup": report.get("backup") or {},
        "rollback_command": verification.get("rollback_command"),
        "regressions": verification.get("regressions") or [],
        "improvements": verification.get("improvements") or [],
        "changed": verification.get("changed") or [],
        "before": before,
        "after": after,
    }
    if verification.get("limitations"):
        record["limitations"] = verification["limitations"]
    if verification.get("auto_rollback"):
        record["auto_rollback"] = verification["auto_rollback"]
    if verification.get("after_rollback"):
        record["after_rollback"] = verification["after_rollback"]
    try:
        append_history(history, record)
    except OSError as exc:
        verification["history_error"] = f"{type(exc).__name__}: {exc}"
    return verification


def _apply(args: argparse.Namespace) -> int:
    profile = args.profile
    if args.latest and not profile:
        profile = _latest_profile(
            discover_profiles(extra=args.profile_root), "apply"
        )
    if not profile:
        raise SystemExit("apply: pass a profile path or --latest")
    meta_path = paths.resolve_meta(args.meta)
    if not meta_path.is_file():
        raise SystemExit(
            f"apply: {meta_path} not found; run 'ai-rulec build' (or pass --meta)"
        )

    verify_runtime = bool(args.verify_runtime or args.auto_rollback)
    runtime_before = None
    runtime_proxy = None
    runtime_checks = None
    runtime_skip_reason = None
    if verify_runtime:
        if args.runtime_timeout <= 0:
            raise SystemExit("apply: --runtime-timeout must be greater than 0")
        if args.runtime_wait < 0:
            raise SystemExit("apply: --runtime-wait must be >= 0")
        if args.auto_rollback and args.no_backup:
            raise SystemExit("apply: --auto-rollback requires backups; remove --no-backup")
        try:
            runtime_checks = resolve_checks(args.runtime_check)
        except ValueError as exc:
            raise SystemExit(f"apply: {exc}") from exc
        if args.dry_run:
            runtime_skip_reason = "dry-run does not change the runtime"
        elif args.out:
            runtime_skip_reason = "--out writes a copy rather than the live profile"
        else:
            try:
                runtime_proxy = _runtime_proxy_for_profile(profile, args.runtime_proxy)
            except (OSError, yaml.YAMLError) as exc:
                raise SystemExit(f"apply: cannot read profile for runtime proxy: {exc}") from exc
            runtime_before = capture_sample(
                proxy_url=runtime_proxy,
                checks=runtime_checks,
                timeout=args.runtime_timeout,
            )

    try:
        report = apply_profile(
            profile,
            str(meta_path),
            out_path=args.out,
            target=args.target,
            mapping=parse_target_map(args.map),
            rules_dir=args.rules_dir,
            preserve_existing_proxies=not args.reset_proxies,
            rules_position="before-match" if args.rules_last else "top",
            backup=not args.no_backup,
            copy_rules=not args.no_copy_rules,
            repair_cache=not args.no_repair_cache,
            verify_mihomo=args.mihomo,
            dry_run=args.dry_run,
        )
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"apply: {exc}") from exc

    if not args.dry_run and not args.no_reload:
        from .profile import reload_core_for_profile

        report["core_reload"] = reload_core_for_profile(report["output"])

    if verify_runtime:
        if runtime_before is None:
            report["runtime_verification"] = {
                "status": "skipped",
                "ok": True,
                "reason": runtime_skip_reason or "runtime baseline unavailable",
            }
        else:
            report["runtime_verification"] = _run_runtime_verification(
                args,
                report,
                meta_path=meta_path,
                before=runtime_before,
                proxy_url=runtime_proxy,
                checks=runtime_checks or [],
            )
    exit_code = _runtime_exit_code(report)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return exit_code
    print(f"profile: {report['profile']}")
    print(f"output:  {report['output']}")
    if report.get("dry_run"):
        print("dry-run: no files written")
    print(
        "groups:  "
        f"+{report['groups_added']} ~{report['groups_replaced']}  "
        f"rules: +{report['rules_added']} -{report['rules_removed']}  "
        f"providers: +{report['providers_added']} ~{report['providers_replaced']}"
    )
    if report.get("backup"):
        for name, path in report["backup"].items():
            print(f"backup {name}: {path}")
    if report.get("rules_copied") is not None:
        print(f"rules copied: {report['rules_copied']}")
    mihomo = report.get("mihomo")
    mihomo_warning = None
    if mihomo:
        mihomo_warning = mihomo.get("warning")
        if mihomo.get("ok") is None:
            print(f"mihomo: skipped ({mihomo_warning})")
        else:
            print(f"mihomo: {'ok' if mihomo['ok'] else 'failed'}")
    printed_warnings = {str(mihomo_warning)} if mihomo_warning else set()
    for warning in report.get("warnings") or []:
        if str(warning) not in printed_warnings:
            print(f"warning: {warning}")
            printed_warnings.add(str(warning))
    reload = report.get("core_reload")
    if reload:
        if reload.get("reloaded"):
            print(f"core:    reloaded via {reload['controller']}")
        else:
            print(f"core:    reload skipped ({reload.get('reason')})")
    runtime = report.get("runtime_verification")
    if runtime:
        if runtime.get("status") == "skipped":
            print(f"runtime: verification skipped ({runtime.get('reason')})")
        else:
            regressions = runtime.get("regressions") or []
            improvements = runtime.get("improvements") or []
            changed = runtime.get("changed") or []
            before_summary = (runtime.get("before") or {}).get("summary") or {}
            after_summary = (runtime.get("after") or {}).get("summary") or {}
            print(
                "runtime: "
                f"{runtime.get('status')}  regressions={len(regressions)} "
                f"improvements={len(improvements)}  changed={len(changed)}  "
                f"checks={after_summary.get('ok', 0)}/{after_summary.get('total', 0)}"
                f" (before {before_summary.get('ok', 0)}/{before_summary.get('total', 0)})"
                f"  time={(runtime.get('after') or {}).get('latency_ms', 0)}ms"
                f" (before {(runtime.get('before') or {}).get('latency_ms', 0)}ms)"
            )
            for item in regressions:
                print(
                    "regression: "
                    f"{item.get('id')} {item.get('before_status') or item.get('before_error') or 'ok'}"
                    " -> "
                    f"{item.get('after_status') or item.get('after_error') or 'failed'}"
                )
            for limitation in runtime.get("limitations") or []:
                print(f"runtime warning: {limitation}")
            if runtime.get("history"):
                print(f"runtime history: {runtime['history']}")
            if runtime.get("history_error"):
                print(f"warning: runtime history: {runtime['history_error']}")
            rollback = runtime.get("auto_rollback")
            if rollback:
                if rollback.get("ok"):
                    post = rollback.get("after_rollback_summary") or {}
                    suffix = ""
                    if post:
                        suffix = f" (after-rollback checks {post.get('ok', 0)}/{post.get('total', 0)})"
                    print(f"auto-rollback: restored {rollback.get('restored_from')}{suffix}")
                else:
                    print(f"auto-rollback: failed ({rollback.get('error')})")
            elif runtime.get("status") == "fail" and runtime.get("rollback_command"):
                print("rollback:")
                print(f"  {runtime['rollback_command']}")
    return exit_code


def _built_services(outdir: str) -> list[str]:
    """Service ids from the last build, so pack output patches every service."""
    coverage_path = os.path.join(outdir, "coverage.json")
    try:
        with open(coverage_path, encoding="utf-8") as fh:
            return sorted(json.load(fh).get("services", {}))
    except (OSError, json.JSONDecodeError):
        return []


def _pack_groups(outdir: str) -> dict[str, str]:
    """service -> <PREFIX>-<service> for the packs recorded by the last build."""
    from .packs import PackError, load_packs

    names: list[str] | None = None
    try:
        with open(os.path.join(outdir, "lock.json"), encoding="utf-8") as fh:
            names = sorted(json.load(fh).get("packs") or {}) or None
    except (OSError, json.JSONDecodeError):
        names = None
    try:
        services, packs = load_packs(names, registry_path=defaults.resolve("packs"))
    except PackError:
        return {}
    return {
        service: f"{packs[item['pack']]['prefix']}-{service}"
        for service, item in services.items()
    }


def _surge(args: argparse.Namespace) -> int:
    from .surge import apply_surge

    args.out = str(paths.resolve_out(args.out))
    if args.services_file:
        services = list(
            _load_yaml(defaults.resolve("services", args.services_file)).get(
                "services", {}
            )
        )
    else:
        services = _built_services(args.out) or list(
            _load_yaml(defaults.resolve("services")).get("services", {})
        )
    if not services:
        raise SystemExit("surge: no services (pass --services-file or build first)")

    profile = args.profile
    if not profile:
        discovered = discover_surge_profiles()
        if not discovered:
            raise SystemExit("surge: no Surge profile found; pass a path")
        profile = discovered[0]["path"]

    lists_dir = args.lists_dir or os.path.join(args.out, "surge", "AI-Rules")
    if not os.path.isdir(lists_dir):
        raise SystemExit(f"surge: {lists_dir} not found; run build --formats surge")

    try:
        report = apply_surge(
            profile,
            services,
            lists_dir=lists_dir,
            target=args.target,
            mapping=parse_target_map(args.map),
            rules_position="before-final" if args.rules_last else "top",
            dry_run=args.dry_run,
            backup=not args.no_backup,
            groups=_pack_groups(args.out),
        )
    except (ValueError, OSError) as exc:
        raise SystemExit(f"surge: {exc}") from exc

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"profile: {report['profile']}")
        print(f"target:  {report['target']}")
        print(
            f"groups:  -{report['groups_removed']} +{report['groups_added']}  "
            f"rules: +{report['rules_added']} ({report['rules_position']})"
        )
        if report.get("backup"):
            print(f"backup:  {report['backup']}")
        if report.get("lists_copied") is not None:
            print(f"lists:   {report['lists_copied']} copied to {report['rules_dir']}")
        check = report.get("check") or {}
        print(f"surge-cli: {check.get('status', 'skipped')}")
        if report.get("dry_run"):
            print("dry-run: no files written")
    return 0 if report["ok"] else 1


def _singbox(args: argparse.Namespace) -> int:
    from .singbox import apply_singbox, discover_configs

    args.out = str(paths.resolve_out(args.out))
    if args.services_file:
        services = list(
            _load_yaml(defaults.resolve("services", args.services_file)).get(
                "services", {}
            )
        )
    else:
        services = _built_services(args.out) or list(
            _load_yaml(defaults.resolve("services")).get("services", {})
        )
    if not services:
        raise SystemExit("singbox: no services (pass --services-file or build first)")

    config = args.config
    if not config:
        discovered = discover_configs()
        if not discovered:
            raise SystemExit("singbox: no sing-box/Hiddify config found; pass a path")
        config = discovered[0]["path"]

    lists_dir = args.lists_dir or os.path.join(args.out, "singbox", "AI-Rules")
    if not os.path.isdir(lists_dir):
        raise SystemExit(f"singbox: {lists_dir} not found; run build --formats sing-box")

    try:
        report = apply_singbox(
            config,
            services,
            lists_dir=lists_dir,
            rules_dir=args.rules_dir,
            target=args.target,
            mapping=parse_target_map(args.map),
            absolute_paths=args.absolute_paths,
            dry_run=args.dry_run,
            backup=not args.no_backup,
            groups=_pack_groups(args.out),
        )
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"singbox: {exc}") from exc

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"config:   {report['config']}")
        print(f"target:   {report['target']} ({report['target_source']})")
        print(
            f"outbounds: -{report['outbounds_removed']} +{report['outbounds_added']}  "
            f"rule-sets: +{report['rule_sets_added']}  rules: +{report['rules_added']}"
        )
        if report.get("rules_copied") is not None:
            print(f"rules:    {report['rules_copied']} copied to {report['rules_dir']}")
        if report.get("backup"):
            print(f"backup:   {report['backup']}")
        check = report.get("check") or {}
        extra = f" (sanitized {len(check.get('sanitized') or [])})" if check.get("sanitized") else ""
        print(f"sing-box: {check.get('status', 'skipped')}{extra}")
        if report.get("dry_run"):
            print("dry-run: no files written")
    return 0 if report["ok"] else 1


def _singbox_watch(args: argparse.Namespace) -> int:
    from .singbox_watch import watch as watch_singbox

    args.out = str(paths.resolve_out(args.out))
    if args.services_file:
        services = list(
            _load_yaml(defaults.resolve("services", args.services_file)).get(
                "services", {}
            )
        )
    else:
        services = _built_services(args.out) or list(
            _load_yaml(defaults.resolve("services")).get("services", {})
        )
    if not services:
        raise SystemExit("singbox-watch: no services (pass --services-file or build first)")

    lists_dir = args.lists_dir or os.path.join(args.out, "singbox", "AI-Rules")
    if not os.path.isdir(lists_dir):
        raise SystemExit(f"singbox-watch: {lists_dir} not found; run build --formats sing-box")

    return watch_singbox(
        args.config,
        services,
        lists_dir=lists_dir,
        rules_dir=args.rules_dir,
        target=args.target,
        mapping=parse_target_map(args.map),
        interval=args.interval,
        once=args.once,
        dry_run=args.dry_run,
        backup=not args.no_backup,
        force=args.force,
        state_path=args.state,
        json_output=args.json,
        groups=_pack_groups(args.out),
    )


def _rollback(args: argparse.Namespace) -> int:
    profile = args.profile
    if args.latest and not profile:
        profile = _latest_profile(
            discover_profiles(extra=args.profile_root), "rollback"
        )
    if not profile:
        raise SystemExit("rollback: pass a profile path or --latest")

    if args.list:
        result = list_backups(profile)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        print(f"profile: {profile}")
        for kind in ("profile", "rules"):
            backups = result[kind]
            print(f"{kind} backups: {len(backups)}")
            for path in backups:
                print(f"  {path}")
        return 0

    try:
        report = restore_profile(
            profile,
            backup_path=args.backup,
            rules_backup=args.rules_backup,
            restore_rules=not args.no_rules,
            verify_mihomo=args.mihomo,
            dry_run=args.dry_run,
        )
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"rollback: {exc}") from exc

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(f"profile:  {report['profile']}")
    print(f"restored: {report['restored_from']}")
    if report.get("rules_restored_from"):
        print(f"rules:    {report['rules_restored_from']}")
    elif args.no_rules:
        print("rules:    skipped")
    else:
        print("rules:    no backup found; left unchanged")
    if report.get("dry_run"):
        print("dry-run: no files written")
    mihomo = report.get("mihomo")
    if mihomo:
        if mihomo.get("ok") is None:
            print(f"mihomo: skipped ({mihomo.get('warning')})")
        else:
            print(f"mihomo: {'ok' if mihomo['ok'] else 'failed'}")
    for name, path in report.get("backup", {}).items():
        print(f"backup {name}: {path}")
    return 0


def _doctor(args: argparse.Namespace) -> int:
    profile = args.profile
    if args.latest and not profile:
        profile = _latest_profile(
            discover_profiles(extra=args.profile_root), "doctor"
        )
    if not profile:
        raise SystemExit("doctor: pass a profile path or --latest")

    try:
        report = doctor_profile(
            profile,
            rules_dir=args.rules_dir,
            fix=args.fix,
            dry_run=args.dry_run,
        )
    except (ValueError, OSError) as exc:
        raise SystemExit(f"doctor: {exc}") from exc

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    cache = report.get("cache") or {}
    summary = cache.get("summary") or {}
    print(f"profile: {report['profile']}")
    print(f"config:  {report.get('config')}")
    print(f"rules:   {report.get('rules_dir')}")
    print(
        "cache:   "
        f"{summary.get('ok', 0)}/{summary.get('managed', 0)} ok, "
        f"{summary.get('missing', 0)} missing, "
        f"{summary.get('mismatch', 0)} mismatch"
    )
    if report.get("repair"):
        repair = report["repair"]
        print(f"repaired: {len(repair.get('repaired', []))}")
        if repair.get("dry_run"):
            print("dry-run: no files written")
    for warning in report.get("warnings", []):
        print(f"warning: {warning}")
    for error in report.get("errors", []):
        print(f"error:   {error}")
    return 0 if report["ok"] else 1


def _watch(args: argparse.Namespace) -> int:
    profile = args.profile
    # --latest means "whichever profile the client has selected now".  The
    # watcher resolves that every cycle, so switching profiles in the client
    # does not leave it pinned to a stale subscription.
    follow_active = bool(args.latest and not profile)
    if follow_active:
        profile = _latest_profile(
            discover_profiles(extra=args.profile_root), "watch"
        )
    if not profile:
        raise SystemExit("watch: pass a profile path or --latest")

    try:
        result = watch_config(
            profile,
            follow_active=follow_active,
            meta_path=str(paths.resolve_meta(args.meta)) if args.reapply else None,
            target=args.target,
            mapping=parse_target_map(args.map),
            rules_dir=args.rules_dir,
            mihomo_path=args.mihomo,
            fix_cache=args.fix_cache,
            reapply=args.reapply,
            dry_run=args.dry_run,
            state_path=args.state,
            settle=args.settle,
            interval=args.interval,
            once=args.once,
            json_output=args.json,
            agents_path=defaults.resolve("agents", args.agents),
            agent_names=args.agent or None,
            check_agent_health=args.health,
            agents_interval=args.agents_interval,
            agents_timeout=args.agents_timeout,
            learn_domains=args.learn,
            learn_timeout=args.learn_timeout,
        )
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"watch: {exc}") from exc
    except KeyboardInterrupt:
        return 0

    if not args.once:
        return 0
    if result is None:
        return 0
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"profile: {result.get('profile')}")
        print(f"config:  {result.get('config')}")
        print(f"action:  {result.get('action')}")
        print(f"ok:      {result.get('ok')}")
        cache = result.get("cache") or {}
        summary = cache.get("summary") or {}
        if summary:
            print(
                "cache:   "
                f"{summary.get('ok', 0)}/{summary.get('managed', 0)} ok, "
                f"{summary.get('missing', 0)} missing, "
                f"{summary.get('mismatch', 0)} mismatch"
            )
        if result.get("restart_required"):
            print(f"restart: required ({result.get('restart_reason')})")
        health = result.get("health") or {}
        if health.get("skipped"):
            print(f"agents:  skipped ({health['skipped']})")
        elif health.get("error"):
            print(f"agents:  error ({health['error']})")
        elif health.get("pending") and not health.get("summary"):
            print("agents:  pending (first sweep still running)")
        elif health.get("summary"):
            summary_h = health["summary"]
            print(
                "agents:  "
                f"{summary_h.get('ok', 0)} ok, "
                f"{summary_h.get('degraded', 0)} degraded, "
                f"{summary_h.get('down', 0)} down  via {health.get('proxy') or 'direct'}"
            )
            if health.get("down_agents"):
                print("down:    " + ", ".join(health["down_agents"]))
        learn = result.get("learn") or {}
        learned_count = int(learn.get("candidates") or 0)
        if learned_count:
            print(f"learned: {learned_count} candidates")
        for warning in result.get("warnings") or []:
            print(f"warning: {warning}")
        for error in result.get("errors") or []:
            print(f"error:   {error}")
    return 0 if result.get("ok") else 1


def _learn(args: argparse.Namespace) -> int:
    """Show the human-review domain suggestions produced by watch."""
    out_dir = paths.resolve_out(args.out)
    path = out_dir / LEARNED_FILE
    report = read_suggestions(path)
    if report is None:
        report = {
            "version": 1,
            "generated_at": None,
            "config": None,
            "controller": None,
            "configured": False,
            "available": False,
            "reason": f"{path} not found; run ai-rulec watch first",
            "summary": {
                "candidates": 0,
                "new_candidates": 0,
                "samples": 0,
                "connections_seen": 0,
                "last_connections": 0,
                "last_fallback": 0,
                "last_candidates": 0,
                "last_covered_chain": 0,
                "last_covered_domain": 0,
                "last_ignored": 0,
                "last_process_present": 0,
                "last_process_matched": 0,
                "last_process_evidence": 0,
            },
            "candidates": [],
        }
        missing = True
    else:
        missing = False

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if missing else 0

    if missing:
        print(f"learn:   unavailable ({report['reason']})")
        return 1
    if not report.get("available"):
        print(f"learn:   unavailable ({report.get('reason') or 'external-controller not available'})")
    candidates = [item for item in report.get("candidates") or [] if isinstance(item, dict)]
    catalog = merge_adopted_services(
        load_service_catalog(),
        load_adoptions(adopted_path_for_out(out_dir)),
    )
    coverage_counts = annotate_candidates(candidates, catalog)
    active = [
        item
        for item in candidates
        if not item.get("covered") and not item.get("stale_evidence")
    ]
    count = len(active)
    covered_note = f" (+{coverage_counts['covered']} already covered)" if coverage_counts["covered"] else ""
    stale_note = f" (+{coverage_counts['stale']} stale evidence)" if coverage_counts.get("stale") else ""
    print(f"learned: {count} candidates{covered_note}{stale_note}")
    print(f"file:    {path}")
    if report.get("controller"):
        print(f"api:     {report['controller']}")
    for item in active:
        services = ",".join(item.get("services") or []) or "-"
        evidence = "+".join(str(kind) for kind in item.get("evidence") or [] if kind)
        processes = ",".join(str(process) for process in (item.get("processes") or [])[:2])
        details = ""
        if evidence:
            details += f" via={evidence}"
        if processes:
            details += f" proc={processes}"
        print(
            f"  {item.get('domain'):<42} {services:<14} "
            f"count={item.get('count', 0):<4} last={item.get('last_seen') or '-'}{details}"
        )
    if count:
        print("review these candidates before adding them to services.yaml; nothing was changed")
    if getattr(args, "snippet", False) and count:
        from .learn import render_snippet

        catalog = merge_adopted_services(
            load_service_catalog(),
            load_adoptions(adopted_path_for_out(out_dir)),
        )
        fragment = render_snippet(report, catalog)
        print()
        if fragment:
            print("# --- paste into services.yaml ------------------------------------------")
            print("# config/services.yaml REPLACES the bundled default as a whole file;")
            print("# merge these entries under each service's existing known_domains list.")
            print("# The hosts are verbatim observations; widening to the apex is your call")
            print("# (never widen a shared-CDN/cloud apex). Then rebuild + re-apply.")
            print(fragment, end="")
        else:
            print("snippet: nothing new; every candidate is already covered by known_domains")
    return 0


def _devprobe(args: argparse.Namespace) -> int:
    from .devprobe import probe_all
    from .packs import PackError, load_packs

    registry = defaults.resolve("packs", args.packs)
    names = None if args.pack == "all" else [p for p in args.pack.split(",")]
    try:
        services, packs = load_packs(names, registry_path=registry)
    except PackError as exc:
        raise SystemExit(f"devprobe: {exc}") from exc
    report = probe_all(
        services,
        args.service or None,
        proxy_url=_probe_proxy(args.proxy),
        timeout=args.timeout,
        workers=args.workers,
    )
    report["packs"] = {
        pack_id: entry.get("display_name") for pack_id, entry in packs.items()
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1
    print(f"proxy:  {report['proxy'] or 'direct'}")
    print(f"{'SERVICE':<16} {'STATUS':<9} {'CHECKS':<7} REASON")
    for name, item in report["services"].items():
        checks_list = item.get("checks") or []
        ok_count = sum(1 for check in checks_list if check.get("ok"))
        reason = ", ".join(item.get("required_failed") or [])
        if not reason:
            reason = ", ".join(item.get("optional_failed") or [])
        print(
            f"{name:<16} {item['status']:<9} "
            f"{ok_count}/{len(checks_list):<5} {reason or '-'}"
        )
    summary = report["summary"]
    print(
        f"\nsummary: {summary['ok']} ok, {summary['degraded']} degraded, "
        f"{summary['down']} down, {summary['skipped']} skipped"
    )
    return 0 if report["ok"] else 1


def _agent_context(args: argparse.Namespace) -> int:
    profile = args.profile
    discovery_note = None
    picked_active = None
    if args.latest and not profile:
        discovered = discover_profiles(extra=args.profile_root)
        picked = pick_profile(discovered["profiles"])
        if picked is not None:
            profile = str(picked["path"])
            picked_active = bool(picked.get("active"))
        else:
            discovery_note = "no profiles discovered; returning build/runtime context only"

    proxy_url = _health_proxy(args.proxy) if args.refresh_health else None
    try:
        context = build_agent_context(
            profile,
            out=args.out,
            meta=args.meta,
            state_path=args.state,
            agents_path=args.agents,
            agent_names=args.agent or None,
            proxy_url=proxy_url,
            refresh_health=args.refresh_health,
            include_learned_domains=args.include_learned_domains,
            profile_active=picked_active,
            timeout=args.timeout,
            workers=args.workers,
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise SystemExit(f"agent-context: {exc}") from exc
    if discovery_note:
        context["notes"] = [*(context.get("notes") or []), discovery_note]
    print(json.dumps(context, ensure_ascii=False, indent=2, sort_keys=True))
    profile_error = (context.get("profile") or {}).get("error")
    return 1 if args.profile and profile_error else 0


def _agent_plan(args: argparse.Namespace) -> int:
    profile = args.profile
    if args.latest and not profile:
        profile = _latest_profile(
            discover_profiles(extra=args.profile_root), "agent-plan"
        )
    if not profile:
        raise SystemExit("agent-plan: pass --profile PATH or --latest")
    if args.plan_command == "execute" and args.yes and args.dry_run:
        raise SystemExit("agent-plan execute: --yes and --dry-run are mutually exclusive")

    try:
        plan = load_plan(args.plan)
    except ValueError as exc:
        failure = {
            "schema_version": 1,
            "kind": "ai-rulec-plan-validation" if args.plan_command == "validate" else "ai-rulec-plan-execution",
            "valid": False,
            "ok": False,
            "errors": [str(exc)],
        }
        print(json.dumps(failure, ensure_ascii=False, indent=2, sort_keys=True))
        return 1

    meta_path = paths.resolve_meta(args.meta)
    if args.plan_command == "validate":
        report, _action = validate_plan(plan, profile_path=profile, meta_path=meta_path)
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if report["valid"] else 1

    report = execute_plan(
        plan,
        profile_path=profile,
        meta_path=meta_path,
        yes=bool(args.yes),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report.get("ok") else 1


def _runtime_trends_limit(value: str) -> int:
    try:
        limit = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if not 1 <= limit <= RUNTIME_TRENDS_MAX_LIMIT:
        raise argparse.ArgumentTypeError(f"must be between 1 and {RUNTIME_TRENDS_MAX_LIMIT}")
    return limit


def _runtime_trends(args: argparse.Namespace) -> int:
    meta_path = (
        paths.resolve_meta(args.meta)
        if args.meta
        else paths.resolve_out(args.out) / "mihomo-meta.yaml"
    )
    trends = load_trends(history_path_for_meta(meta_path), limit=args.limit)
    if args.json:
        print(json.dumps(trends, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render_runtime_trends(trends))
    return 1 if trends.get("error") else 0


def _agent_init(args: argparse.Namespace) -> int:
    try:
        if not args.output:
            sys.stdout.write(render_instructions(args.target))
            return 0
        report = write_instructions(args.target, args.output, force=args.force)
    except IntegrationError as exc:
        raise SystemExit(f"agent-init: {exc}") from exc
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"wrote: {report['path']}")
        print(install_hint(args.target, report["path"]))
    return 0


def _status(args: argparse.Namespace) -> int:
    profile = args.profile
    if args.latest and not profile:
        profile = _latest_profile(
            discover_profiles(extra=args.profile_root), "status"
        )
    if not profile:
        raise SystemExit("status: pass a profile path or --latest")

    try:
        proxy_url = None
        if args.health:
            # Pass the resolved route through even when the port is closed so
            # profile_status can report "skipped" instead of falling back to
            # a direct sweep that only measures timeouts.
            proxy_url = _health_proxy(args.proxy)
        report = profile_status(
            profile,
            state_path=args.state,
            agents_path=defaults.resolve("agents", args.agents),
            agent_names=args.agent or None,
            proxy_url=proxy_url,
            check_agents_run=args.health,
            timeout=args.timeout,
            workers=args.workers,
            egress_policies=load_egress_policies(paths.resolve_meta(args.meta)),
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise SystemExit(f"status: {exc}") from exc

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    info = report["profile_info"]
    cache = report.get("cache") or {}
    summary = cache.get("summary") or {}
    watch = report.get("watch") or {}
    print(f"profile: {report['profile']}")
    print(f"config:  {report.get('config')}")
    print(
        "groups:  "
        f"{info.get('proxy_groups', 0)} "
        f"(AI: {', '.join(info.get('ai_groups') or []) or 'none'})"
    )
    print(
        "rules:   "
        f"{info.get('rules', 0)}  providers: {info.get('providers', 0)}"
    )
    print(
        "cache:   "
        f"{summary.get('ok', 0)}/{summary.get('managed', 0)} ok, "
        f"{summary.get('missing', 0)} missing, "
        f"{summary.get('mismatch', 0)} mismatch"
    )
    print(
        f"port:    {report.get('port')} "
        f"{'open' if report.get('port_open') else 'closed'}"
    )
    if watch.get("exists"):
        age = watch.get("age_seconds")
        seen = f"seen {age}s ago" if age is not None else "no heartbeat"
        stale = ", STALE" if watch.get("stale") else ""
        print(
            f"watch:   {watch.get('last_action')} at {watch.get('last_run')} "
            f"(ok={watch.get('last_ok')}, {seen}{stale})"
        )
    else:
        print("watch:   no state")
    print(
        "backups: "
        f"profile={report['backups']['profile']} "
        f"rules={report['backups']['rules']}"
    )
    health = report.get("health")
    if health:
        if health.get("skipped"):
            print(f"agents:  skipped ({health['skipped']})")
        elif health.get("error"):
            print(f"agents:  error ({health['error']})")
        else:
            summary = health.get("summary") or {}
            print(
                f"agents:  {summary.get('ok', 0)} ok, "
                f"{summary.get('degraded', 0)} degraded, "
                f"{summary.get('down', 0)} down  via {health.get('proxy') or 'direct'}"
            )
            for item in health.get("agents") or []:
                mark = {"ok": "+", "degraded": "~", "down": "x"}.get(
                    item["status"], "?"
                )
                print(
                    f"  {mark} {item['name']:<14} {item['status']:<9} "
                    f"{item.get('reason') or '-'}"
                )
    print(f"ok:      {report['ok']}")
    for warning in report.get("warnings", []):
        print(f"warning: {warning}")
    for error in report.get("errors", []):
        print(f"error:   {error}")
    return 0 if report["ok"] else 1


def _render_consistency(report: dict[str, Any]) -> None:
    baseline = report.get("baseline") or {}
    geo = baseline.get("geo") or {}
    print(f"proxy:   {report.get('proxy') or 'direct'}")
    if baseline.get("ip"):
        where = f"{geo.get('country', '?')} {geo.get('timezone', '')}".strip()
        print(f"baseline: {baseline['ip']}  ({where})")
    else:
        print(f"baseline: unknown ({baseline.get('error') or 'no answer'})")
    print(f"{'CHECK':<10} {'STATUS':<8} DETAIL")
    for name, check in (report.get("checks") or {}).items():
        status = check.get("status", "unknown")
        if name == "exit":
            divergent = [
                f"{item['service']}({item.get('reason')})"
                for item in check.get("services", [])
                if item.get("status") == "fail"
            ]
            detail = "; ".join(divergent) if divergent else "exits agree per service"
        elif name == "ipv6":
            detail = check.get("note") or "-"
        elif name == "dns":
            detail = (
                f"resolver {check.get('resolver_ip')} in {check.get('resolver_country')}"
                f" vs exit {check.get('exit_country')}"
                if check.get("resolver_ip") and check.get("resolver_country")
                else check.get("error") or "unknown"
            )
        else:
            detail = (
                f"local {check.get('local_offset')}s vs exit {check.get('exit_offset')}s"
                f" ({check.get('exit_timezone')})"
                if check.get("exit_offset") is not None
                else check.get("error") or "unknown"
            )
        print(f"{name:<10} {status:<8} {detail}")
    summary = report.get("summary") or {}
    print(
        f"summary: {summary.get('ok', 0)} ok, {summary.get('warning', 0)} warning, "
        f"{summary.get('fail', 0)} fail, {summary.get('unknown', 0)} unknown"
    )


def _health_consistency(args: argparse.Namespace) -> int:
    try:
        services = load_services(defaults.resolve("services", getattr(args, "services", None)))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise SystemExit(f"health: {exc}") from exc
    if args.proxy == "direct":
        proxy_url = None
    elif args.proxy == "auto":
        proxy_url = resolve_proxy_url()
    else:
        proxy_url = args.proxy
    raw = str(args.consistency or "all")
    checks = None if raw in ("", "all") else [part.strip() for part in raw.split(",") if part.strip()]
    try:
        report = audit_consistency(
            services,
            proxy_url=proxy_url,
            timeout=min(float(args.timeout), 2.0),
            # The trace fan-out is one probe per catalog domain; the agent
            # sweep's default of 6 workers would serialize ~100 probes into
            # half a minute of waiting on blackholed hosts.
            workers=max(int(args.workers), 16),
            checks=checks,
        )
    except ValueError as exc:
        raise SystemExit(f"health: {exc}") from exc
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _render_consistency(report)
    return 0 if report["ok"] else 1


def _health(args: argparse.Namespace) -> int:
    if getattr(args, "consistency", None) is not None:
        return _health_consistency(args)
    try:
        agents = load_agents(defaults.resolve("agents", args.agents))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise SystemExit(f"health: {exc}") from exc

    if args.list:
        for name, agent in agents.items():
            print(
                f"{name:<16} {agent['display_name']:<20} "
                f"service={agent.get('service') or '-':<12} "
                f"checks={len(agent['checks'])}"
            )
        return 0

    names = args.agent or list(agents)
    if args.proxy == "direct":
        proxy_url = None
    elif args.proxy == "auto":
        proxy_url = resolve_proxy_url()
    else:
        proxy_url = args.proxy

    skip = proxy_skip(proxy_url)
    if skip:
        # Never switch routes behind the user's back: a resolved-but-dead proxy
        # means the client is closed, and a direct sweep would report timeouts
        # that say nothing about the agents.
        report = {
            "ok": None,
            "skipped": skip,
            "proxy": proxy_url,
            "proxy_url": proxy_url,
            "proxy_open": False,
            "agents": [],
            "summary": {"total": 0, "ok": 0, "degraded": 0, "down": 0},
        }
        if args.compare:
            # --compare needs a proxied leg; a direct-only sweep would answer a
            # different question and still burn a timeout per endpoint.
            report["compare_skipped"] = True
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"health:  skipped ({skip})")
            print("summary: no checks run; the proxy route is unavailable")
            if args.compare:
                print("compare: skipped; --compare needs a listening proxy")
        return 2

    proxy_state = port_open(proxy_url) if proxy_url else None
    try:
        report = check_agents(
            agents,
            names,
            proxy_url=proxy_url,
            timeout=args.timeout,
            workers=args.workers,
        )
    except KeyError as exc:
        raise SystemExit(f"health: {exc}") from exc

    report["proxy_url"] = proxy_url or "direct"
    report["proxy_open"] = proxy_state
    if args.compare and proxy_url:
        direct = check_agents(
            agents,
            names,
            proxy_url=None,
            timeout=args.timeout,
            workers=args.workers,
        )
        direct_map = {item["name"]: item for item in direct["agents"]}
        for item in report["agents"]:
            direct_item = direct_map[item["name"]]
            item["direct"] = direct_item
            item["diagnosis"] = diagnose(
                item, direct=direct_item, proxy_open=proxy_state
            )
        report["compare"] = True
        report["direct_summary"] = direct["summary"]

    report["ok"] = all(item["status"] != "down" for item in report["agents"])
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    route_label = "direct" if not proxy_url else proxy_url
    if proxy_url:
        print(f"proxy:  {route_label} ({'open' if proxy_state else 'closed'})")
    else:
        print("proxy:  direct")
    if args.compare:
        print(f"{'AGENT':<16} {'PROXY':<8} {'DIRECT':<8} DIAGNOSIS")
        for item in report["agents"]:
            direct_item = item.get("direct") or {}
            diagnosis = item.get("diagnosis") or {}
            print(
                f"{item['name']:<16} {item['status']:<8} "
                f"{direct_item.get('status', '-'):<8} "
                f"{diagnosis.get('code', '-')}"
            )
    else:
        print(f"{'AGENT':<16} {'STATUS':<9} {'ROUTE':<7} {'CHECKS':<7} REASON")
        for item in report["agents"]:
            summary = item["summary"]
            checks = f"{summary['ok']}/{summary['total']}"
            print(
                f"{item['name']:<16} {item['status']:<9} {item['route']:<7} "
                f"{checks:<7} {item.get('reason') or '-'}"
            )
    summary = report["summary"]
    print(
        f"summary: {summary['ok']} ok, {summary['degraded']} degraded, "
        f"{summary['down']} down"
    )
    # Surface per-agent proxy behavior notes exactly when they matter: the
    # agent is failing and the fix is usually "your CLI does not read the
    # system proxy" or "this one cannot do socks5".
    for item in report["agents"]:
        if item["status"] == "ok":
            continue
        behavior = item.get("proxy_behavior") or {}
        notes = behavior.get("notes")
        if notes:
            print(f"hint:    {item['name']}: {notes}")
    return 0 if report["ok"] else 1


def _verify(args: argparse.Namespace) -> int:
    args.out = str(paths.resolve_out(args.out))
    coverage_path = os.path.join(args.out, "coverage.json")
    if not os.path.exists(coverage_path):
        raise SystemExit(f"{coverage_path}: not found; run build first")
    with open(coverage_path, encoding="utf-8") as fh:
        coverage = json.load(fh)
    probes = load_probes(os.path.join(args.out, "probes.json"))
    result = verify_outputs(args.out, coverage, probes=probes)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


def _ui(args: argparse.Namespace) -> int:
    from .ui import serve

    serve(args.port, open_browser=not args.no_open)
    return 0


def _service(args: argparse.Namespace) -> int:
    action = args.service_command
    if action == "install":
        report = service_backend.install(
            meta=args.meta,
            interval=args.interval,
            agents_interval=args.agents_interval,
            python=args.python,
            dry_run=args.dry_run,
        )
    elif action == "uninstall":
        report = service_backend.uninstall(dry_run=args.dry_run)
    elif action == "status":
        report = service_backend.status()
    else:
        report = service_backend.describe(
            meta=args.meta,
            interval=args.interval,
            agents_interval=args.agents_interval,
            python=args.python,
        )

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"{report['action']}: {report['backend']} ({report['platform']})")
        for key in ("message", "unit", "command", "detail"):
            value = report.get(key)
            if value:
                print(f"  {key}: {value}")
        for line in report.get("warnings", []):
            print(f"  warning: {line}")
        for line in report.get("notes", []):
            print(f"  note: {line}")
        for line in report.get("errors", []):
            print(f"  error: {line}")
        tails = report.get("log_tail") or {}
        for stream in ("err", "out"):
            lines = tails.get(stream) or []
            if lines:
                print(f"  last {stream} log lines:")
                for line in lines:
                    print(f"    {line}")

    if not report.get("ok"):
        return 1
    if action == "status":
        return 0 if report.get("installed") and report.get("running") else 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ai-rulec",
        description=(
            "Compile AI-service rule catalogs into mihomo, sing-box and Surge "
            "rules, then apply them to the running client and keep them there."
        ),
    )
    parser.add_argument("--version", action="version", version=f"ai-rulec {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="parse sources, build catalog, emit configs")
    build.add_argument(
        "--pack",
        default="ai",
        help="service pack(s): ai, dev, ai,dev, or all (default: ai)",
    )
    build.add_argument(
        "--packs",
        default=None,
        help="pack registry (default: config/packs.yaml, then the bundled copy)",
    )
    build.add_argument("--services", default=None, help="explicit services catalog (overrides --pack)")
    build.add_argument("--sources", default=None, help="source list (default: bundled)")
    build.add_argument("--out", default=None, help="build directory (default: ./out)")
    build.add_argument("--max-age-days", type=int, default=90)
    build.add_argument("--skip-verify", action="store_true")
    build.add_argument(
        "--probe",
        action="store_true",
        help="probe catalog domains over DNS/TLS/HTTP before emitting",
    )
    build.add_argument("--probe-timeout", type=float, default=4.0)
    build.add_argument("--probe-workers", type=int, default=24)
    build.add_argument(
        "--probe-proxy",
        default="auto",
        help="auto (local mihomo if listening), direct, or an explicit proxy URL",
    )
    build.add_argument(
        "--reuse-probes",
        action="store_true",
        help="reuse out/probes.json instead of probing again",
    )
    build.add_argument(
        "--probe-gate",
        choices=("off", "dns", "mismatch", "both"),
        default="both",
        help="strictly exclude dns_fail / tls_mismatch domains (default: both)",
    )
    build.add_argument(
        "--asn-mode",
        choices=("keep", "drop"),
        default="keep",
        help="keep IP-ASN rules or drop them (drop avoids the ASN.mmdb dependency)",
    )
    build.add_argument(
        "--redistributable-only",
        action="store_true",
        help="only use sources marked redistributable (for published artifacts)",
    )
    build.add_argument(
        "--raw",
        action="store_true",
        help="emit shared/unknown/reject-set domains too (default: strict)",
    )
    build.add_argument(
        "--formats",
        nargs="+",
        choices=("mihomo", "sing-box", "surge", "tower", "flclash", "all"),
        default=["mihomo"],
        help="client formats to emit (default: mihomo; 'all' = every format)",
    )
    build.set_defaults(func=_build)

    probe = sub.add_parser("probe", help="probe catalog domains over DNS/TLS/HTTP")
    probe.add_argument("--out", default=None, help="build directory (default: ./out or the last build)")
    probe.add_argument("--timeout", type=float, default=4.0)
    probe.add_argument("--workers", type=int, default=24)
    probe.add_argument("--limit", type=int, default=0)
    probe.add_argument(
        "--proxy",
        default="auto",
        help="auto (local mihomo if listening), direct, or an explicit proxy URL",
    )
    probe.set_defaults(func=_probe)

    fetch_src = sub.add_parser(
        "fetch-sources",
        help="download upstream rule sources into .sources (no git required)",
    )
    fetch_src.add_argument("--root", default=".sources", help="sources directory (default: .sources)")
    fetch_src.add_argument("--force", action="store_true", help="re-download even when present")
    fetch_src.add_argument("--json", action="store_true", help="print the full report as JSON")
    fetch_src.set_defaults(func=_fetch_sources)

    merge = sub.add_parser(
        "merge",
        help="merge AI rule-providers and groups into an existing mihomo profile",
    )
    merge.add_argument("--base", required=True, help="existing mihomo/FlClash YAML")
    merge.add_argument("--meta", default=None, help="meta file (default: <out>/mihomo-meta.yaml)")
    merge.add_argument("--out", default="out/merged.yaml")
    merge.add_argument("--target", default=None, help="fallback egress group (default: infer url-test/selector group)")
    merge.add_argument(
        "--map",
        action="append",
        default=[],
        help="service=target override; repeat or comma-separate",
    )
    merge.add_argument(
        "--rules-dir",
        default=None,
        help="directory containing AI-Rules/*.yaml (default: meta file directory)",
    )
    merge.add_argument(
        "--rules-position",
        choices=("before-match", "top"),
        default="before-match",
        help="insert AI rules at the top or just before MATCH",
    )
    merge.add_argument("--mihomo", default=None, help="mihomo binary path")
    merge.set_defaults(func=_merge)

    discover = sub.add_parser(
        "discover", help="find local Clash/mihomo/FlClash profiles"
    )
    discover.add_argument(
        "--root",
        action="append",
        default=[],
        help="extra config root or YAML file to scan",
    )
    discover.add_argument("--json", action="store_true")
    discover.set_defaults(func=_discover)

    apply = sub.add_parser(
        "apply",
        help="merge into a profile in place (backup, copy providers, validate)",
    )
    apply.add_argument("profile", nargs="?", default=None)
    apply.add_argument(
        "--latest",
        action="store_true",
        help=(
            "use the client's selected profile; if unknown, a managed profile, "
            "then the newest file"
        ),
    )
    apply.add_argument(
        "--profile-root",
        action="append",
        default=[],
        help="extra config root for --latest discovery",
    )
    apply.add_argument("--meta", default=None, help="meta file (default: <out>/mihomo-meta.yaml)")
    apply.add_argument("--out", default=None, help="write to another path")
    apply.add_argument("--target", default=None, help="fallback egress group (default: infer url-test/selector group)")
    apply.add_argument(
        "--map",
        action="append",
        default=[],
        help="service=target override; repeat or comma-separate",
    )
    apply.add_argument("--rules-dir", default=None)
    apply.add_argument("--mihomo", default=None)
    apply.add_argument("--no-backup", action="store_true")
    apply.add_argument("--no-copy-rules", action="store_true")
    apply.add_argument(
        "--no-repair-cache",
        action="store_true",
        help="do not copy AI-Rules back into config.yaml provider cache paths",
    )
    apply.add_argument(
        "--no-reload",
        action="store_true",
        help="do not ask the mihomo core to reload after writing",
    )
    apply.add_argument(
        "--reset-proxies",
        action="store_true",
        help="ignore existing AI-<service> choices and use --target",
    )
    apply.add_argument(
        "--rules-last",
        action="store_true",
        help="insert AI rules just before MATCH instead of at the top",
    )
    apply.add_argument(
        "--verify-runtime",
        action="store_true",
        help="compare bounded runtime smoke checks before/after apply and write runtime-history.jsonl",
    )
    apply.add_argument(
        "--auto-rollback",
        action="store_true",
        help="with runtime verification, restore the fresh backup if any smoke check regresses",
    )
    apply.add_argument(
        "--runtime-check",
        action="append",
        default=[],
        help="extra smoke check as name=url; repeat or comma-separate",
    )
    apply.add_argument(
        "--runtime-proxy",
        default=None,
        help="proxy for runtime checks: auto/direct or http://host:port (default: target profile mixed-port)",
    )
    apply.add_argument(
        "--runtime-timeout",
        type=float,
        default=2.0,
        help="seconds per runtime smoke probe (default: 2)",
    )
    apply.add_argument(
        "--runtime-wait",
        type=float,
        default=1.0,
        help="seconds to wait after core reload before the after sample (default: 1)",
    )
    apply.add_argument("--dry-run", action="store_true")
    apply.add_argument("--json", action="store_true")
    apply.set_defaults(func=_apply)

    surge = sub.add_parser(
        "surge",
        help="patch a Surge profile with AI groups/rules (lists + surge-cli check)",
    )
    surge.add_argument("profile", nargs="?", default=None)
    surge.add_argument("--target", default=None, help="existing Surge policy (default: infer)")
    surge.add_argument(
        "--map",
        action="append",
        default=[],
        help="service=target override; repeat or comma-separate",
    )
    surge.add_argument("--out", default=None, help="build dir holding surge/AI-Rules (default: ./out or the last build)")
    surge.add_argument("--lists-dir", default=None, help="override AI-Rules list source")
    surge.add_argument("--services-file", default=None)
    surge.add_argument("--no-backup", action="store_true")
    surge.add_argument(
        "--rules-last",
        action="store_true",
        help="insert AI rules just before FINAL instead of at the top",
    )
    surge.add_argument("--dry-run", action="store_true")
    surge.add_argument("--json", action="store_true")
    surge.set_defaults(func=_surge)

    singbox = sub.add_parser(
        "singbox",
        help="patch a sing-box/Hiddify config with AI selectors and local rule-sets",
    )
    singbox.add_argument("config", nargs="?", default=None)
    singbox.add_argument("--target", default=None, help="existing outbound tag (default: infer select)")
    singbox.add_argument(
        "--map",
        action="append",
        default=[],
        help="service=outbound override; repeat or comma-separate",
    )
    singbox.add_argument("--out", default=None, help="build dir holding singbox/AI-Rules (default: ./out or the last build)")
    singbox.add_argument("--lists-dir", default=None, help="override rule-set source")
    singbox.add_argument("--rules-dir", default="AI-Rules", help="rule-set dir relative to config")
    singbox.add_argument("--services-file", default=None)
    singbox.add_argument("--absolute-paths", action="store_true")
    singbox.add_argument("--no-backup", action="store_true")
    singbox.add_argument("--dry-run", action="store_true")
    singbox.add_argument("--json", action="store_true")
    singbox.set_defaults(func=_singbox)

    singbox_watch = sub.add_parser(
        "singbox-watch",
        help="re-apply the sing-box/Hiddify patch after subscription rewrites",
    )
    singbox_watch.add_argument("config", nargs="?", default=None)
    singbox_watch.add_argument("--target", default=None)
    singbox_watch.add_argument(
        "--map",
        action="append",
        default=[],
        help="service=outbound override; repeat or comma-separate",
    )
    singbox_watch.add_argument("--out", default=None, help="build dir holding singbox/AI-Rules (default: ./out or the last build)")
    singbox_watch.add_argument("--lists-dir", default=None)
    singbox_watch.add_argument("--rules-dir", default="AI-Rules")
    singbox_watch.add_argument("--services-file", default=None)
    singbox_watch.add_argument("--interval", type=float, default=5.0)
    singbox_watch.add_argument("--once", action="store_true")
    singbox_watch.add_argument("--dry-run", action="store_true")
    singbox_watch.add_argument("--no-backup", action="store_true")
    singbox_watch.add_argument("--force", action="store_true", help="re-apply even if AI groups exist")
    singbox_watch.add_argument("--state", default=None, help="state file (default: next to config)")
    singbox_watch.add_argument("--json", action="store_true")
    singbox_watch.set_defaults(func=_singbox_watch)

    rollback = sub.add_parser(
        "rollback",
        help="restore a profile and AI-Rules from an apply backup",
    )
    rollback.add_argument("profile", nargs="?", default=None)
    rollback.add_argument("--latest", action="store_true")
    rollback.add_argument("--profile-root", action="append", default=[])
    rollback.add_argument("--backup", default=None, help="profile backup path")
    rollback.add_argument("--rules-backup", default=None, help="AI-Rules backup path")
    rollback.add_argument("--no-rules", action="store_true", help="keep current AI-Rules")
    rollback.add_argument("--mihomo", default=None)
    rollback.add_argument("--dry-run", action="store_true")
    rollback.add_argument("--list", action="store_true", help="list available backups")
    rollback.add_argument("--json", action="store_true")
    rollback.set_defaults(func=_rollback)

    doctor = sub.add_parser(
        "doctor", help="check/repair FlClash's hashed AI provider cache"
    )
    doctor.add_argument("profile", nargs="?", default=None)
    doctor.add_argument("--latest", action="store_true")
    doctor.add_argument("--profile-root", action="append", default=[])
    doctor.add_argument("--rules-dir", default=None)
    doctor.add_argument("--fix", action="store_true", help="copy missing/mismatched payloads")
    doctor.add_argument("--dry-run", action="store_true")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=_doctor)

    watch = sub.add_parser(
        "watch",
        help="watch config.yaml; repair cache or reapply the managed profile",
    )
    watch.add_argument("profile", nargs="?", default=None)
    watch.add_argument("--latest", action="store_true")
    watch.add_argument("--profile-root", action="append", default=[])
    watch.add_argument("--meta", default=None, help="meta file (default: <out>/mihomo-meta.yaml)")
    watch.add_argument("--target", default=None, help="fallback egress group (default: infer url-test/selector group)")
    watch.add_argument(
        "--map",
        action="append",
        default=[],
        help="service=target override; repeat or comma-separate",
    )
    watch.add_argument("--rules-dir", default=None)
    watch.add_argument("--mihomo", default=None)
    watch.add_argument("--state", default=None, help="watch state JSON path")
    watch.add_argument("--interval", type=float, default=2.0)
    watch.add_argument(
        "--settle",
        type=float,
        default=0.35,
        help="seconds to wait for config.yaml to stop changing (default: 0.35)",
    )
    watch.add_argument("--once", action="store_true", help="reconcile once and exit")
    watch.add_argument(
        "--fix-cache",
        action="store_true",
        default=True,
        help="repair missing/mismatched provider cache files (default: on)",
    )
    watch.add_argument("--no-fix-cache", action="store_false", dest="fix_cache")
    watch.add_argument(
        "--reapply",
        action="store_true",
        default=True,
        help="re-apply the profile when config.yaml has no AI providers (default: on)",
    )
    watch.add_argument("--no-reapply", action="store_false", dest="reapply")
    watch.add_argument("--dry-run", action="store_true")
    watch.add_argument(
        "--health",
        action="store_true",
        help="also check AI agent endpoints/CLIs on a slower cadence",
    )
    watch.add_argument("--agents", default=None)
    watch.add_argument("--agent", action="append", default=[])
    watch.add_argument("--agents-interval", type=float, default=300.0)
    watch.add_argument("--agents-timeout", type=float, default=6.0)
    watch.add_argument(
        "--no-learn",
        action="store_false",
        dest="learn",
        default=True,
        help="do not sample external-controller connections for domain candidates",
    )
    watch.add_argument("--learn-timeout", type=float, default=1.5)
    watch.add_argument("--json", action="store_true")
    watch.set_defaults(func=_watch)

    learn = sub.add_parser(
        "learn",
        help="show AI/dev domain candidates learned from mihomo connections",
    )
    learn.add_argument("--out", default=None, help="build directory holding learned-domains.json")
    learn.add_argument("--json", action="store_true")
    learn.add_argument(
        "--snippet",
        action="store_true",
        help="print candidates as a paste-ready services.yaml fragment",
    )
    learn.set_defaults(func=_learn)

    status = sub.add_parser(
        "status", help="show profile, cache, port, and watch health"
    )
    status.add_argument("profile", nargs="?", default=None)
    status.add_argument("--latest", action="store_true")
    status.add_argument("--profile-root", action="append", default=[])
    status.add_argument("--state", default=None, help="watch state JSON path")
    status.add_argument(
        "--health",
        action="store_true",
        help="also run AI agent endpoint/CLI checks",
    )
    status.add_argument("--agents", default=None)
    status.add_argument("--agent", action="append", default=[])
    status.add_argument(
        "--proxy",
        default="auto",
        help="auto (local FlClash/mihomo), direct, or an explicit proxy URL",
    )
    status.add_argument("--timeout", type=float, default=6.0)
    status.add_argument("--workers", type=int, default=6)
    status.add_argument("--meta", default=None, help="ai-rulec mihomo meta path")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=_status)

    health = sub.add_parser(
        "health", help="check AI agent endpoints and local CLIs"
    )
    health.add_argument("--agents", default=None)
    health.add_argument(
        "--proxy",
        default="auto",
        help="auto (local FlClash/mihomo), direct, or an explicit proxy URL",
    )
    health.add_argument(
        "--compare",
        action="store_true",
        help="also check direct and diagnose proxy-vs-upstream failures",
    )
    health.add_argument("--timeout", type=float, default=6.0)
    health.add_argument("--workers", type=int, default=6)
    health.add_argument(
        "--agent",
        action="append",
        default=[],
        help="only check the named agent; repeatable",
    )
    health.add_argument("--list", action="store_true", help="list configured agents")
    health.add_argument(
        "--consistency",
        nargs="?",
        const="all",
        default=None,
        help="run exit/ipv6/dns/timezone consistency audit; optionally comma-list checks",
    )
    health.add_argument(
        "--services",
        default=None,
        help="services catalog for --consistency (default: bundled/override)",
    )
    health.add_argument("--json", action="store_true")
    health.set_defaults(func=_health)

    devprobe = sub.add_parser(
        "devprobe", help="probe service endpoints declared by a service pack"
    )
    devprobe.add_argument("--pack", default="dev", help="pack to probe (default: dev)")
    devprobe.add_argument("--packs", default=None, help="pack registry")
    devprobe.add_argument(
        "--service", action="append", default=[], help="only probe this service"
    )
    devprobe.add_argument(
        "--proxy",
        default="auto",
        help="auto (local client), direct, or an explicit proxy URL",
    )
    devprobe.add_argument("--timeout", type=float, default=6.0)
    devprobe.add_argument("--workers", type=int, default=6)
    devprobe.add_argument("--json", action="store_true")
    devprobe.set_defaults(func=_devprobe)

    runtime_trends_parser = sub.add_parser(
        "runtime-trends",
        help="summarize long-term verified-apply runtime history",
    )
    runtime_trends_location = runtime_trends_parser.add_mutually_exclusive_group()
    runtime_trends_location.add_argument(
        "--meta", default=None, help="mihomo meta YAML (default: <out>/mihomo-meta.yaml)"
    )
    runtime_trends_location.add_argument(
        "--out", default=None, help="build output directory (default: ./out or last recorded build)"
    )
    runtime_trends_parser.add_argument(
        "--limit",
        type=_runtime_trends_limit,
        default=RUNTIME_TRENDS_LIMIT,
        help="maximum verified-apply events to analyze (1-200, default: 20)",
    )
    runtime_trends_parser.add_argument("--json", action="store_true")
    runtime_trends_parser.set_defaults(func=_runtime_trends)

    agent_init = sub.add_parser(
        "agent-init",
        help="render local-agent instructions for the ai-rulec control plane",
    )
    agent_init.add_argument(
        "--for",
        dest="target",
        required=True,
        choices=AGENT_INTEGRATION_TARGETS,
        help="agent harness to render instructions for",
    )
    agent_init.add_argument(
        "--output",
        default=None,
        help="write to this file (or default filename inside a directory); stdout when omitted",
    )
    agent_init.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing output file",
    )
    agent_init.add_argument("--json", action="store_true")
    agent_init.set_defaults(func=_agent_init)

    agent_context = sub.add_parser(
        "agent-context",
        help="print redacted schema-v1 control-plane context for a local AI agent",
    )
    agent_context.add_argument("profile", nargs="?", default=None)
    agent_context.add_argument("--latest", action="store_true")
    agent_context.add_argument("--profile-root", action="append", default=[])
    agent_context.add_argument("--out", default=None, help="build directory (default: ./out or the last build)")
    agent_context.add_argument("--meta", default=None, help="mihomo meta YAML (default: <out>/mihomo-meta.yaml)")
    agent_context.add_argument("--state", default=None, help="watch state JSON path")
    agent_context.add_argument(
        "--refresh-health",
        action="store_true",
        help="actively probe configured agent endpoints/CLIs (otherwise no network requests)",
    )
    agent_context.add_argument("--agents", default=None)
    agent_context.add_argument("--agent", action="append", default=[])
    agent_context.add_argument(
        "--proxy",
        default="auto",
        help="health probe route: auto, direct, or an explicit proxy URL",
    )
    agent_context.add_argument("--timeout", type=float, default=6.0)
    agent_context.add_argument("--workers", type=int, default=6)
    agent_context.add_argument(
        "--include-learned-domains",
        action="store_true",
        help="include learned domain candidates (user traffic metadata; hidden by default)",
    )
    agent_context.set_defaults(func=_agent_context)

    agent_plan = sub.add_parser(
        "agent-plan",
        help="validate or execute a narrow machine-generated ai-rulec plan",
    )
    plan_sub = agent_plan.add_subparsers(dest="plan_command", required=True)
    for command, help_text in (
        ("validate", "validate a plan without changing anything"),
        ("execute", "execute one validated action; dry-run unless --yes is given"),
    ):
        action = plan_sub.add_parser(command, help=help_text)
        action.add_argument("plan", help="plan JSON file")
        action.add_argument("--profile", default=None, help="target profile path")
        action.add_argument("--latest", action="store_true")
        action.add_argument("--profile-root", action="append", default=[])
        action.add_argument("--meta", default=None, help="mihomo meta YAML (default: <out>/mihomo-meta.yaml)")
        if command == "execute":
            action.add_argument("--dry-run", action="store_true", help="force dry-run (already the default without --yes)")
            action.add_argument("--yes", action="store_true", help="perform the validated mutation")
        action.set_defaults(func=_agent_plan)

    verify = sub.add_parser("verify", help="validate emitted configs and providers")
    verify.add_argument("--out", default=None, help="build directory (default: ./out or the last build)")
    verify.set_defaults(func=_verify)

    ui = sub.add_parser(
        "ui", help="open the local web console (loopback + token)"
    )
    ui.add_argument("--port", type=int, default=8787)
    ui.add_argument("--no-open", action="store_true", help="do not launch a browser")
    ui.set_defaults(func=_ui)

    service = sub.add_parser(
        "service",
        help="install/status/uninstall ai-rulec watch as a per-user service",
    )
    service_sub = service.add_subparsers(dest="service_command", required=True)
    for name, help_text in (
        ("install", "write the unit/task and start it"),
        ("status", "show whether the service is installed and running"),
        ("uninstall", "stop and remove the unit/task"),
        ("describe", "show the backend, unit path and command line (writes nothing)"),
    ):
        action = service_sub.add_parser(name, help=help_text)
        if name in ("install", "describe"):
            action.add_argument(
                "--meta",
                default=None,
                help="meta file (default: the last build, or ./out/mihomo-meta.yaml)",
            )
            action.add_argument(
                "--interval", type=float, default=service_backend.DEFAULT_INTERVAL
            )
            action.add_argument(
                "--agents-interval",
                type=float,
                default=service_backend.DEFAULT_AGENTS_INTERVAL,
            )
            action.add_argument(
                "--python",
                default=None,
                help="interpreter for the service (default: the current one)",
            )
        if name in ("install", "uninstall"):
            action.add_argument(
                "--dry-run", action="store_true", help="render only, write nothing"
            )
        action.add_argument("--json", action="store_true")
        action.set_defaults(func=_service)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
