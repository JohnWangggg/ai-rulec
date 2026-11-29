from __future__ import annotations

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

VALID_READ_TIMINGS = {"startup", "per-request", "unknown"}
REQUIRED_KEYS = {"env_vars", "socks5", "config_file", "read_timing", "notes"}


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class ProxyBehaviorSchemaTest(unittest.TestCase):
    """proxy_behavior is optional in the schema, but when present every
    agent entry must carry all five sub-fields with the right types."""

    def check_entry(self, agent: str, pb: object) -> None:
        self.assertIsInstance(pb, dict, f"{agent}: proxy_behavior must be a mapping")
        missing = REQUIRED_KEYS - set(pb)
        self.assertFalse(missing, f"{agent}: missing proxy_behavior keys {missing}")

        env_vars = pb["env_vars"]
        if env_vars is not None:  # null means unknown
            self.assertIsInstance(env_vars, list, f"{agent}: env_vars")
            for var in env_vars:
                self.assertIsInstance(var, str, f"{agent}: env_vars item")
                self.assertTrue(var.isupper(), f"{agent}: env var {var!r} should be uppercase")

        socks5 = pb["socks5"]
        if socks5 is not None:  # null means unknown
            self.assertIsInstance(socks5, bool, f"{agent}: socks5 must be bool or null")

        config_file = pb["config_file"]
        if config_file is not None:
            self.assertIsInstance(config_file, str, f"{agent}: config_file")

        self.assertIn(
            pb["read_timing"],
            VALID_READ_TIMINGS,
            f"{agent}: read_timing must be one of {sorted(VALID_READ_TIMINGS)}",
        )

        notes = pb["notes"]
        self.assertIsInstance(notes, str, f"{agent}: notes")
        self.assertTrue(notes.strip(), f"{agent}: notes must not be empty")

    def test_repo_copy_proxy_behavior_schema(self) -> None:
        data = load_yaml(ROOT / "config" / "agents.yaml")
        for agent, raw in data["agents"].items():
            if "proxy_behavior" in raw:
                self.check_entry(agent, raw["proxy_behavior"])

    def test_bundled_copy_proxy_behavior_schema(self) -> None:
        data = load_yaml(ROOT / "ai_rulec" / "data" / "agents.yaml")
        for agent, raw in data["agents"].items():
            if "proxy_behavior" in raw:
                self.check_entry(agent, raw["proxy_behavior"])

    def test_catalogs_stay_in_sync(self) -> None:
        repo = (ROOT / "config" / "agents.yaml").read_text(encoding="utf-8")
        bundled = (ROOT / "ai_rulec" / "data" / "agents.yaml").read_text(encoding="utf-8")
        self.assertEqual(repo, bundled, "config/agents.yaml and bundled copy differ")

    def test_load_agents_tolerates_proxy_behavior(self) -> None:
        """health.load_agents must not choke on the extra field."""
        from ai_rulec.health import load_agents

        agents = load_agents(ROOT / "config" / "agents.yaml")
        for name, agent in agents.items():
            if "proxy_behavior" in agent:
                self.check_entry(name, agent["proxy_behavior"])

    def test_missing_proxy_behavior_is_fine(self) -> None:
        """Agents without the field must still load (field is optional)."""
        import tempfile

        from ai_rulec.health import load_agents

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agents.yaml"
            path.write_text(
                "agents:\n"
                "  demo:\n"
                "    checks:\n"
                "      - id: web\n"
                "        type: http\n"
                "        url: https://example.com/\n",
                encoding="utf-8",
            )
            agents = load_agents(path)
            self.assertIn("demo", agents)
            self.assertNotIn("proxy_behavior", agents["demo"])




class ProxyBehaviorSurfacingTests(unittest.TestCase):
    def test_check_agent_passes_proxy_behavior_through(self) -> None:
        import ai_rulec.health as health

        agent = {
            "name": "demo",
            "display_name": "Demo",
            "checks": [],
            "proxy_behavior": {"socks5": False, "notes": "no socks5"},
        }
        report = health.check_agent(agent)
        self.assertEqual(report["proxy_behavior"]["notes"], "no socks5")

    def test_check_agent_without_proxy_behavior_omits_the_key(self) -> None:
        import ai_rulec.health as health

        report = health.check_agent({"name": "demo", "checks": []})
        self.assertNotIn("proxy_behavior", report)

if __name__ == "__main__":
    unittest.main()
