"""The pre-push scanner must not cry wolf on GitHub noreply identities."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "check_secrets", ROOT / "scripts" / "check_secrets.py"
)
scanner = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(scanner)


class ScanTextTests(unittest.TestCase):
    def test_a_real_address_is_flagged(self) -> None:
        # Split so this fixture is not itself a scan hit in the repo/history.
        address = "someone" + "@" + "mail-example.com"
        hits = scanner.scan_text(f"mail: {address}", "x")
        self.assertTrue(any("email:" in hit for hit in hits))

    def test_reserved_documentation_addresses_are_not_flagged(self) -> None:
        for host in ("example.com", "example.net", "example.org", "service.test", "host.example"):
            address = "someone" + "@" + host
            self.assertEqual(scanner.scan_text(f"mail: {address}", "x"), [])

    def test_linux_home_paths_are_flagged_even_for_common_usernames(self) -> None:
        for username in ("user", "user2", "johnwang"):
            home = "/home/" + username
            hits = scanner.scan_text(f"config: {home}/project/config.yaml", "x")
            self.assertTrue(any("absolute-home" in hit for hit in hits))
        self.assertEqual(scanner.scan_text("# /home/<user2> vs /home/<user>", "x"), [])

    def test_legacy_home_prefix_explanation_placeholder_is_narrowly_exempt(self) -> None:
        user = "/home/" + "user"
        user2 = "/home/" + "user2"
        self.assertEqual(scanner.scan_text(f"# ({user2} when home is {user})", "x"), [])

    def test_a_github_noreply_address_is_not_flagged(self) -> None:
        hits = scanner.scan_text(
            "51693560+JohnWangggg@users.noreply.github.com", "x"
        )
        self.assertEqual(hits, [])

    def test_tokens_are_still_flagged(self) -> None:
        hits = scanner.scan_text("sk-proj-" + "a" * 24, "x")
        self.assertTrue(any("openai-key" in hit for hit in hits))


class CredentialAssignmentTests(unittest.TestCase):
    """The scanner must fire on committed literals but not on code that
    merely handles credentials at runtime."""

    def test_quoted_literal_is_flagged(self) -> None:
        # Split both the keyword and the value so this fixture is not itself
        # a scan hit in the repo/history.
        word = "sec" + "ret"
        literal = "a1b2c3d4" + "e5f6a7b8"
        hits = scanner.scan_text(f'{word} = "{literal}"', "x")
        self.assertTrue(any("credential-assignment" in hit for hit in hits))

    def test_unquoted_yaml_literal_is_flagged(self) -> None:
        word = "sec" + "ret"
        literal = "abcdef12" + "34567890"
        hits = scanner.scan_text(f"{word}: {literal}", "x")
        self.assertTrue(any("credential-assignment" in hit for hit in hits))

    def test_assignment_of_a_call_is_not_a_leak(self) -> None:
        hits = scanner.scan_text('secret = data.get("secret")', "x")
        self.assertFalse(any("credential-assignment" in hit for hit in hits))

    def test_keyword_pass_through_is_not_a_leak(self) -> None:
        hits = scanner.scan_text('secret=controller.get("secret"),', "x")
        self.assertFalse(any("credential-assignment" in hit for hit in hits))

    def test_test_fixture_placeholder_is_not_flagged(self) -> None:
        # Split so this line itself stays scan-clean.
        dummy = "test-" + "secret"
        hits = scanner.scan_text(f'secret="{dummy}"', "x")
        self.assertFalse(any("credential-assignment" in hit for hit in hits))


if __name__ == "__main__":
    unittest.main()
