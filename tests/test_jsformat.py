from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from ai_rulec.jsformat import flclash_override

NODE = shutil.which("node")


def sample_config() -> dict:
    return {
        "port": 7890,
        "mode": "rule",
        "proxies": [
            {"name": "HK-01", "type": "ss", "server": "hk.example.com"},
        ],
        "proxy-groups": [
            {"name": "手动选择", "type": "select", "proxies": ["HK-01", "DIRECT"]},
            {"name": "自动选择", "type": "url-test", "proxies": ["HK-01"]},
            {"name": "PROXY", "type": "select", "proxies": ["手动选择"]},
            {"name": "node-list", "type": "load-balance", "proxies": ["HK-01"]},
        ],
        "rules": [
            "DOMAIN-SUFFIX,lan,DIRECT",
            "RULE-SET,openai,AI-openai",
            "GEOIP,CN,DIRECT",
            "MATCH,手动选择",
        ],
        "rule-providers": {
            "openai": {
                "type": "file",
                "behavior": "classical",
                "path": "./AI-Rules/openai.yaml",
            }
        },
        "dns": {"enable": True},
        "tun": {"enable": False},
    }


def evaluate(source: str, config: dict) -> dict:
    """Run the override in node, checking the file first like FlClash would not."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "override.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(source)
        check = subprocess.run(
            [NODE, "--check", path], capture_output=True, text=True, timeout=30
        )
        if check.returncode != 0:
            raise AssertionError(f"node --check failed: {check.stderr}")
        runner = os.path.join(tmp, "run.js")
        with open(runner, "w", encoding="utf-8") as fh:
            fh.write(source)
            fh.write("\nconst __input = ")
            fh.write(json.dumps(config, ensure_ascii=False))
            fh.write(";\n")
            fh.write("process.stdout.write(JSON.stringify(main(__input)));\n")
        result = subprocess.run(
            [NODE, runner], capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            raise AssertionError(f"node failed: {result.stderr}")
        return json.loads(result.stdout)


def group_by_name(config: dict, name: str) -> dict:
    for group in config["proxy-groups"]:
        if group.get("name") == name:
            return group
    raise AssertionError(f"group {name!r} missing from {config['proxy-groups']}")


def names(config: dict) -> list[str]:
    return [group["name"] for group in config["proxy-groups"]]


@unittest.skipIf(NODE is None, "node is required to evaluate the override")
class FlClashOverrideTests(unittest.TestCase):
    def test_sample_config_picks_auto_and_inserts_before_match(self) -> None:
        source = flclash_override(
            ["openai"],
            {"openai": "AI-openai"},
            {"ai": "AI"},
        )
        self.assertIn("const main = (config) => {", source)
        config = evaluate(source, sample_config())

        # 自动选择 wins over the earlier 手动选择: well-known names first.
        self.assertEqual(
            group_by_name(config, "AI-openai")["proxies"], ["自动选择", "DIRECT"]
        )
        self.assertEqual(group_by_name(config, "AI")["proxies"], ["AI-openai", "DIRECT"])
        self.assertEqual(names(config)[-2:], ["AI-openai", "AI"])
        self.assertEqual(
            config["rules"],
            [
                "DOMAIN-SUFFIX,lan,DIRECT",
                "GEOIP,CN,DIRECT",
                "RULE-SET,openai,AI-openai",
                "MATCH,手动选择",
            ],
        )
        # Untouched sections keep the profile's values.
        self.assertEqual(config["proxies"], sample_config()["proxies"])
        self.assertEqual(
            config["rule-providers"], sample_config()["rule-providers"]
        )
        self.assertEqual(config["dns"], {"enable": True})
        self.assertEqual(config["tun"], {"enable": False})

    def test_explicit_target_beats_discovery(self) -> None:
        source = flclash_override(
            ["openai"],
            {"openai": "AI-openai"},
            {"ai": "AI"},
            target="PROXY",
        )
        config = evaluate(source, sample_config())
        self.assertEqual(
            group_by_name(config, "AI-openai")["proxies"], ["PROXY", "DIRECT"]
        )
        self.assertEqual(group_by_name(config, "AI")["proxies"], ["AI-openai", "DIRECT"])

    def test_second_run_is_idempotent(self) -> None:
        source = flclash_override(
            ["openai"],
            {"openai": "AI-openai"},
            {"ai": "AI"},
        )
        first = evaluate(source, sample_config())
        second = evaluate(source, first)
        self.assertEqual(first, second)
        self.assertEqual(names(second).count("AI-openai"), 1)
        self.assertEqual(names(second).count("AI"), 1)
        self.assertEqual(second["rules"].count("RULE-SET,openai,AI-openai"), 1)

    def test_stale_generated_groups_and_rules_are_replaced(self) -> None:
        source = flclash_override(
            ["openai"],
            {"openai": "AI-openai"},
            {"ai": "AI"},
        )
        config = sample_config()
        config["proxy-groups"].append(
            {"name": "AI-openai", "type": "url-test", "proxies": ["HK-01"]}
        )
        config["proxy-groups"].append(
            {"name": "AI", "type": "select", "proxies": ["AI-openai"]}
        )
        config["rules"].append("RULE-SET,openai,AI-openai")
        patched = evaluate(source, config)
        self.assertEqual(names(patched).count("AI-openai"), 1)
        self.assertEqual(names(patched).count("AI"), 1)
        group = group_by_name(patched, "AI-openai")
        self.assertEqual(group["type"], "select")
        self.assertEqual(group["proxies"], ["自动选择", "DIRECT"])
        self.assertEqual(
            patched["rules"].count("RULE-SET,openai,AI-openai"), 1
        )

    def test_parent_groups_collect_their_own_children(self) -> None:
        source = flclash_override(
            ["openai", "github"],
            {"openai": "AI-openai", "github": "DEV-github"},
            {"ai": "AI", "dev": "DEV"},
        )
        config = evaluate(source, sample_config())
        self.assertEqual(group_by_name(config, "AI")["proxies"], ["AI-openai", "DIRECT"])
        self.assertEqual(
            group_by_name(config, "DEV")["proxies"], ["DEV-github", "DIRECT"]
        )
        self.assertEqual(names(config)[-4:], ["AI-openai", "DEV-github", "AI", "DEV"])
        self.assertIn("RULE-SET,github,DEV-github", config["rules"])

    def test_mapping_overrides_one_service(self) -> None:
        source = flclash_override(
            ["openai", "github"],
            {"openai": "AI-openai", "github": "DEV-github"},
            {"ai": "AI", "dev": "DEV"},
            mapping={"openai": "手动选择"},
        )
        config = evaluate(source, sample_config())
        self.assertEqual(
            group_by_name(config, "AI-openai")["proxies"],
            ["手动选择", "DIRECT"],
        )
        self.assertEqual(
            group_by_name(config, "DEV-github")["proxies"],
            ["自动选择", "DIRECT"],
        )

    def test_missing_match_appends_one(self) -> None:
        source = flclash_override(
            ["openai"],
            {"openai": "AI-openai"},
            {"ai": "AI"},
        )
        config = sample_config()
        config["rules"] = ["DOMAIN-SUFFIX,lan,DIRECT"]
        patched = evaluate(source, config)
        self.assertEqual(
            patched["rules"],
            [
                "DOMAIN-SUFFIX,lan,DIRECT",
                "RULE-SET,openai,AI-openai",
                "MATCH,DIRECT",
            ],
        )

    def test_no_known_group_falls_back_to_direct(self) -> None:
        source = flclash_override(
            ["openai"],
            {"openai": "AI-openai"},
            {"ai": "AI"},
        )
        config = sample_config()
        config["proxy-groups"] = [
            {"name": "node-list", "type": "load-balance", "proxies": ["HK-01"]}
        ]
        patched = evaluate(source, config)
        self.assertEqual(
            group_by_name(patched, "AI-openai")["proxies"], ["DIRECT"]
        )
        self.assertEqual(group_by_name(patched, "AI")["proxies"], ["AI-openai", "DIRECT"])

    def test_missing_group_name_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            flclash_override(["openai"], {}, {"ai": "AI"})


if __name__ == "__main__":
    unittest.main()
