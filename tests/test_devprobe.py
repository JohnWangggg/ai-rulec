"""devprobe tests: egress selection, status membership, and aggregation."""

from __future__ import annotations

import os
import subprocess
import unittest
import unittest.mock
import urllib.error
import urllib.request
from types import SimpleNamespace

from ai_rulec import devprobe


def _response(status: int) -> SimpleNamespace:
    return SimpleNamespace(status=status, close=lambda: None)


def _open_patch(response=None, side_effect=None):
    return unittest.mock.patch.object(
        urllib.request.OpenerDirector,
        "open",
        autospec=True,
        return_value=response,
        side_effect=side_effect,
    )


def _proxy_handler(opener: urllib.request.OpenerDirector):
    for handler in opener.handlers:
        if isinstance(handler, urllib.request.ProxyHandler):
            return handler
    return None


class HttpProbeTests(unittest.TestCase):
    def test_200_is_ok(self) -> None:
        with _open_patch(_response(200)) as open_mock:
            result = devprobe.probe_http("https://api.test/ping")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], 200)
        self.assertIsNone(result["error"])
        self.assertIsNone(result["error_type"])
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertEqual(open_mock.call_args.kwargs["timeout"], 6.0)

    def test_status_outside_expect_is_a_failure(self) -> None:
        # A 403 raised as HTTPError still carries the real status code.
        with _open_patch(side_effect=urllib.error.HTTPError(
            "https://api.test/ping", 403, "Forbidden", {}, None
        )):
            rejected = devprobe.probe_http("https://api.test/ping", expect=[401])
            accepted = devprobe.probe_http("https://api.test/ping", expect=[403])
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["status"], 403)
        self.assertEqual(rejected["error_type"], "http")
        self.assertTrue(accepted["ok"])
        self.assertEqual(accepted["status"], 403)
        self.assertIsNone(accepted["error"])

    def test_timeout_is_classified(self) -> None:
        with _open_patch(side_effect=TimeoutError("timed out")):
            result = devprobe.probe_http("https://api.test/ping", timeout=0.01)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["status"])
        self.assertEqual(result["error_type"], "timeout")
        self.assertIn("timed out", result["error"])

    def test_proxy_handler_follows_proxy_url_only(self) -> None:
        with _open_patch(_response(200)) as open_mock:
            devprobe.probe_http(
                "https://api.test/ping", proxy_url="http://127.0.0.1:6152"
            )
        handler = _proxy_handler(open_mock.call_args.args[0])
        self.assertIsNotNone(handler)
        self.assertEqual(handler.proxies.get("https"), "http://127.0.0.1:6152")
        self.assertEqual(handler.proxies.get("http"), "http://127.0.0.1:6152")

        with unittest.mock.patch.dict(
            os.environ, {"https_proxy": "http://env.test:9999"}
        ):
            with _open_patch(_response(200)) as open_mock:
                devprobe.probe_http("https://api.test/ping")
        # An empty ProxyHandler sets no http_open/https_open attribute, so
        # add_handler drops it: no proxy handler at all is the direct mode.
        self.assertIsNone(_proxy_handler(open_mock.call_args.args[0]))


