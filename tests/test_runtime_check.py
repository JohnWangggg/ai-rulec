from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml

from ai_rulec import cli
from ai_rulec import profile as profile_module
from ai_rulec.runtime_check import (
    append_history,
    capture_sample,
    compare_samples,
    parse_check_specs,
    redact_url,
    rollback_command,
)


def sample(check_id: str, ok: bool, status: int | None = 200) -> dict:
    return {
        "proxy": "http://127.0.0.1:7890",
        "proxy_listening": True,
        "proxy_unavailable": False,
        "checks": [
            {
                "id": check_id,
                "url": "https://example.test/",
                "ok": ok,
                "skipped": False,
                "status": status if ok else None,
                "error": None if ok else "timeout",
                "error_type": None if ok else "timeout",
                "latency_ms": 10,
            }
        ],
        "summary": {"total": 1, "ok": 1 if ok else 0, "failed": 0 if ok else 1, "skipped": 0},
        "latency_ms": 10,
    }


class RuntimeCheckTests(unittest.TestCase):
    def test_parse_custom_checks(self) -> None:
        checks = parse_check_specs(
            [
                "intranet=https://nas.local/status",
                "https://example.com/health",
                "https://user:" + "pass" + "@example.net:8443/health?token=1",
            ]
        )
        self.assertEqual(checks[0]["id"], "intranet")
        self.assertEqual(checks[0]["url"], "https://nas.local/status")
        self.assertEqual(checks[1]["id"], "example.com")
        self.assertEqual(checks[2]["id"], "example.net:8443")
        self.assertNotIn("user:pass", checks[2]["id"])
        self.assertIn(404, checks[0]["expect"])
        with self.assertRaises(ValueError):
            parse_check_specs(["not-a-url"])
        with self.assertRaises(ValueError):
            parse_check_specs(["bad=http://example.test:bad/"])
        with self.assertRaises(ValueError):
            parse_check_specs(["bad=https://"])
        with self.assertRaises(ValueError):
            parse_check_specs(["a=https://a.example", "a=https://b.example"])

    def test_probe_urls_are_redacted_before_storage(self) -> None:
        secret_url = "https://user:" + "pass" + "@example.test:8443/private?token=abc#frag"
        self.assertEqual(
            redact_url(secret_url), "https://example.test:8443/private?redacted=1"
        )
        self.assertEqual(redact_url("http://example.test:bad/"), "<invalid-url>")

        def fake_fetch(check, **kwargs):
            return {
                "id": check["id"],
                "url": check["url"],
                "ok": True,
                "status": 200,
                "latency_ms": 1,
            }

        result = capture_sample(
            proxy_url="http://proxy-user:proxy-pass@127.0.0.1:7890",
            checks=[{"id": "x", "url": secret_url, "expect": [200]}],
            fetcher=fake_fetch,
            port_checker=lambda proxy: True,
        )
        stored = json.dumps(result)
        self.assertNotIn("user:pass", stored)
        self.assertNotIn("proxy-user:proxy-pass", stored)
        self.assertNotIn("token=abc", stored)
        self.assertNotIn("#frag", stored)

    def test_capture_skips_fast_when_proxy_is_down(self) -> None:
        def fail_fetch(*args, **kwargs):  # pragma: no cover - must not be called
            raise AssertionError("fetch should not run when proxy is down")

        result = capture_sample(
            proxy_url="http://127.0.0.1:9",
            checks=[{"id": "x", "url": "https://x.example", "expect": [200]}],
            fetcher=fail_fetch,
            port_checker=lambda proxy: False,
        )
        self.assertTrue(result["proxy_unavailable"])
        self.assertEqual(result["summary"]["skipped"], 1)
        self.assertEqual(result["checks"][0]["error_type"], "proxy_down")

    def test_compare_detects_regression_improvement_and_status_change(self) -> None:
        before = {
            "proxy_listening": True,
            "checks": [
                {"id": "ai", "ok": True, "status": 200},
                {"id": "web", "ok": False, "status": None},
                {"id": "direct", "ok": True, "status": 302},
            ],
        }
        after = {
            "proxy_listening": True,
            "checks": [
                {"id": "ai", "ok": False, "status": None, "error_type": "timeout"},
                {"id": "web", "ok": True, "status": 200},
                {"id": "direct", "ok": True, "status": 200},
            ],
        }
        result = compare_samples(before, after)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["regressions"][0]["id"], "ai")
        self.assertEqual(result["improvements"][0]["id"], "web")
        self.assertEqual(result["changed"][0]["id"], "direct")

    def test_history_is_jsonl_and_user_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runtime-history.jsonl"
            append_history(path, {"type": "verified-apply", "status": "ok"})
            append_history(path, {"type": "verified-apply", "status": "fail"})
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[0])["status"], "ok")
            if os.name == "posix":
                mode = stat.S_IMODE(path.stat().st_mode)
                self.assertEqual(mode, 0o600)

    def test_rollback_command_uses_fresh_backup_paths(self) -> None:
        command = rollback_command(
            {
                "profile": "/tmp/a profile.yaml",
                "backup": {
                    "profile": "/tmp/a profile.yaml.bak.1",
                    "rules": "/tmp/AI-Rules.bak.1",
                },
            }
        )
        self.assertIn("rollback", command)
        self.assertIn("'/tmp/a profile.yaml'", command)
        self.assertIn("--rules-backup", command)


