"""verify_outputs dangerous-exit-group checks.

AI/Dev groups must stay manual-select: url-test/fallback/load-balance (or
sing-box urltest) re-pick the node mid-session, which changes the exit IP,
breaks streaming responses and trips service risk control.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

import yaml

from ai_rulec.verify import verify_outputs

COVERAGE = {"services": {}, "summary": {}}


def _write_mihomo_outdir(directory: str, groups: list[dict]) -> None:
    rules_dir = os.path.join(directory, "AI-Rules")
    os.makedirs(rules_dir, exist_ok=True)
    with open(os.path.join(rules_dir, "openai.yaml"), "w", encoding="utf-8") as fh:
        yaml.safe_dump({"payload": ["DOMAIN,openai.com"]}, fh)
    providers = {
        "openai": {
            "type": "file",
            "behavior": "classical",
            "format": "yaml",
            "path": "./AI-Rules/openai.yaml",
        }
    }
    rules = ["RULE-SET,openai,AI-openai", "MATCH,DIRECT"]
    meta = {"rule-providers": providers, "proxy-groups": groups, "rules": rules}
    with open(os.path.join(directory, "mihomo-meta.yaml"), "w", encoding="utf-8") as fh:
        yaml.safe_dump(meta, fh)
    config = {"proxy-groups": groups, "rule-providers": providers, "rules": rules}
    with open(os.path.join(directory, "mihomo-config.yaml"), "w", encoding="utf-8") as fh:
        yaml.safe_dump(config, fh)


def _write_singbox_outdir(directory: str, outbounds: list[dict]) -> None:
    singbox = os.path.join(directory, "singbox")
    rules_dir = os.path.join(singbox, "AI-Rules")
    os.makedirs(rules_dir, exist_ok=True)
    with open(os.path.join(rules_dir, "openai.json"), "w", encoding="utf-8") as fh:
        json.dump(
            {"version": 3, "rules": [{"domain": ["openai.com"]}]}, fh
        )
    with open(os.path.join(directory, "lock.json"), "w", encoding="utf-8") as fh:
        json.dump({"formats": ["sing-box"]}, fh)
    config = {"outbounds": outbounds}
    with open(os.path.join(singbox, "config.json"), "w", encoding="utf-8") as fh:
        json.dump(config, fh)


def _select_groups() -> list[dict]:
    return [
        {"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]},
        {"name": "AI", "type": "select", "proxies": ["AI-openai", "DIRECT"]},
    ]


class MihomoGroupTypeTests(unittest.TestCase):
    def _report(self, groups: list[dict]) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            _write_mihomo_outdir(directory, groups)
            return verify_outputs(directory, COVERAGE)

    def test_select_groups_do_not_warn(self) -> None:
        report = self._report(_select_groups())
        self.assertEqual(report["checks"].get("dangerous_exit_groups"), [])
        self.assertFalse(
            any("auto-switching" in warning for warning in report["warnings"]),
            report["warnings"],
        )

    def test_url_test_group_warns_and_names_group(self) -> None:
        groups = _select_groups()
        groups[0]["type"] = "url-test"
        report = self._report(groups)
        matches = [
            warning
            for warning in report["warnings"]
            if "AI-openai" in warning and "url-test" in warning
        ]
        self.assertTrue(matches, report["warnings"])
        self.assertTrue(any("select" in warning for warning in matches))
        self.assertIn("mihomo-meta.yaml:AI-openai", report["checks"]["dangerous_exit_groups"])

    def test_fallback_and_load_balance_warn(self) -> None:
        for bad_type in ("fallback", "load-balance"):
            groups = _select_groups()
            groups[0]["type"] = bad_type
            report = self._report(groups)
            self.assertTrue(
                any(bad_type in warning for warning in report["warnings"]),
                (bad_type, report["warnings"]),
            )

    def test_parent_group_warns(self) -> None:
        groups = _select_groups()
        groups[1]["type"] = "url-test"
        report = self._report(groups)
        self.assertTrue(
            any(
                " AI " in warning or "group AI is" in warning
                for warning in report["warnings"]
            ),
            report["warnings"],
        )

    def test_non_pack_group_does_not_warn(self) -> None:
        groups = _select_groups() + [
            {"name": "HK-auto", "type": "url-test", "proxies": ["DIRECT"]}
        ]
        report = self._report(groups)
        self.assertFalse(
            any("HK-auto" in warning for warning in report["warnings"]),
            report["warnings"],
        )

    def test_dev_prefix_warns(self) -> None:
        groups = _select_groups() + [
            {"name": "DEV-github", "type": "url-test", "proxies": ["DIRECT"]}
        ]
        report = self._report(groups)
        self.assertTrue(
            any("DEV-github" in warning for warning in report["warnings"]),
            report["warnings"],
        )

    def test_no_pack_groups_no_false_positive(self) -> None:
        groups = [{"name": "Proxy", "type": "url-test", "proxies": ["DIRECT"]}]
        report = self._report(groups)
        self.assertFalse(
            any("auto-switching" in warning for warning in report["warnings"]),
            report["warnings"],
        )
        self.assertEqual(report["checks"].get("dangerous_exit_groups"), [])


class MihomoDomainProviderSyntaxTests(unittest.TestCase):
    def _write_domain_provider(self, directory: str, payload: list[str]) -> None:
        rules_dir = os.path.join(directory, "AI-Rules")
        with open(os.path.join(rules_dir, "openai.domain.yaml"), "w", encoding="utf-8") as fh:
            yaml.safe_dump({"payload": payload}, fh)
        for filename in ("mihomo-meta.yaml", "mihomo-config.yaml"):
            path = os.path.join(directory, filename)
            with open(path, encoding="utf-8") as fh:
                data = yaml.safe_load(fh)
            data["rule-providers"]["openai-domain"] = {
                "type": "file",
                "behavior": "domain",
                "format": "yaml",
                "path": "./AI-Rules/openai.domain.yaml",
            }
            data["rules"].insert(0, "RULE-SET,openai-domain,AI-openai")
            with open(path, "w", encoding="utf-8") as fh:
                yaml.safe_dump(data, fh)

    def test_plus_dot_domainset_entries_are_valid(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _write_mihomo_outdir(directory, _select_groups())
            self._write_domain_provider(directory, ["+.openai.com"])
            report = verify_outputs(directory, COVERAGE)
            self.assertFalse(
                any("invalid domain-set entry" in error for error in report["errors"]),
                report["errors"],
            )

    def test_classical_rule_text_is_invalid_in_domain_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _write_mihomo_outdir(directory, _select_groups())
            self._write_domain_provider(directory, ["DOMAIN-SUFFIX,openai.com"])
            report = verify_outputs(directory, COVERAGE)
            self.assertTrue(
                any("invalid domain-set entry" in error for error in report["errors"]),
                report["errors"],
            )


class SingboxOutboundTypeTests(unittest.TestCase):
    def _report(self, outbounds: list[dict]) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            _write_singbox_outdir(directory, outbounds)
            return verify_outputs(directory, COVERAGE)

    def test_selector_is_safe(self) -> None:
        report = self._report(
            [{"type": "selector", "tag": "AI-openai", "outbounds": ["direct"]}]
        )
        self.assertFalse(
            any("auto-switching" in warning for warning in report["warnings"]),
            report["warnings"],
        )

    def test_urltest_warns_and_names_tag(self) -> None:
        report = self._report(
            [{"type": "urltest", "tag": "AI-openai", "outbounds": ["a", "b"]}]
        )
        matches = [
            warning
            for warning in report["warnings"]
            if "AI-openai" in warning and "urltest" in warning
        ]
        self.assertTrue(matches, report["warnings"])
        self.assertTrue(any("selector" in warning for warning in matches))
        self.assertIn(
            "singbox/config.json:AI-openai", report["checks"]["dangerous_exit_groups"]
        )

    def test_non_pack_urltest_does_not_warn(self) -> None:
        report = self._report(
            [{"type": "urltest", "tag": "Auto", "outbounds": ["a", "b"]}]
        )
        self.assertFalse(
            any("auto-switching" in warning for warning in report["warnings"]),
            report["warnings"],
        )


if __name__ == "__main__":
    unittest.main()


class CurationWarningTests(unittest.TestCase):
    """verify surfaces curation self-consistency bugs as count-only warnings."""

    def _run(self, curation: dict) -> tuple[list[str], dict]:
        from ai_rulec.verify import _collect_warnings

        warnings: list[str] = []
        checks: dict = {}
        coverage = {
            "summary": {},
            "conflicts": {"curation": curation},
        }
        _collect_warnings(coverage, None, warnings, checks)
        return warnings, checks

    def test_duplicate_known_domains_warns_with_count_only(self) -> None:
        warnings, checks = self._run(
            {
                "duplicate_known_domains": {"dup.example.com": ["a", "b"]},
                "shared_apex_overclaims": {},
                "alias_collisions": {},
            }
        )
        self.assertTrue(any("duplicate known_domains: 1" in w for w in warnings))
        self.assertFalse(any("dup.example.com" in w for w in warnings))
        self.assertEqual(checks["curation"]["duplicate_known_domains"], 1)

    def test_shared_apex_overclaim_warns(self) -> None:
        warnings, _ = self._run(
            {
                "duplicate_known_domains": {},
                "shared_apex_overclaims": {"sentry.io": "alpha"},
                "alias_collisions": {},
            }
        )
        self.assertTrue(any("shared-apex overclaims: 1" in w for w in warnings))

    def test_alias_collision_warns(self) -> None:
        warnings, _ = self._run(
            {
                "duplicate_known_domains": {},
                "shared_apex_overclaims": {},
                "alias_collisions": {"copilot": ["copilot", "other"]},
            }
        )
        self.assertTrue(any("alias collisions: 1" in w for w in warnings))

    def test_clean_curation_produces_no_warnings(self) -> None:
        warnings, checks = self._run(
            {
                "duplicate_known_domains": {},
                "shared_apex_overclaims": {},
                "alias_collisions": {},
            }
        )
        self.assertFalse(any("curation" in w for w in warnings))
        self.assertEqual(
            checks["curation"],
            {
                "duplicate_known_domains": 0,
                "shared_apex_overclaims": 0,
                "alias_collisions": 0,
            },
        )

    def test_missing_curation_section_is_tolerated(self) -> None:
        # coverage.json written by an older ai-rulec has no curation key.
        warnings, checks = self._run({})
        self.assertFalse(any("curation" in w for w in warnings))
        self.assertIn("curation", checks)


class SourceMatrixWarningTests(unittest.TestCase):
    """verify surfaces silently-empty sources; unrouted noise does not warn."""

    def _run(self, sources) -> tuple[list[str], dict]:
        from ai_rulec.verify import _collect_warnings

        warnings: list[str] = []
        checks: dict = {}
        coverage = {"summary": {}, "conflicts": {}, "sources": sources}
        _collect_warnings(coverage, None, warnings, checks)
        return warnings, checks

    def test_empty_source_warns_and_names_source(self) -> None:
        # Source names are public upstream metadata, safe to name directly.
        warnings, checks = self._run(
            {
                "jinx": {"domain_rules": 10, "empty": False},
                "deadsrc": {"domain_rules": 0, "empty": True},
            }
        )
        self.assertTrue(any("deadsrc" in w for w in warnings))
        self.assertEqual(checks["sources"], {"total": 2, "empty": 1})

    def test_unrouted_domains_do_not_warn(self) -> None:
        warnings, _ = self._run(
            {"loyalsoldier": {"domain_rules": 100, "unrouted_domains": 30, "empty": False}}
        )
        self.assertFalse(any("sources" in w for w in warnings))

    def test_missing_sources_section_is_tolerated(self) -> None:
        from ai_rulec.verify import _collect_warnings

        warnings: list[str] = []
        checks: dict = {}
        _collect_warnings({"summary": {}, "conflicts": {}}, None, warnings, checks)
        self.assertNotIn("sources", checks)