class CommandProbeTests(unittest.TestCase):
    def test_zero_exit_is_ok_and_proxy_env_is_exported(self) -> None:
        completed = subprocess.CompletedProcess(
            ["git", "--version"], 0, "git version 2", ""
        )
        with unittest.mock.patch.object(
            subprocess, "run", return_value=completed
        ) as run_mock:
            result = devprobe.probe_command(
                ["git", "--version"],
                proxy_url="http://127.0.0.1:6152",
                timeout=3.0,
            )
        self.assertTrue(result["ok"])
        self.assertEqual(result["returncode"], 0)
        self.assertEqual(result["stdout"], "git version 2")
        self.assertIsNone(result["error"])
        kwargs = run_mock.call_args.kwargs
        self.assertEqual(run_mock.call_args.args[0], ["git", "--version"])
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])
        self.assertFalse(kwargs["check"])
        self.assertEqual(kwargs["timeout"], 3.0)
        self.assertNotIn("shell", kwargs)
        for key in devprobe.PROXY_ENV_KEYS:
            self.assertEqual(kwargs["env"][key], "http://127.0.0.1:6152")

    def test_nonzero_exit_and_timeout_are_failures(self) -> None:
        failed = subprocess.CompletedProcess(["git", "ls-remote"], 128, "", "fatal")
        with unittest.mock.patch.object(subprocess, "run", return_value=failed):
            result = devprobe.probe_command(["git", "ls-remote"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["returncode"], 128)
        self.assertEqual(result["stderr"], "fatal")
        self.assertEqual(result["error_type"], "command")

        with unittest.mock.patch.object(
            subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["git", "ls-remote"], 10),
        ) as run_mock:
            result = devprobe.probe_command(["git", "ls-remote"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "timeout")
        self.assertIsNone(run_mock.call_args.kwargs["env"])


class ServiceProbeTests(unittest.TestCase):
    OK_HTTP = {
        "ok": True,
        "status": 200,
        "latency_ms": 1,
        "error": None,
        "error_type": None,
    }
    BAD_HTTP = {
        "ok": False,
        "status": None,
        "latency_ms": 1,
        "error": "timed out",
        "error_type": "timeout",
    }
    BAD_COMMAND = {
        "ok": False,
        "returncode": 1,
        "stdout": "",
        "stderr": "boom",
        "latency_ms": 1,
        "error": "exit 1",
        "error_type": "command",
    }

    def _cfg(self) -> dict:
        return {
            "display_name": "Probe Demo",
            "probes": [
                {"type": "http", "url": "https://api.test/ping"},
                {"type": "command", "command": ["git", "--version"], "required": False},
            ],
        }

    def test_required_failure_is_down_and_optional_only_is_degraded(self) -> None:
        with unittest.mock.patch.object(
            devprobe, "probe_http", return_value=self.OK_HTTP
        ), unittest.mock.patch.object(
            devprobe, "probe_command", return_value=self.BAD_COMMAND
        ):
            degraded = devprobe.probe_service("demo", self._cfg())
        self.assertEqual(degraded["status"], "degraded")
        self.assertTrue(degraded["ok"])
        self.assertEqual(degraded["required_failed"], [])
        self.assertEqual(degraded["optional_failed"], ["git --version"])
        self.assertEqual([c["name"] for c in degraded["checks"]],
                         ["https://api.test/ping", "git --version"])
        self.assertEqual(degraded["display_name"], "Probe Demo")

        with unittest.mock.patch.object(
            devprobe, "probe_http", return_value=self.BAD_HTTP
        ), unittest.mock.patch.object(
            devprobe, "probe_command", return_value=self.BAD_COMMAND
        ):
            down = devprobe.probe_service("demo", self._cfg())
        self.assertEqual(down["status"], "down")
        self.assertFalse(down["ok"])
        self.assertEqual(down["required_failed"], ["https://api.test/ping"])

    def test_no_probes_is_skipped(self) -> None:
        result = devprobe.probe_service("quiet", {"display_name": "Quiet"})
        self.assertEqual(result["status"], "skipped")
        self.assertTrue(result["ok"])
        self.assertEqual(result["checks"], [])
        self.assertEqual(result["display_name"], "Quiet")


class ProbeAllTests(unittest.TestCase):
    def test_summary_is_sorted_and_reports_down(self) -> None:
        statuses = {"alpha": "ok", "beta": "down", "gamma": "degraded"}
        calls: list[str] = []

        def fake_service(name, cfg, **kwargs):
            calls.append(name)
            return {
                "name": name,
                "display_name": cfg.get("display_name", name),
                "status": statuses[name],
                "ok": statuses[name] != "down",
                "required_failed": [],
                "optional_failed": [],
                "checks": [],
            }

        services = {
            "gamma": {"display_name": "Gamma"},
            "alpha": {"display_name": "Alpha"},
            "beta": {"display_name": "Beta"},
            "unused": {"display_name": "Unused"},
        }
        with unittest.mock.patch.object(
            devprobe, "probe_service", side_effect=fake_service
        ) as service_mock:
            report = devprobe.probe_all(
                services,
                ["gamma", "alpha", "beta"],
                proxy_url="http://127.0.0.1:6152",
                timeout=4.0,
                workers=3,
            )
        self.assertEqual(calls, ["alpha", "beta", "gamma"])
        self.assertEqual(list(report["services"]), ["alpha", "beta", "gamma"])
        self.assertEqual(
            report["summary"],
            {"total": 3, "ok": 1, "degraded": 1, "down": 1, "skipped": 0},
        )
        self.assertFalse(report["ok"])
        self.assertEqual(report["proxy"], "http://127.0.0.1:6152")
        self.assertEqual(report["timeout"], 4.0)
        self.assertEqual(service_mock.call_args.kwargs["proxy_url"],
                         "http://127.0.0.1:6152")


if __name__ == "__main__":
    unittest.main()
