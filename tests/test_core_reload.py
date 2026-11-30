"""Tests for reload_core_for_profile: best-effort mihomo core reload."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ai_rulec.profile import reload_core_for_profile


class ReloadCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.profile = root / "profiles" / "abc.yaml"
        self.profile.parent.mkdir(parents=True)
        self.profile.write_text("proxies: []\n", encoding="utf-8")
        self.config = root / "config.yaml"

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_runtime_config_degrades_gracefully(self):
        result = reload_core_for_profile(self.profile)
        self.assertFalse(result["reloaded"])
        self.assertIn("not found", result["reason"])

    def test_no_external_controller_degrades_gracefully(self):
        self.config.write_text("mixed-port: 6152\nexternal-controller: ''\n", encoding="utf-8")
        result = reload_core_for_profile(self.profile)
        self.assertFalse(result["reloaded"])
        self.assertIn("external-controller", result["reason"])

    def test_successful_reload_puts_config_path(self):
        self.config.write_text(
            'external-controller: 127.0.0.1:9090\nsecret: "abc"\n', encoding="utf-8"
        )
        calls = []

        def fake_put(base_url, *, path, secret=None, timeout=5.0):
            calls.append({"url": base_url, "path": path, "secret": secret})

        with mock.patch("ai_rulec.learn.put_config_reload", side_effect=fake_put):
            result = reload_core_for_profile(self.profile)
        self.assertTrue(result["reloaded"])
        self.assertEqual(result["controller"], "http://127.0.0.1:9090")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["path"], str(self.config.resolve()))
        self.assertEqual(calls[0]["secret"], "abc")

    def test_transport_error_never_raises(self):
        self.config.write_text("external-controller: 127.0.0.1:9090\n", encoding="utf-8")
        with mock.patch(
            "ai_rulec.learn.put_config_reload", side_effect=ConnectionRefusedError("nope")
        ):
            result = reload_core_for_profile(self.profile)
        self.assertFalse(result["reloaded"])
        self.assertIn("ConnectionRefusedError", result["reason"])


if __name__ == "__main__":
    unittest.main()
