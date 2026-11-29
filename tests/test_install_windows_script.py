from __future__ import annotations

import os
import re
import shutil
import subprocess
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO_ROOT, "scripts", "install.ps1")
FETCH_SH = os.path.join(REPO_ROOT, "scripts", "fetch_sources.sh")


def read_script() -> str:
    with open(SCRIPT, encoding="utf-8") as handle:
        return handle.read()


class InstallWindowsScriptStaticTests(unittest.TestCase):
    """Static invariants for scripts/install.ps1.

    The installer targets Windows, so most CI hosts cannot execute it; these
    checks parse the source instead and catch drift between the PowerShell
    copy of the source list and scripts/fetch_sources.sh, broken step
    numbering, and accidental schtasks usage (the background watcher must go
    through `ai-rulec service install`).
    """

    def test_step_numbers_run_in_order(self) -> None:
        text = read_script()
        # Steps with a skip branch (7/8, 8/8) legitimately appear twice:
        # once for the skip path, once for the execute path.
        steps = re.findall(r"Write-Step '(\d/8)", text)
        numbers = [int(step.split("/")[0]) for step in steps]
        self.assertEqual(sorted(set(numbers)), list(range(1, 9)))
        self.assertEqual(numbers, sorted(numbers), "steps must appear in order")

    def test_param_block_declares_documented_switches(self) -> None:
        text = read_script()
        param_block = text.split("param(", 1)[1].split(")", 1)[0]
        for name in ("NoAgent", "NoUi", "SkipProbe", "NoMihomo", "DryRun", "Python", "Project"):
            self.assertIn(f"${name}", param_block)

    def test_never_invokes_schtasks_directly(self) -> None:
        text = read_script()
        # Mentioning schtasks in comments/docs is fine; invoking it is not.
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            self.assertNotRegex(stripped, r"(?i)\bschtasks\b(?!,\s)")

    def test_dry_run_exits_before_any_mutation(self) -> None:
        text = read_script()
        dry_run_end = text.index("Dry run complete")
        venv_step = text.index("2/8 Preparing the virtual environment")
        self.assertLess(dry_run_end, venv_step)

    def test_utf8_forced_for_python(self) -> None:
        text = read_script()
        self.assertIn("$env:PYTHONUTF8 = '1'", text)

    def test_pip_has_pypi_org_fallback(self) -> None:
        text = read_script()
        self.assertIn("https://pypi.org/simple", text)

    def test_source_repos_match_fetch_sources_sh(self) -> None:
        ps1 = read_script()
        with open(FETCH_SH, encoding="utf-8") as handle:
            sh = handle.read()
        sh_repos = set(re.findall(r"clone (https://github\.com/\S+\.git) (\S+)", sh))
        ps1_repos = set(
            re.findall(r"Url = '(https://github\.com/[^']+\.git)'; Dir = '([^']+)'", ps1)
        )
        self.assertEqual(ps1_repos, sh_repos, "Get-Sources drifted from fetch_sources.sh")

    def test_bm7_and_loyalsoldier_lists_match_fetch_sources_sh(self) -> None:
        ps1 = read_script()
        with open(FETCH_SH, encoding="utf-8") as handle:
            sh = handle.read()
        sh_bm7 = re.search(r"for name in ([A-Za-z ]+); do", sh).group(1).split()
        ps1_bm7 = re.search(r"\$bm7Names = @\(([^)]+)\)", ps1).group(1)
        for name in sh_bm7:
            self.assertIn(f"'{name}'", ps1_bm7)
        sh_lite = re.findall(r"for name in (direct proxy reject); do", sh)
        self.assertTrue(sh_lite)
        for name in ("direct", "proxy", "reject"):
            self.assertIn(f"'{name}'", re.search(r"\$liteNames = @\(([^)]+)\)", ps1).group(1))

    def test_service_install_uses_ai_rulec_cli(self) -> None:
        text = read_script()
        self.assertIn("service install --meta", text)
        self.assertIn("--agents-interval", text)


@unittest.skipUnless(
    shutil.which("pwsh"), "pwsh not installed; syntax check needs PowerShell"
)
class InstallWindowsScriptPwshTests(unittest.TestCase):
    def test_powershell_parser_accepts_the_script(self) -> None:
        snippet = (
            "$errors = $null; "
            "[System.Management.Automation.PSParser]::Tokenize("
            f"(Get-Content -Raw '{SCRIPT}'), [ref]$errors) | Out-Null; "
            "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Host $_.Message }; exit 1 }"
        )
        proc = subprocess.run(
            ["pwsh", "-NoProfile", "-Command", snippet],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
