from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import yaml

from ai_rulec import cli
from ai_rulec.agent_integration import (
    IntegrationError,
    default_filename,
    install_hint,
    render_instructions,
    resolve_output_path,
    write_instructions,
)


class AgentIntegrationRenderTests(unittest.TestCase):
    def test_claude_code_skill_has_frontmatter_and_control_plane_workflow(self) -> None:
        text = render_instructions("claude-code")
        self.assertTrue(text.startswith("---\nname: ai-rulec\n"))
        self.assertNotIn("allowed-tools", text)
        self.assertIn("ai-rulec agent-context --latest", text)
        self.assertIn("ai-rulec agent-plan validate plan.json --latest", text)
        self.assertIn("ai-rulec agent-plan execute plan.json --latest --dry-run", text)
        self.assertIn("ai-rulec agent-plan execute plan.json --latest --yes", text)
        self.assertIn("Never directly edit profile", text)
        self.assertIn("egress_policy", text)
        self.assertIn("adopt-learned", text)
        self.assertIn("Never invent a", text)

        frontmatter = text.split("---\n", 2)[1]
        parsed = yaml.safe_load(frontmatter)
        self.assertEqual(parsed["name"], "ai-rulec")
        self.assertIn("agent-context", parsed["description"])

    def test_codex_skill_has_same_conservative_tool_boundary(self) -> None:
        text = render_instructions("codex")
        self.assertTrue(text.startswith("---\nname: ai-rulec\n"))
        self.assertNotIn("allowed-tools", text)
        self.assertIn("schema-v1 plan JSON", text)

    def test_gemini_and_generic_are_plain_markdown(self) -> None:
        gemini = render_instructions("gemini-cli")
        generic = render_instructions("generic")
        self.assertIn("copy into GEMINI.md", gemini)
        self.assertFalse(gemini.startswith("---\n"))
        self.assertFalse(generic.startswith("---\n"))
        self.assertIn("# ai-rulec control plane", generic)
        self.assertIn("runtime.trends", generic)
        self.assertIn("ai-rulec runtime-trends", generic)

    def test_invalid_target_is_user_facing(self) -> None:
        with self.assertRaisesRegex(IntegrationError, "unknown agent target"):
            render_instructions("other")


class AgentIntegrationWriteTests(unittest.TestCase):
    def test_output_directory_uses_target_default_filename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(default_filename("claude-code"), "SKILL.md")
            self.assertEqual(resolve_output_path("claude-code", root), root / "SKILL.md")
            report = write_instructions("claude-code", root)
            self.assertTrue((root / "SKILL.md").is_file())
            self.assertEqual(report["filename"], "SKILL.md")
            self.assertFalse(report["overwritten"])

    def test_refuses_overwrite_unless_forced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "SKILL.md"
            report = write_instructions("codex", target)
            self.assertFalse(report["overwritten"])
            with self.assertRaisesRegex(IntegrationError, "already exists"):
                write_instructions("codex", target)
            report = write_instructions("codex", target, force=True)
            self.assertTrue(report["overwritten"])

    def test_gemini_directory_default_is_fragment_not_gemini_memory_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(resolve_output_path("gemini-cli", root), root / "AI-RULEC-GEMINI.md")
            report = write_instructions("gemini-cli", root)
            self.assertEqual(report["filename"], "AI-RULEC-GEMINI.md")
            self.assertIn("Merge it into GEMINI.md", install_hint("gemini-cli", report["path"]))


class AgentIntegrationCliTests(unittest.TestCase):
    def run_cli(self, argv: list[str]) -> tuple[int, str]:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = cli.main(argv)
        return rc, stdout.getvalue()

    def test_stdout_mode_prints_only_document(self) -> None:
        rc, output = self.run_cli(["agent-init", "--for", "generic"])
        self.assertEqual(rc, 0)
        self.assertTrue(output.startswith("# ai-rulec control plane"))
        self.assertNotIn("wrote:", output)

    def test_output_mode_writes_file_and_json_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "skill.md"
            rc, text = self.run_cli(
                ["agent-init", "--for", "claude-code", "--output", str(output), "--json"]
            )
            self.assertEqual(rc, 0)
            report = json.loads(text)
            self.assertEqual(report["target"], "claude-code")
            self.assertEqual(report["path"], str(output))
            self.assertIn("Claude Code skill written", report["hint"])
            self.assertTrue(output.read_text(encoding="utf-8").startswith("---\nname: ai-rulec\n"))


if __name__ == "__main__":
    unittest.main()
