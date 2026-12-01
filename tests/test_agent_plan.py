from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from ai_rulec.agent_plan import execute_plan, load_plan, validate_plan


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_layout(root: Path) -> tuple[Path, Path]:
    profile = root / "profiles" / "demo.yaml"
    write_yaml(
        profile,
        {
            "mixed-port": 65001,
            "proxy-groups": [
                {"name": "手动选择", "type": "select", "proxies": ["DIRECT"]},
                {"name": "自动选择", "type": "url-test", "proxies": ["DIRECT"]},
            ],
            "rules": ["MATCH,DIRECT"],
        },
    )
    write_yaml(root / "config.yaml", {"mixed-port": 65001})

    out = root / "out"
    write_text(out / "AI-Rules" / "openai.yaml", "payload:\n  - DOMAIN-SUFFIX,openai.example\n")
    meta = out / "mihomo-meta.yaml"
    write_yaml(
        meta,
        {
            "rule-providers": {
                "openai": {
                    "type": "file",
                    "behavior": "classical",
                    "format": "yaml",
                    "path": "./AI-Rules/openai.yaml",
                }
            },
            "proxy-groups": [{"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]}],
            "rules": ["RULE-SET,openai,AI-openai"],
        },
    )
    return profile, meta


def preserve_openai_group(profile: Path) -> None:
    """Make the fixture look like a prior safe ai-rulec apply for openai."""
    data = yaml.safe_load(profile.read_text(encoding="utf-8"))
    groups = data.setdefault("proxy-groups", [])
    if not any(isinstance(group, dict) and group.get("name") == "AI-openai" for group in groups):
        groups.append({"name": "AI-openai", "type": "select", "proxies": ["手动选择", "DIRECT"]})
    rules = data.setdefault("rules", [])
    if "RULE-SET,openai,AI-openai" not in rules:
        rules.insert(0, "RULE-SET,openai,AI-openai")
    write_yaml(profile, data)


def write_rebuild_lock(meta: Path) -> None:
    """Minimal reproducible-build metadata for adopt-learned validation."""
    out = meta.parent
    write_text(out / "sources.yaml", "default_root: sources\nsources: []\n")
    write_text(out / "packs.yaml", "packs:\n  ai:\n    prefix: AI\n    services: services.yaml\n")
    (out / "sources").mkdir(parents=True, exist_ok=True)
    lock = {
        "schema_version": 1,
        "strict": True,
        "probe_gate": "both",
        "asn_mode": "drop",
        "formats": ["mihomo"],
        "packs": {"ai": {"prefix": "AI", "display_name": "AI"}},
        "redistributable_only": False,
        "rebuild": {
            "sources": str(out / "sources.yaml"),
            "packs": str(out / "packs.yaml"),
            "pack": "ai",
            "source_root": str(out / "sources"),
            "max_age_days": 90,
        },
    }
    write_text(out / "lock.json", json.dumps(lock, ensure_ascii=False, indent=2) + "\n")


def write_learned(meta: Path, candidates: list[dict]) -> None:
    write_text(
        meta.parent / "learned-domains.json",
        json.dumps({"version": 1, "candidates": candidates}, ensure_ascii=False, indent=2) + "\n",
    )


def adopt_plan(domains: list[str] | None = None, service: str = "openai") -> dict:
    return {
        "schema_version": 1,
        "kind": "ai-rulec-plan",
        "summary": "adopt exact learned openai domains",
        "actions": [
            {
                "type": "adopt-learned",
                "service": service,
                "domains": domains or ["cdn.openai-example.com"],
            }
        ],
    }


def apply_plan(egress: str = "手动选择", **extra):
    action = {"type": "apply", "mapping": {"openai": egress}}
    action.update(extra.pop("action", {}))
    plan = {
        "schema_version": 1,
        "kind": "ai-rulec-plan",
        "summary": "pin openai to a manual exit",
        "actions": [action],
    }
    plan.update(extra)
    return plan


def sample(ok: bool) -> dict:
    return {
        "proxy": "127.0.0.1:65001",
        "proxy_listening": True,
        "proxy_unavailable": False,
        "checks": [
            {
                "id": "generate204",
                "ok": ok,
                "status": 204 if ok else None,
                "error_type": None if ok else "connect_error",
            }
        ],
        "summary": {"total": 1, "ok": 1 if ok else 0, "failed": 0 if ok else 1, "skipped": 0},
    }


class AgentPlanValidationTests(unittest.TestCase):
    def validate(self, plan: dict, profile: Path, meta: Path):
        return validate_plan(plan, profile_path=profile, meta_path=meta)

    def test_valid_apply_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            report, action = self.validate(apply_plan(), profile, meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertEqual(report["warnings"], [])
            self.assertEqual(action["mapping"], {"openai": "手动选择"})
            self.assertTrue(action["verify_runtime"])

    def test_rejects_auto_switch_and_concrete_node_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            report, action = self.validate(apply_plan("自动选择"), profile, meta)
            self.assertFalse(report["valid"])
            self.assertIsNone(action)
            self.assertTrue(any("url-test" in error for error in report["errors"]))

            data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            data["proxies"] = [{"name": "Secret Node", "type": "ss"}]
            write_yaml(profile, data)
            report, _action = self.validate(apply_plan("Secret Node"), profile, meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("concrete proxy-node" in error for error in report["errors"]))

    def test_rejects_partial_mapping_that_would_inherit_inferred_auto_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            write_text(meta.parent / "AI-Rules" / "anthropic.yaml", "payload:\n  - DOMAIN-SUFFIX,anthropic.example\n")
            data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            data["rule-providers"]["anthropic"] = {
                "type": "file",
                "behavior": "classical",
                "format": "yaml",
                "path": "./AI-Rules/anthropic.yaml",
            }
            data["proxy-groups"].append({"name": "AI-anthropic", "type": "select", "proxies": ["DIRECT"]})
            data["rules"].insert(0, "RULE-SET,anthropic,AI-anthropic")
            write_yaml(meta, data)

            report, _action = self.validate(apply_plan(), profile, meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("unmapped services would inherit" in error for error in report["errors"]))

            plan = apply_plan(action={"target": "手动选择"})
            report, action = self.validate(plan, profile, meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertEqual(action["target"], "手动选择")

    def test_preserved_existing_group_does_not_inherit_inferred_auto_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            write_text(meta.parent / "AI-Rules" / "anthropic.yaml", "payload:\n  - DOMAIN-SUFFIX,anthropic.example\n")
            data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            data["rule-providers"]["anthropic"] = {
                "type": "file",
                "behavior": "classical",
                "format": "yaml",
                "path": "./AI-Rules/anthropic.yaml",
            }
            data["proxy-groups"].append({"name": "AI-anthropic", "type": "select", "proxies": ["DIRECT"]})
            data["rules"].insert(0, "RULE-SET,anthropic,AI-anthropic")
            write_yaml(meta, data)

            profile_data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            profile_data["proxy-groups"].append(
                {"name": "AI-anthropic", "type": "select", "proxies": ["手动选择", "DIRECT"]}
            )
            profile_data["rules"].insert(0, "RULE-SET,anthropic,AI-anthropic")
            write_yaml(profile, profile_data)

            report, action = self.validate(apply_plan(), profile, meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertEqual(action["mapping"], {"openai": "手动选择"})

    def test_direct_only_existing_group_still_inherits_inferred_auto_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            write_text(meta.parent / "AI-Rules" / "anthropic.yaml", "payload:\n  - DOMAIN-SUFFIX,anthropic.example\n")
            data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            data["rule-providers"]["anthropic"] = {
                "type": "file",
                "behavior": "classical",
                "format": "yaml",
                "path": "./AI-Rules/anthropic.yaml",
            }
            data["proxy-groups"].append({"name": "AI-anthropic", "type": "select", "proxies": ["DIRECT"]})
            data["rules"].insert(0, "RULE-SET,anthropic,AI-anthropic")
            write_yaml(meta, data)

            profile_data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            profile_data["proxy-groups"].append(
                {"name": "AI-anthropic", "type": "select", "proxies": ["DIRECT"]}
            )
            profile_data["rules"].insert(0, "RULE-SET,anthropic,AI-anthropic")
            write_yaml(profile, profile_data)

            report, action = self.validate(apply_plan(), profile, meta)
            self.assertFalse(report["valid"])
            self.assertIsNone(action)
            self.assertTrue(any("unmapped services would inherit" in error for error in report["errors"]))

    def test_preserved_auto_switch_group_warns_without_blocking_unrelated_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            write_text(meta.parent / "AI-Rules" / "anthropic.yaml", "payload:\n  - DOMAIN-SUFFIX,anthropic.example\n")
            data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            data["rule-providers"]["anthropic"] = {
                "type": "file",
                "behavior": "classical",
                "format": "yaml",
                "path": "./AI-Rules/anthropic.yaml",
            }
            data["proxy-groups"].append({"name": "AI-anthropic", "type": "select", "proxies": ["DIRECT"]})
            data["rules"].insert(0, "RULE-SET,anthropic,AI-anthropic")
            write_yaml(meta, data)

            profile_data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            profile_data["proxy-groups"].append(
                {"name": "AI-anthropic", "type": "select", "proxies": ["自动选择", "DIRECT"]}
            )
            profile_data["rules"].insert(0, "RULE-SET,anthropic,AI-anthropic")
            write_yaml(profile, profile_data)

            report, action = self.validate(apply_plan(), profile, meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertIsNotNone(action)
            self.assertTrue(any("preserves" in warning and "anthropic" in warning for warning in report["warnings"]))

    def test_hyphenated_pack_prefix_preserves_existing_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            write_text(meta.parent / "AI-Rules" / "anthropic.yaml", "payload:\n  - DOMAIN-SUFFIX,anthropic.example\n")
            data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            data["rule-providers"]["anthropic"] = {
                "type": "file",
                "behavior": "classical",
                "format": "yaml",
                "path": "./AI-Rules/anthropic.yaml",
            }
            data["proxy-groups"].append({"name": "AI-anthropic", "type": "select", "proxies": ["DIRECT"]})
            data["rules"].insert(0, "RULE-SET,anthropic,AI-anthropic")
            for group in data["proxy-groups"]:
                group["name"] = group["name"].replace("AI-", "EDGE-X-", 1)
            data["rules"] = [rule.replace("AI-", "EDGE-X-", 1) for rule in data["rules"]]
            write_yaml(meta, data)

            profile_data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            profile_data["proxy-groups"].append(
                {"name": "EDGE-X-anthropic", "type": "select", "proxies": ["手动选择", "DIRECT"]}
            )
            profile_data["rules"].insert(0, "RULE-SET,anthropic,EDGE-X-anthropic")
            write_yaml(profile, profile_data)

            report, action = self.validate(apply_plan(), profile, meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertIsNotNone(action)

    def test_rejects_generated_prefix_even_before_rules_exist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            data["proxy-groups"].append({"name": "AI", "type": "select", "proxies": ["DIRECT"]})
            write_yaml(profile, data)
            report, _action = self.validate(apply_plan("AI"), profile, meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("reserved for ai-rulec-generated" in error for error in report["errors"]))

    def test_rejects_disabled_runtime_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            report, _action = self.validate(
                apply_plan(action={"verify_runtime": False}), profile, meta
            )
            self.assertFalse(report["valid"])
            self.assertTrue(any("verify_runtime must be true" in error for error in report["errors"]))

    def test_rejects_unknown_fields_shellish_values_and_unknown_services(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            bad = apply_plan(action={"unexpected": True})
            bad["actions"][0]["mapping"] = {
                "unknown": "手动选择",
                "openai": "手动选择;rm -rf /",
            }
            report, _action = self.validate(bad, profile, meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("unknown field" in error for error in report["errors"]))
            self.assertTrue(any("not present in the current build meta" in error for error in report["errors"]))
            self.assertTrue(any("shell-like" in error for error in report["errors"]))

            bad_top = apply_plan()
            bad_top["unexpected"] = True
            report, _action = self.validate(bad_top, profile, meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("unknown top-level" in error for error in report["errors"]))

            bad_version = apply_plan()
            bad_version["schema_version"] = True
            report, _action = self.validate(bad_version, profile, meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("integer 1" in error for error in report["errors"]))

    def test_invalid_profile_yaml_does_not_echo_source_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            write_text(
                profile,
                "proxies:\n"
                "  - name: SecretNodeName\n"
                "    server: secret-host.example\n"
                " bad-indent: true\n",
            )
            report, action = self.validate(apply_plan(), profile, meta)
            self.assertFalse(report["valid"])
            self.assertIsNone(action)
            rendered = json.dumps(report, ensure_ascii=False)
            self.assertIn("source excerpt redacted", rendered)
            self.assertNotIn("SecretNodeName", rendered)
            self.assertNotIn("secret-host.example", rendered)

    def test_requires_exactly_one_action_and_rejects_duplicate_json_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            plan = apply_plan()
            plan["actions"].append({"type": "doctor"})
            report, _action = self.validate(plan, profile, meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("exactly one action" in error for error in report["errors"]))

            path = Path(tmp) / "dup.json"
            path.write_text(
                '{"schema_version":1,"schema_version":1,"kind":"ai-rulec-plan","actions":[]}',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "duplicate JSON object key"):
                load_plan(path)

    def test_adopt_learned_validates_exact_observed_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            preserve_openai_group(profile)
            write_rebuild_lock(meta)
            write_learned(
                meta,
                [
                    {
                        "domain": "cdn.openai-example.com",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                        "last_seen": "2026-01-01T00:00:00+0000",
                    }
                ],
            )
            report, action = self.validate(adopt_plan(), profile, meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertEqual(report["warnings"], [])
            self.assertEqual(action["service"], "openai")
            self.assertEqual(action["domains"], ["cdn.openai-example.com"])
            self.assertEqual(action["evidence"]["cdn.openai-example.com"]["count"], 2)

    def test_adopt_learned_rejects_invented_misattributed_and_shared_domains(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            preserve_openai_group(profile)
            write_rebuild_lock(meta)
            write_learned(
                meta,
                [
                    {
                        "domain": "cdn.openai-example.com",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                    },
                    {
                        "domain": "sentry.io",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                    },
                ],
            )
            report, action = self.validate(adopt_plan(["invented.example.com"]), profile, meta)
            self.assertFalse(report["valid"])
            self.assertIsNone(action)
            self.assertTrue(any("cannot invent catalog domains" in error for error in report["errors"]))

            meta_data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            meta_data["proxy-groups"].append({"name": "AI-anthropic", "type": "select", "proxies": ["DIRECT"]})
            meta_data["rules"].insert(0, "RULE-SET,anthropic,AI-anthropic")
            write_yaml(meta, meta_data)
            report, _action = self.validate(
                adopt_plan(["cdn.openai-example.com"], service="anthropic"), profile, meta
            )
            self.assertFalse(report["valid"])
            self.assertTrue(any("not anthropic" in error or ", not 'anthropic'" in error for error in report["errors"]))

            report, _action = self.validate(adopt_plan(["sentry.io"]), profile, meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("shared infrastructure" in error for error in report["errors"]))

    def test_adopt_learned_rejects_first_apply_inheriting_auto_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            write_rebuild_lock(meta)
            write_learned(
                meta,
                [
                    {
                        "domain": "cdn.openai-example.com",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                    }
                ],
            )
            report, action = self.validate(adopt_plan(), profile, meta)
            self.assertFalse(report["valid"])
            self.assertIsNone(action)
            self.assertTrue(
                any("create or migrate generated groups" in error and "url-test" in error for error in report["errors"])
            )

    def test_adopt_learned_rejects_first_apply_falling_back_to_direct(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            data["proxy-groups"] = []
            write_yaml(profile, data)
            write_rebuild_lock(meta)
            write_learned(
                meta,
                [
                    {
                        "domain": "cdn.openai-example.com",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                    }
                ],
            )
            report, action = self.validate(adopt_plan(), profile, meta)
            self.assertFalse(report["valid"])
            self.assertIsNone(action)
            self.assertTrue(
                any("create or migrate generated groups" in error and "direct=forbid" in error for error in report["errors"])
            )

    def test_adopt_learned_requires_current_rebuild_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            preserve_openai_group(profile)
            write_learned(
                meta,
                [
                    {
                        "domain": "cdn.openai-example.com",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                    }
                ],
            )
            report, action = self.validate(adopt_plan(), profile, meta)
            self.assertFalse(report["valid"])
            self.assertIsNone(action)
            self.assertTrue(any("rebuild" in error or "lock.json" in error for error in report["errors"]))


class AgentPlanExecutionTests(unittest.TestCase):
    def test_execute_defaults_to_dry_run_and_does_not_mutate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            before = profile.read_text(encoding="utf-8")
            result = execute_plan(apply_plan(), profile_path=profile, meta_path=meta)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["mode"], "dry-run")
            self.assertTrue(result["yes_required"])
            self.assertEqual(result["result"]["runtime"]["status"], "skipped")
            self.assertEqual(profile.read_text(encoding="utf-8"), before)
            history = meta.parent / "agent-plan-history.jsonl"
            audit = json.loads(history.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(audit["type"], "agent-plan")
            self.assertEqual(audit["mode"], "dry-run")
            self.assertTrue(audit["ok"])
            self.assertEqual(audit["plan"]["summary"], "pin openai to a manual exit")

    def test_execute_validation_failure_is_audited_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            before = profile.read_text(encoding="utf-8")
            result = execute_plan(apply_plan("自动选择"), profile_path=profile, meta_path=meta, yes=True)
            self.assertFalse(result["ok"])
            self.assertFalse(result["valid"])
            self.assertEqual(result["error"], "plan validation failed")
            self.assertEqual(profile.read_text(encoding="utf-8"), before)
            history = meta.parent / "agent-plan-history.jsonl"
            audit = json.loads(history.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(audit["type"], "agent-plan")
            self.assertEqual(audit["mode"], "execute")
            self.assertFalse(audit["ok"])
            self.assertEqual(audit["plan"]["action"], "apply")
            self.assertTrue(audit["result"]["validation_errors"])

    def test_execute_yes_applies_backup_and_redacts_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            with (
                mock.patch(
                    "ai_rulec.agent_plan.paths.mihomo_binary",
                    return_value=("/mock/mihomo", None),
                ),
                mock.patch(
                    "ai_rulec.agent_plan.capture_sample",
                    side_effect=[sample(True), sample(True)],
                ),
                mock.patch(
                    "ai_rulec.agent_plan.reload_core_for_profile",
                    return_value={"reloaded": False, "reason": "controller unavailable"},
                ),
                mock.patch("ai_rulec.agent_plan.time.sleep", return_value=None),
            ):
                result = execute_plan(apply_plan(), profile_path=profile, meta_path=meta, yes=True)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["mode"], "execute")
            self.assertTrue(result["result"]["backup_created"])
            self.assertIn("AI-openai", profile.read_text(encoding="utf-8"))
            rendered = json.dumps(result, ensure_ascii=False)
            self.assertNotIn(".backup.", rendered)

    def test_real_apply_requires_mihomo_before_probe_or_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            before = profile.read_text(encoding="utf-8")
            with (
                mock.patch(
                    "ai_rulec.agent_plan.paths.mihomo_binary",
                    return_value=(None, "mihomo not found"),
                ),
                mock.patch("ai_rulec.agent_plan.capture_sample") as capture,
                mock.patch("ai_rulec.agent_plan.apply_profile") as apply,
            ):
                result = execute_plan(apply_plan(), profile_path=profile, meta_path=meta, yes=True)
            self.assertFalse(result["ok"])
            self.assertIn("mihomo validation is required", result["error"])
            capture.assert_not_called()
            apply.assert_not_called()
            self.assertEqual(profile.read_text(encoding="utf-8"), before)
            audit_path = meta.parent / "agent-plan-history.jsonl"
            audit = json.loads(audit_path.read_text(encoding="utf-8").splitlines()[-1])
            self.assertFalse(audit["ok"])
            self.assertEqual(audit["mode"], "execute")

    def test_execute_error_does_not_echo_validator_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            with (
                mock.patch(
                    "ai_rulec.agent_plan.paths.mihomo_binary",
                    return_value=("/mock/mihomo", None),
                ),
                mock.patch(
                    "ai_rulec.agent_plan.capture_sample",
                    return_value=sample(True),
                ),
                mock.patch(
                    "ai_rulec.agent_plan.apply_profile",
                    side_effect=ValueError(
                        "mihomo validation failed: node SecretNodeName rejected\n"
                        "server secret-host.example leaked"
                    ),
                ),
            ):
                result = execute_plan(apply_plan(), profile_path=profile, meta_path=meta, yes=True)
            self.assertFalse(result["ok"])
            self.assertIn("validator output redacted", result["error"])
            rendered = json.dumps(result, ensure_ascii=False)
            self.assertNotIn("SecretNodeName", rendered)
            self.assertNotIn("secret-host.example", rendered)

    def test_runtime_regression_auto_rolls_back_and_returns_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            plan = apply_plan(action={"verify_runtime": True, "auto_rollback": True})
            with (
                mock.patch(
                    "ai_rulec.agent_plan.paths.mihomo_binary",
                    return_value=("/mock/mihomo", None),
                ),
                mock.patch(
                    "ai_rulec.agent_plan.capture_sample",
                    side_effect=[sample(True), sample(False), sample(True)],
                ) as capture,
                mock.patch(
                    "ai_rulec.agent_plan.reload_core_for_profile",
                    return_value={"reloaded": True, "reason": "reloaded"},
                ),
                mock.patch("ai_rulec.agent_plan.time.sleep", return_value=None),
            ):
                result = execute_plan(plan, profile_path=profile, meta_path=meta, yes=True)
            self.assertFalse(result["ok"])
            runtime = result["result"]["runtime"]
            self.assertEqual(runtime["status"], "fail")
            self.assertEqual(runtime["regressions"]["count"], 1)
            self.assertEqual(runtime["auto_rollback"], "restored")
            self.assertEqual(capture.call_count, 3)
            self.assertNotIn("AI-openai", profile.read_text(encoding="utf-8"))
            history = meta.parent / "runtime-history.jsonl"
            audit_history = meta.parent / "agent-plan-history.jsonl"
            self.assertTrue(history.is_file())
            self.assertTrue(audit_history.is_file())
            records = [
                json.loads(line)
                for line in history.read_text(encoding="utf-8").splitlines()
            ]
            self.assertFalse(any(record.get("type") == "agent-plan" for record in records))
            verified = next(record for record in records if record["type"] == "verified-apply")
            self.assertEqual(verified["source"], "agent-plan")
            self.assertEqual(verified["plan"]["summary"], "pin openai to a manual exit")
            self.assertEqual(verified["plan"]["mapping"], {"openai": "手动选择"})
            self.assertIn("auto_rollback", verified)
            audit_records = [
                json.loads(line)
                for line in audit_history.read_text(encoding="utf-8").splitlines()
            ]
            audit = audit_records[-1]
            self.assertEqual(audit["type"], "agent-plan")
            self.assertEqual(audit["mode"], "execute")
            self.assertFalse(audit["ok"])
            self.assertEqual(audit["plan"]["action"], "apply")

    def test_adopt_learned_dry_run_writes_no_overlay_and_audits_domains(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            preserve_openai_group(profile)
            write_rebuild_lock(meta)
            write_learned(
                meta,
                [
                    {
                        "domain": "cdn.openai-example.com",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                    }
                ],
            )
            result = execute_plan(adopt_plan(), profile_path=profile, meta_path=meta)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["mode"], "dry-run")
            self.assertFalse((meta.parent / "adopted-domains.json").exists())
            audit = json.loads(
                (meta.parent / "agent-plan-history.jsonl").read_text(encoding="utf-8").splitlines()[-1]
            )
            self.assertEqual(audit["plan"]["action"], "adopt-learned")
            self.assertEqual(audit["plan"]["service"], "openai")
            self.assertEqual(audit["plan"]["domains"], ["cdn.openai-example.com"])

    def test_adopt_learned_execute_writes_overlay_and_uses_adopt_runtime_attribution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            preserve_openai_group(profile)
            write_rebuild_lock(meta)
            write_learned(
                meta,
                [
                    {
                        "domain": "cdn.openai-example.com",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                    }
                ],
            )
            with (
                mock.patch(
                    "ai_rulec.agent_plan.paths.mihomo_binary",
                    return_value=("/mock/mihomo", None),
                ),
                mock.patch(
                    "ai_rulec.agent_plan._run_adopt_rebuild",
                    return_value={"ok": True, "adopted_domains": 1, "services": 1},
                ) as rebuild,
                mock.patch(
                    "ai_rulec.agent_plan._apply_action",
                    return_value={"ok": True, "runtime_failed": False},
                ) as apply_action,
            ):
                result = execute_plan(adopt_plan(), profile_path=profile, meta_path=meta, yes=True)
            self.assertTrue(result["ok"], result)
            rebuild.assert_called_once()
            apply_action.assert_called_once()
            self.assertEqual(apply_action.call_args.kwargs["runtime_action"], "adopt-learned")
            self.assertEqual(
                apply_action.call_args.kwargs["runtime_details"]["domains"],
                ["cdn.openai-example.com"],
            )
            overlay = json.loads((meta.parent / "adopted-domains.json").read_text(encoding="utf-8"))
            self.assertIn(
                "cdn.openai-example.com",
                overlay["services"]["openai"]["domains"],
            )
            self.assertEqual(result["result"]["adopted"], 1)

    def test_adopt_learned_runtime_failure_rolls_back_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            preserve_openai_group(profile)
            write_rebuild_lock(meta)
            write_learned(
                meta,
                [
                    {
                        "domain": "cdn.openai-example.com",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                    }
                ],
            )
            with (
                mock.patch(
                    "ai_rulec.agent_plan.paths.mihomo_binary",
                    return_value=("/mock/mihomo", None),
                ),
                mock.patch(
                    "ai_rulec.agent_plan._run_adopt_rebuild",
                    return_value={"ok": True, "adopted_domains": 1, "services": 1},
                ),
                mock.patch(
                    "ai_rulec.agent_plan._apply_action",
                    return_value={"ok": False, "runtime_failed": True},
                ),
            ):
                result = execute_plan(adopt_plan(), profile_path=profile, meta_path=meta, yes=True)
            self.assertFalse(result["ok"])
            self.assertEqual(result["result"]["adoption_rollback"], "restored; artifacts rebuilt")
            self.assertFalse((meta.parent / "adopted-domains.json").exists())

    def test_adopt_learned_rebuild_failure_restores_overlay_before_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            preserve_openai_group(profile)
            write_rebuild_lock(meta)
            write_learned(
                meta,
                [
                    {
                        "domain": "cdn.openai-example.com",
                        "services": ["openai"],
                        "evidence": ["brand"],
                        "count": 2,
                    }
                ],
            )
            with (
                mock.patch(
                    "ai_rulec.agent_plan.paths.mihomo_binary",
                    return_value=("/mock/mihomo", None),
                ),
                mock.patch(
                    "ai_rulec.agent_plan._run_adopt_rebuild",
                    side_effect=ValueError("adopt rebuild failed: fixture"),
                ),
                mock.patch("ai_rulec.agent_plan._apply_action") as apply_action,
            ):
                result = execute_plan(adopt_plan(), profile_path=profile, meta_path=meta, yes=True)
            self.assertFalse(result["ok"])
            self.assertIn("adopt rebuild failed", result["error"])
            apply_action.assert_not_called()
            self.assertFalse((meta.parent / "adopted-domains.json").exists())

    def test_doctor_and_rollback_actions_are_validated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = make_layout(Path(tmp))
            doctor = {
                "schema_version": 1,
                "kind": "ai-rulec-plan",
                "actions": [{"type": "doctor", "fix": False}],
            }
            report, action = validate_plan(doctor, profile_path=profile, meta_path=meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertEqual(action["fix"], False)
            result = execute_plan(doctor, profile_path=profile, meta_path=meta)
            self.assertEqual(result["mode"], "dry-run")
            self.assertIn("cache", result["result"])

            rollback = {
                "schema_version": 1,
                "kind": "ai-rulec-plan",
                "actions": [{"type": "rollback", "restore_rules": True}],
            }
            report, action = validate_plan(rollback, profile_path=profile, meta_path=meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertEqual(action["restore_rules"], True)

            missing_meta = Path(tmp) / "missing-meta.yaml"
            report, _action = validate_plan(doctor, profile_path=profile, meta_path=missing_meta)
            self.assertTrue(report["valid"], report["errors"])
            report, _action = validate_plan(apply_plan(), profile_path=profile, meta_path=missing_meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("cannot read build meta" in error for error in report["errors"]))


if __name__ == "__main__":
    unittest.main()
