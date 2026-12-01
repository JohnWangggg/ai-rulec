"""Service-level egress policy propagation and enforcement."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml

from ai_rulec.agent_plan import validate_plan
from ai_rulec.catalog import build_catalog
from ai_rulec.egress import EGRESS_POLICY_KEY, normalize_egress_policy
from ai_rulec.emit import emit_all
from ai_rulec.merge import (
    find_profile_auto_switch_exit_targets,
    find_profile_direct_exit_targets,
    merge_profile,
    meta_prefixes,
)
from ai_rulec.verify import verify_outputs


def service(stability=None, notes=None, direct=None):
    data = {
        "display_name": "Svc",
        "aliases": ["svc"],
        "known_domains": ["svc.example"],
        "known_processes": [],
    }
    if stability is not None or direct is not None:
        data["egress_policy"] = {"stability": stability or "required"}
        if direct is not None:
            data["egress_policy"]["direct"] = direct
        if notes:
            data["egress_policy"]["notes"] = notes
    return data


def meta_config(policy=None):
    meta = {
        "rule-providers": {
            "svc": {"type": "file", "behavior": "classical", "path": "./AI-Rules/svc.yaml"}
        },
        "proxy-groups": [{"name": "AI-svc", "type": "select", "proxies": ["DIRECT"]}],
        "rules": ["RULE-SET,svc,AI-svc"],
    }
    if policy is not None:
        meta[EGRESS_POLICY_KEY] = {"svc": policy}
    return meta


def base_config():
    return {
        "proxies": [{"name": "PROXY"}],
        "proxy-groups": [
            {"name": "手动选择", "type": "select", "proxies": ["PROXY"]},
            {"name": "自动选择", "type": "url-test", "proxies": ["PROXY"]},
        ],
        "rules": ["MATCH,DIRECT"],
    }


class PolicySchemaTests(unittest.TestCase):
    def test_missing_policy_defaults_to_required(self):
        self.assertEqual(
            normalize_egress_policy(None), {"stability": "required", "direct": "forbid"}
        )

    def test_invalid_policy_is_rejected(self):
        for raw in (
            {"stability": "sometimes"},
            {"stability": "required", "unknown": True},
            "required",
            {"stability": "required", "notes": "multi\nline"},
            {"stability": "required", "direct": "sometimes"},
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                normalize_egress_policy(raw, service="svc")

    def test_catalog_and_meta_carry_normalized_policy(self):
        services = {"svc": service("optional", "bulk downloads may fail over")}
        catalog, coverage = build_catalog([], services, {})
        self.assertEqual(
            coverage["services"]["svc"]["egress_policy"]["stability"], "optional"
        )
        with tempfile.TemporaryDirectory() as tmp:
            emit_all(catalog, coverage, services, tmp, formats=("mihomo",))
            meta = yaml.safe_load((Path(tmp) / "mihomo-meta.yaml").read_text(encoding="utf-8"))
            config = yaml.safe_load((Path(tmp) / "mihomo-config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(
            meta[EGRESS_POLICY_KEY]["svc"]["notes"], "bulk downloads may fail over"
        )
        self.assertNotIn(EGRESS_POLICY_KEY, config)

    def test_direct_policy_is_normalized_and_propagated(self):
        services = {"svc": service(direct="warn")}
        catalog, coverage = build_catalog([], services, {})
        policy = coverage["services"]["svc"]["egress_policy"]
        self.assertEqual(policy["direct"], "warn")
        with tempfile.TemporaryDirectory() as tmp:
            emit_all(catalog, coverage, services, tmp, formats=("mihomo",))
            meta = yaml.safe_load((Path(tmp) / "mihomo-meta.yaml").read_text(encoding="utf-8"))
        self.assertEqual(meta[EGRESS_POLICY_KEY]["svc"]["direct"], "warn")


class MergePolicyTests(unittest.TestCase):
    def merge_with_policy(self, policy):
        return merge_profile(
            base_config(),
            meta_config(policy),
            target="自动选择",
            providers_dir="AI-Rules",
        )[1]

    def test_required_and_preferred_auto_switch_targets_are_findings(self):
        for stability in ("required", "preferred"):
            report = self.merge_with_policy({"stability": stability})
            self.assertEqual(len(report["dangerous_exit_targets"]), 1, stability)
            finding = report["dangerous_exit_targets"][0]
            self.assertEqual(finding["service"], "svc")
            self.assertEqual(finding["stability"], stability)
            self.assertEqual(finding["enforcement"], "forbid" if stability == "required" else "warn")
            self.assertTrue(any("auto-switching" in item for item in report["warnings"]))

    def test_optional_service_explicitly_allows_auto_switch_target(self):
        report = self.merge_with_policy({"stability": "optional"})
        self.assertEqual(report["dangerous_exit_targets"], [])
        self.assertEqual(report["warnings"], [])

    def test_legacy_meta_without_policy_defaults_to_required(self):
        report = merge_profile(
            base_config(), meta_config(), target="自动选择", providers_dir="AI-Rules"
        )[1]
        self.assertEqual(report["dangerous_exit_targets"][0]["stability"], "required")

    def test_direct_primary_egress_is_reported_unless_policy_allows_it(self):
        for direct, count in (("forbid", 1), ("warn", 1), ("allow", 0)):
            report = merge_profile(
                base_config(),
                meta_config({"stability": "optional", "direct": direct}),
                target="DIRECT",
                providers_dir="AI-Rules",
            )[1]
            self.assertEqual(len(report["direct_exit_targets"]), count, direct)
            if count:
                finding = report["direct_exit_targets"][0]
                self.assertEqual(finding["service"], "svc")
                self.assertEqual(finding["enforcement"], direct)
                self.assertTrue(any("primary egress is DIRECT" in item for item in report["warnings"]))
            else:
                self.assertFalse(any("primary egress is DIRECT" in item for item in report["warnings"]))

    def test_profile_direct_scanner_respects_service_policy(self):
        profile = {
            "proxy-groups": [
                {"name": "AI-svc", "type": "select", "proxies": ["DIRECT"]},
            ],
            "rules": ["RULE-SET,svc,AI-svc", "MATCH,DIRECT"],
        }
        findings = find_profile_direct_exit_targets(profile)
        self.assertEqual(findings[0]["service"], "svc")
        self.assertEqual(
            find_profile_direct_exit_targets(
                profile, {"svc": {"stability": "required", "direct": "allow"}}
            ),
            [],
        )

    def test_merge_preserves_service_policy_and_parent_for_hyphenated_pack_prefix(self):
        meta = meta_config({"stability": "optional"})
        meta["proxy-groups"][0]["name"] = "EDGE-X-svc"
        meta["rules"] = ["RULE-SET,svc,EDGE-X-svc"]
        merged, report = merge_profile(
            base_config(), meta, target="自动选择", providers_dir="AI-Rules"
        )
        groups = {group["name"]: group for group in merged["proxy-groups"]}
        self.assertIn("EDGE-X-svc", groups)
        self.assertIn("EDGE-X", groups)
        self.assertEqual(meta_prefixes(meta), {"EDGE-X"})
        self.assertEqual(report["dangerous_exit_targets"], [])
        self.assertEqual(report["warnings"], [])

        reserved_base = base_config()
        reserved_base["proxy-groups"].append(
            {"name": "EDGE-X-svc", "type": "select", "proxies": ["PROXY"]}
        )
        with self.assertRaisesRegex(ValueError, "reserved"):
            merge_profile(reserved_base, meta, target="EDGE-X-svc", providers_dir="AI-Rules")

    def test_profile_scanner_uses_rule_service_for_hyphenated_pack_prefix(self):
        profile = {
            "proxy-groups": [
                {"name": "自动选择", "type": "url-test", "proxies": ["PROXY"]},
                {"name": "EDGE-X-svc", "type": "select", "proxies": ["自动选择", "DIRECT"]},
            ],
            "rules": ["RULE-SET,svc,EDGE-X-svc", "MATCH,DIRECT"],
        }
        findings = find_profile_auto_switch_exit_targets(profile)
        self.assertEqual(findings[0]["service"], "svc")
        self.assertEqual(
            find_profile_auto_switch_exit_targets(
                profile, {"svc": {"stability": "optional"}}
            ),
            [],
        )


class VerifyPolicyTests(unittest.TestCase):
    def write_outdir(self, root: Path, group_type="url-test"):
        rules = root / "AI-Rules"
        rules.mkdir(parents=True)
        (rules / "svc.yaml").write_text("payload:\n  - DOMAIN-SUFFIX,svc.example\n", encoding="utf-8")
        providers = {"svc": {"type": "file", "behavior": "classical", "path": "./AI-Rules/svc.yaml"}}
        groups = [{"name": "AI-svc", "type": group_type, "proxies": ["DIRECT"]}]
        for filename in ("mihomo-meta.yaml", "mihomo-config.yaml"):
            (root / filename).write_text(
                yaml.safe_dump({"rule-providers": providers, "proxy-groups": groups, "rules": ["RULE-SET,svc,AI-svc"]}),
                encoding="utf-8",
            )

    def report(self, stability, direct=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_outdir(root)
            policy = {"stability": stability}
            if direct is not None:
                policy["direct"] = direct
            coverage = {
                "services": {"svc": {"egress_policy": policy}},
                "summary": {},
            }
            return verify_outputs(str(root), coverage)

    def test_optional_generated_urltest_group_is_allowed(self):
        report = self.report("optional")
        self.assertEqual(report["checks"]["dangerous_exit_groups"], [])
        self.assertFalse(any("AI-svc" in item for item in report["warnings"]))

    def test_preferred_generated_urltest_group_still_warns(self):
        report = self.report("preferred")
        self.assertTrue(any("egress stability preferred" in item for item in report["warnings"]))
        self.assertIn("mihomo-meta.yaml:AI-svc", report["checks"]["dangerous_exit_groups"])

    def test_verify_exposes_direct_policy_without_flagging_template_placeholder(self):
        report = self.report("optional")
        self.assertEqual(report["checks"]["egress_policies"]["svc"], "optional")
        self.assertEqual(
            report["checks"]["egress_policy_details"]["svc"],
            {"stability": "optional", "direct": "forbid"},
        )
        self.assertNotIn("direct_exit_groups", report["checks"])
        self.assertFalse(any("primary DIRECT egress" in item for item in report["warnings"]))


class AgentPlanPolicyTests(unittest.TestCase):
    def layout(self, root: Path, policy):
        profile = root / "profiles" / "demo.yaml"
        profile.parent.mkdir(parents=True)
        profile.write_text(
            yaml.safe_dump(
                {
                    "proxy-groups": [
                        {"name": "手动选择", "type": "select", "proxies": ["DIRECT"]},
                        {"name": "自动选择", "type": "url-test", "proxies": ["DIRECT"]},
                    ],
                    "rules": ["MATCH,DIRECT"],
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )
        meta = root / "out" / "mihomo-meta.yaml"
        meta.parent.mkdir(parents=True)
        meta.write_text(yaml.safe_dump(meta_config(policy), allow_unicode=True), encoding="utf-8")
        return profile, meta

    def validate(self, policy, mapping=None):
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = self.layout(Path(tmp), policy)
            plan = {
                "schema_version": 1,
                "kind": "ai-rulec-plan",
                "summary": "route svc",
                "actions": [{"type": "apply", "mapping": mapping or {"svc": "自动选择"}}],
            }
            return validate_plan(plan, profile_path=profile, meta_path=meta)[0]

    def test_agent_plan_required_rejects_auto_switch(self):
        report = self.validate({"stability": "required"})
        self.assertFalse(report["valid"])
        self.assertTrue(any("stability=required" in item for item in report["errors"]))

    def test_agent_plan_preferred_warns_but_validates(self):
        report = self.validate({"stability": "preferred"})
        self.assertTrue(report["valid"], report["errors"])
        self.assertTrue(any("stability=preferred" in item for item in report["warnings"]))

    def test_agent_plan_optional_accepts_auto_switch(self):
        report = self.validate({"stability": "optional"})
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["warnings"], [])

    def test_agent_plan_forbids_direct_mapping_by_default(self):
        report = self.validate({"stability": "optional"}, mapping={"svc": "DIRECT"})
        self.assertFalse(report["valid"])
        self.assertTrue(any("DIRECT bypasses the proxy path" in item for item in report["errors"]))

    def test_agent_plan_forbids_direct_fallback_target_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile, meta = self.layout(Path(tmp), {"stability": "optional"})
            plan = {
                "schema_version": 1,
                "kind": "ai-rulec-plan",
                "summary": "fall back to direct",
                "actions": [{"type": "apply", "target": "DIRECT"}],
            }
            report, _action = validate_plan(plan, profile_path=profile, meta_path=meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("unmapped services direct=forbid" in item for item in report["errors"]))

    def test_agent_plan_warns_or_allows_direct_mapping_by_policy(self):
        report = self.validate(
            {"stability": "optional", "direct": "warn"}, mapping={"svc": "DIRECT"}
        )
        self.assertTrue(report["valid"], report["errors"])
        self.assertTrue(any("direct=warn" in item for item in report["warnings"]))

        report = self.validate(
            {"stability": "optional", "direct": "allow"}, mapping={"svc": "DIRECT"}
        )
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["warnings"], [])

    def test_agent_plan_rejects_unmapped_direct_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, meta = self.layout(root, {"stability": "optional"})
            data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            data["proxy-groups"] = [{"name": "Out", "type": "select", "proxies": ["DIRECT"]}]
            profile.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
            meta_data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            meta_data["rule-providers"]["openai"] = {
                "type": "file", "behavior": "classical", "path": "./AI-Rules/openai.yaml"
            }
            meta_data["proxy-groups"].append(
                {"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]}
            )
            meta_data["rules"].insert(0, "RULE-SET,openai,AI-openai")
            meta_data[EGRESS_POLICY_KEY]["openai"] = {"stability": "required"}
            meta.write_text(yaml.safe_dump(meta_data, allow_unicode=True), encoding="utf-8")
            plan = {
                "schema_version": 1,
                "kind": "ai-rulec-plan",
                "summary": "apply without explicit egress",
                "actions": [{"type": "apply", "mapping": {"svc": "Out"}}],
            }
            report, _action = validate_plan(plan, profile_path=profile, meta_path=meta)
            self.assertFalse(report["valid"])
            self.assertTrue(any("fall back to DIRECT" in item for item in report["errors"]))

    def test_existing_direct_group_warns_without_blocking_unrelated_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, meta = self.layout(root, {"stability": "optional"})
            data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            data["proxy-groups"] = [
                {"name": "Out", "type": "select", "proxies": ["DIRECT"]},
                {"name": "AI-svc", "type": "select", "proxies": ["DIRECT"]},
            ]
            data["rules"] = ["RULE-SET,svc,AI-svc", "MATCH,DIRECT"]
            profile.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")

            meta_data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            meta_data["rule-providers"]["openai"] = {
                "type": "file", "behavior": "classical", "path": "./AI-Rules/openai.yaml"
            }
            meta_data["proxy-groups"].append(
                {"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]}
            )
            meta_data["rules"].insert(0, "RULE-SET,openai,AI-openai")
            meta_data[EGRESS_POLICY_KEY]["openai"] = {"stability": "required"}
            meta.write_text(yaml.safe_dump(meta_data, allow_unicode=True), encoding="utf-8")

            plan = {
                "schema_version": 1,
                "kind": "ai-rulec-plan",
                "summary": "pin openai while preserving svc",
                "actions": [{"type": "apply", "mapping": {"openai": "Out"}}],
            }
            report, _action = validate_plan(plan, profile_path=profile, meta_path=meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertTrue(
                any("pre-existing primary DIRECT egress" in item for item in report["warnings"]),
                report["warnings"],
            )

    def test_agent_plan_exposes_policy_in_validation_report(self):
        report = self.validate({"stability": "optional"}, mapping={"svc": "手动选择"})
        self.assertEqual(report["build_meta"]["egress_policies"]["svc"]["stability"], "optional")

    def test_default_auto_switch_target_is_judged_by_unmapped_service_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, meta = self.layout(root, {"stability": "optional"})
            data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            data["rule-providers"]["openai"] = {
                "type": "file", "behavior": "classical", "path": "./AI-Rules/openai.yaml"
            }
            data["proxy-groups"].append({"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]})
            data["rules"].insert(0, "RULE-SET,openai,AI-openai")
            data[EGRESS_POLICY_KEY]["openai"] = {"stability": "required"}
            meta.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
            plan = {
                "schema_version": 1,
                "kind": "ai-rulec-plan",
                "summary": "pin required service, leave optional service on failover",
                "actions": [{
                    "type": "apply",
                    "mapping": {"openai": "手动选择"},
                    "target": "自动选择",
                }],
            }
            report, action = validate_plan(plan, profile_path=profile, meta_path=meta)
            self.assertTrue(report["valid"], report["errors"])
            self.assertEqual(report["warnings"], [])
            self.assertEqual(action["target"], "自动选择")


if __name__ == "__main__":
    unittest.main()
