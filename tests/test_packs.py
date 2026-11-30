"""Service pack loading: registry, prefixes, and cross-pack id uniqueness."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ai_rulec import defaults
from ai_rulec.packs import PackError, load_packs, load_registry, select_packs

REGISTRY = defaults.resolve("packs")


class LoadPacksTests(unittest.TestCase):
    def test_default_registry_has_ai_and_dev(self):
        registry = load_registry(REGISTRY)
        self.assertIn("ai", registry)
        self.assertIn("dev", registry)
        self.assertEqual(registry["ai"]["prefix"], "AI")
        self.assertEqual(registry["dev"]["prefix"], "DEV")

    def test_ai_pack_keeps_the_original_catalog(self):
        services, packs = load_packs(["ai"], registry_path=REGISTRY)
        self.assertEqual(packs["ai"]["prefix"], "AI")
        self.assertIn("openai", services)
        self.assertIn("meta", services)
        self.assertIn("codebuddy", services)
        self.assertIn("copilot.tencent.com", services["codebuddy"]["known_domains"])
        self.assertNotIn("copilot", services["codebuddy"]["aliases"])
        self.assertTrue(all(item["pack"] == "ai" for item in services.values()))

    def test_ai_and_dev_merge_with_distinct_ids(self):
        services, packs = load_packs(["ai", "dev"], registry_path=REGISTRY)
        self.assertEqual({"ai", "dev"}, set(packs))
        for name in ("github", "npm", "pypi", "docker", "huggingface"):
            self.assertEqual(services[name]["pack"], "dev", name)
        self.assertEqual(services["openai"]["pack"], "ai")
        self.assertEqual(len(services), len(set(services)))

    def test_all_selects_every_pack(self):
        registry = load_registry(REGISTRY)
        self.assertEqual(select_packs(["all"], registry), list(registry))
        self.assertEqual(select_packs(None, registry), list(registry))

    def test_dev_pack_covers_the_main_toolchains(self):
        services, _ = load_packs(["dev"], registry_path=REGISTRY)
        for name in (
            "github", "gitlab", "npm", "pypi", "docker", "huggingface",
            "crates", "maven", "goproxy", "nuget", "rubygems", "homebrew",
        ):
            self.assertIn(name, services, name)
            self.assertEqual(services[name]["pack"], "dev", name)

    def test_dev_service_ids_do_not_collide_with_ai_pack(self):
        services, _ = load_packs(["ai", "dev"], registry_path=REGISTRY)
        # load_packs already rejects duplicates; assert the merge is total.
        self.assertEqual(len(services), len(set(services)))
        for name in ("gitlab", "crates", "maven", "goproxy", "nuget", "rubygems", "homebrew"):
            self.assertIn(name, services, name)

    def test_every_dev_service_has_at_least_one_probe(self):
        services, _ = load_packs(["dev"], registry_path=REGISTRY)
        for name, cfg in services.items():
            probes = cfg.get("probes") or []
            self.assertTrue(probes, f"{name}: no probes")
            for probe in probes:
                self.assertIn(probe.get("type"), ("http", "command"), name)
                if probe["type"] == "command":
                    self.assertIn("timeout", probe, name)

    def test_no_domain_is_shared_between_dev_services(self):
        services, _ = load_packs(["dev"], registry_path=REGISTRY)
        owner: dict[str, str] = {}
        for name, cfg in services.items():
            for domain in cfg.get("known_domains") or []:
                self.assertNotIn(
                    domain, owner,
                    f"{domain} claimed by both {owner.get(domain)} and {name}",
                )
                owner[domain] = name

    def test_unknown_pack_lists_available_names(self):
        with self.assertRaises(PackError) as ctx:
            load_packs(["nope"], registry_path=REGISTRY)
        self.assertIn("unknown pack", str(ctx.exception))
        self.assertIn("ai", str(ctx.exception))

    def test_duplicate_service_across_packs_is_rejected(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "one.yaml").write_text(
                "services:\n  shared:\n    display_name: A\n", encoding="utf-8"
            )
            (root / "two.yaml").write_text(
                "services:\n  shared:\n    display_name: B\n", encoding="utf-8"
            )
            (root / "packs.yaml").write_text(
                "packs:\n"
                "  one: {prefix: ONE, services: one.yaml}\n"
                "  two: {prefix: TWO, services: two.yaml}\n",
                encoding="utf-8",
            )
            with self.assertRaises(PackError) as ctx:
                load_packs(["one", "two"], registry_path=root / "packs.yaml")
            self.assertIn("defined by both", str(ctx.exception))

    def test_missing_services_file_is_a_pack_error(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "packs.yaml").write_text(
                "packs:\n  broken: {prefix: B, services: missing.yaml}\n",
                encoding="utf-8",
            )
            with self.assertRaises(PackError) as ctx:
                load_packs(["broken"], registry_path=root / "packs.yaml")
            self.assertIn("cannot read pack", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()


class PackLayoutTests(unittest.TestCase):
    def test_surge_fragment_creates_one_parent_per_prefix(self):
        from ai_rulec.formats import surge_fragment

        text = surge_fragment(
            ["openai", "github"],
            "PROXY",
            groups={"openai": "AI-openai", "github": "DEV-github"},
        )
        self.assertIn("AI-openai = select, PROXY, DIRECT", text)
        self.assertIn("DEV-github = select, PROXY, DIRECT", text)
        self.assertIn("AI = select, AI-openai, DIRECT", text)
        self.assertIn("DEV = select, DEV-github, DIRECT", text)
        self.assertIn("RULE-SET,AI-Rules/github.list,DEV-github", text)

    def test_merge_removes_rules_for_every_pack(self):
        from ai_rulec.merge import merge_profile

        meta = {
            "proxy-groups": [
                {"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]},
                {"name": "DEV-github", "type": "select", "proxies": ["DIRECT"]},
                {"name": "AI", "type": "select", "proxies": ["AI-openai"]},
                {"name": "DEV", "type": "select", "proxies": ["DEV-github"]},
            ],
            "rule-providers": {
                "openai": {"type": "file", "path": "AI-Rules/openai.yaml"},
                "github": {"type": "file", "path": "AI-Rules/github.yaml"},
            },
            "rules": [
                "RULE-SET,openai,AI-openai",
                "RULE-SET,github,DEV-github",
                "MATCH,DIRECT",
            ],
        }
        base = {
            "proxies": [],
            "proxy-groups": [
                {"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]},
                {"name": "DEV-github", "type": "select", "proxies": ["DIRECT"]},
                {"name": "AI", "type": "select", "proxies": ["AI-openai"]},
                {"name": "DEV", "type": "select", "proxies": ["DEV-github"]},
            ],
            "rules": [
                "RULE-SET,openai,AI-openai",
                "RULE-SET,github,DEV-github",
                "MATCH,DIRECT",
            ],
            "rule-providers": {
                "openai": {"type": "file", "path": "AI-Rules/openai.yaml"},
                "github": {"type": "file", "path": "AI-Rules/github.yaml"},
            },
        }
        merged, report = merge_profile(
            base,
            meta,
            target="DIRECT",
            providers_dir="/tmp",
            output_dir="/tmp",
            replace_existing=True,
        )
        self.assertEqual(report["rules_removed"], 2)
        self.assertEqual(
            [r for r in merged["rules"] if r.startswith("RULE-SET")],
            ["RULE-SET,openai,AI-openai", "RULE-SET,github,DEV-github"],
        )
        self.assertNotIn("AI-DEV", [g["name"] for g in merged["proxy-groups"]])