class VerifiedApplyCliTests(unittest.TestCase):
    def make_layout(self, root: Path) -> tuple[Path, Path, Path]:
        meta_dir = root / "meta"
        rules_src = meta_dir / "AI-Rules"
        rules_src.mkdir(parents=True)
        (rules_src / "openai.yaml").write_text(
            "payload:\n  - DOMAIN-SUFFIX,openai.example\n",
            encoding="utf-8",
        )
        (meta_dir / "meta.yaml").write_text(
            yaml.safe_dump(
                {
                    "rule-providers": {
                        "openai": {
                            "type": "file",
                            "behavior": "classical",
                            "path": "./AI-Rules/openai.yaml",
                        }
                    },
                    "proxy-groups": [
                        {"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]}
                    ],
                    "rules": ["RULE-SET,openai,AI-openai"],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        home = root / "home"
        profile = home / "profiles" / "382.yaml"
        profile.parent.mkdir(parents=True)
        profile.write_text(
            yaml.safe_dump(
                {
                    "mixed-port": 7890,
                    "proxies": [],
                    "proxy-groups": [
                        {"name": "PROXY", "type": "select", "proxies": ["DIRECT"]}
                    ],
                    "rules": ["MATCH,DIRECT"],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        (home / "AI-Rules").mkdir()
        (home / "AI-Rules" / "openai.yaml").write_text(
            "payload:\n  - DOMAIN-SUFFIX,openai.example\n",
            encoding="utf-8",
        )
        (home / "config.yaml").write_text(
            yaml.safe_dump(
                {
                    "mixed-port": 7890,
                    "rule-providers": {
                        "openai": {
                            "type": "file",
                            "behavior": "classical",
                            "path": "./AI-Rules/openai.yaml",
                        }
                    },
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        return meta_dir, home, profile

    def args(self, profile: Path, meta_dir: Path, **overrides) -> SimpleNamespace:
        values = {
            "profile": str(profile),
            "latest": False,
            "profile_root": [],
            "meta": str(meta_dir / "meta.yaml"),
            "out": None,
            "target": "PROXY",
            "map": [],
            "rules_dir": None,
            "mihomo": None,
            "no_backup": False,
            "no_copy_rules": False,
            "no_repair_cache": False,
            "no_reload": True,
            "reset_proxies": False,
            "rules_last": False,
            "verify_runtime": True,
            "auto_rollback": False,
            "runtime_check": [],
            "runtime_proxy": "direct",
            "runtime_timeout": 0.1,
            "runtime_wait": 0,
            "dry_run": False,
            "json": False,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_runtime_argument_validation_fails_before_sampling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta_dir, _home, profile = self.make_layout(root)
            cases = [
                self.args(profile, meta_dir, auto_rollback=True, no_backup=True),
                self.args(profile, meta_dir, runtime_timeout=0),
                self.args(profile, meta_dir, runtime_wait=-1),
            ]
            for case in cases:
                with mock.patch.object(cli, "capture_sample") as capture:
                    with self.assertRaises(SystemExit):
                        cli._apply(case)
                capture.assert_not_called()

    def test_verified_apply_reports_regression_and_writes_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta_dir, _home, profile = self.make_layout(root)
            before = sample("generate204", True)
            after = sample("generate204", False)
            args = self.args(profile, meta_dir)
            stdout = io.StringIO()
            with mock.patch.object(
                profile_module, "_validate_merged", return_value={"ok": True}
            ), mock.patch.object(cli, "capture_sample", side_effect=[before, after]):
                with redirect_stdout(stdout):
                    code = cli._apply(args)
            self.assertEqual(code, 1)
            self.assertIn("runtime: fail", stdout.getvalue())
            self.assertIn("rollback:", stdout.getvalue())
            history = meta_dir / "runtime-history.jsonl"
            self.assertTrue(history.is_file())
            event = json.loads(history.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(event["status"], "fail")
            self.assertEqual(event["regressions"][0]["id"], "generate204")

    def test_success_is_warning_when_core_reload_is_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta_dir, _home, profile = self.make_layout(root)
            before = sample("generate204", True)
            after = sample("generate204", True)
            args = self.args(profile, meta_dir, no_reload=True)
            with mock.patch.object(
                profile_module, "_validate_merged", return_value={"ok": True}
            ), mock.patch.object(cli, "capture_sample", side_effect=[before, after]):
                with redirect_stdout(io.StringIO()):
                    code = cli._apply(args)
            self.assertEqual(code, 0)
            event = json.loads(
                (meta_dir / "runtime-history.jsonl").read_text(encoding="utf-8").splitlines()[0]
            )
            self.assertEqual(event["status"], "warning")
            self.assertIn("core reload disabled", event["limitations"][0])

    def test_auto_rollback_restores_the_pre_apply_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta_dir, _home, profile = self.make_layout(root)
            original = profile.read_bytes()
            before = sample("generate204", True)
            after = sample("generate204", False)
            after_rollback = sample("generate204", True)
            args = self.args(profile, meta_dir, auto_rollback=True)
            stdout = io.StringIO()
            with mock.patch.object(
                profile_module, "_validate_merged", return_value={"ok": True}
            ), mock.patch.object(
                profile_module, "_validate_config_file", return_value={"ok": True}
            ), mock.patch.object(
                cli, "capture_sample", side_effect=[before, after, after_rollback]
            ):
                with redirect_stdout(stdout):
                    code = cli._apply(args)
            self.assertEqual(code, 1)
            self.assertIn("auto-rollback: restored", stdout.getvalue())
            self.assertEqual(profile.read_bytes(), original)
            history = meta_dir / "runtime-history.jsonl"
            event = json.loads(history.read_text(encoding="utf-8").splitlines()[0])
            self.assertTrue(event["auto_rollback"]["ok"])
            self.assertIn("after_rollback", event)
            self.assertEqual(event["auto_rollback"]["after_rollback_summary"]["ok"], 1)


if __name__ == "__main__":
    unittest.main()
