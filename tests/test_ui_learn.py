import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile

from ai_rulec import learn, ui
from unittest import mock

SAMPLE_REPORT = {
    "version": 1,
    "generated_at": "2026-02-01T10:00:00+0800",
    "configured": True,
    "available": True,
    "reason": None,
    "summary": {"candidates": 2, "samples": 3},
    "candidates": [
        {
            "domain": "cdn-claude-x.example.com",
            "apex": "example.com",
            "services": ["claude"],
            "matches": ["claude"],
            "count": 2,
            "first_seen": "2026-02-01T09:00:00+0800",
            "last_seen": "2026-02-01T09:30:00+0800",
            "sample_chains": [],
            "sample_rules": [],
        },
        {
            "domain": "api-gemini-x.example.net",
            "apex": "example.net",
            "services": ["gemini"],
            "matches": ["gemini"],
            "count": 7,
            "first_seen": "2026-02-01T08:00:00+0800",
            "last_seen": "2026-02-01T09:45:00+0800",
            "sample_chains": [],
            "sample_rules": [],
        },
    ],
}


class UiLearnApiTests(unittest.TestCase):
    """End-to-end through the real HTTP handler, token and all."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "out"
        self.out.mkdir()
        ui.Handler.token = "test-token"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        patcher = mock.patch.object(ui.paths, "resolve_out", return_value=self.out)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _get(self, path, token="test-token"):
        url = self.base + path + ("&" if "?" in path else "?") + "token=" + token
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, json.loads(response.read().decode())

    def _post(self, path, payload, token="test-token"):
        url = self.base + path + "?token=" + token
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode())

    def _write_report(self, report=SAMPLE_REPORT):
        (self.out / learn.LEARNED_FILE).write_text(
            json.dumps(report, ensure_ascii=False), encoding="utf-8"
        )

    def test_missing_token_is_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/api/learn", token="")
        self.assertEqual(ctx.exception.code, 403)

    def test_wrong_token_is_rejected_on_post(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/api/learn/dismiss", {"domain": "x.com"}, token="nope")
        self.assertEqual(ctx.exception.code, 403)

    def test_empty_state_without_suggestions_file(self):
        status, data = self._get("/api/learn")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["missing"])
        self.assertEqual(data["candidates"], [])

    def test_page_contains_process_evidence_column(self):
        self.assertIn("<th>证据</th>", ui.PAGE)
        self.assertIn("evidenceText", ui.PAGE)

    def test_candidates_sorted_by_count_descending(self):
        self._write_report()
        status, data = self._get("/api/learn")
        self.assertEqual(status, 200)
        self.assertFalse(data["missing"])
        self.assertTrue(data["available"])
        domains = [item["domain"] for item in data["candidates"]]
        self.assertEqual(domains, ["api-gemini-x.example.net", "cdn-claude-x.example.com"])

    def test_covered_candidates_leave_the_review_queue(self):
        # api.openai.com is covered by the real bundled catalog (openai.com is
        # curated): the review queue exists for uncovered hosts only.
        report = json.loads(json.dumps(SAMPLE_REPORT))
        report["candidates"].append(
            {
                "domain": "api.openai.com",
                "services": ["openai"],
                "evidence": ["brand"],
                "count": 99,
                "first_seen": "2026-02-01T09:00:00+0800",
                "last_seen": "2026-02-01T09:30:00+0800",
            }
        )
        self._write_report(report)
        status, data = self._get("/api/learn")
        self.assertEqual(status, 200)
        domains = [item["domain"] for item in data["candidates"]]
        self.assertNotIn("api.openai.com", domains)
        self.assertEqual(data["covered_count"], 1)

    def test_adopted_host_leaves_queue_via_overlay_not_yaml(self):
        # The adopt loop writes the overlay, never services.yaml: coverage
        # must follow the overlay or the closed loop visibly leaks.
        report = json.loads(json.dumps(SAMPLE_REPORT))
        # gemini is a real service in the bundled catalog; claude is not (the
        # real service is anthropic), and the overlay may never invent one.
        victim = report["candidates"][1]["domain"]
        assert victim == "api-gemini-x.example.net"
        (self.out / "adopted-domains.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "services": {
                        "gemini": {"domains": {victim: {"adopted_at": "2026-02-01T10:00:00+0000"}}}
                    },
                }
            ),
            encoding="utf-8",
        )
        self._write_report(report)
        status, data = self._get("/api/learn")
        self.assertEqual(status, 200)
        domains = [item["domain"] for item in data["candidates"]]
        self.assertNotIn(victim, domains)
        self.assertEqual(data["covered_count"], 1)
        # The other candidate is unaffected.
        self.assertEqual(domains, ["cdn-claude-x.example.com"])

    def test_uncovered_candidates_carry_recency_fact(self):
        self._write_report()
        status, data = self._get("/api/learn")
        self.assertEqual(status, 200)
        for item in data["candidates"]:
            self.assertIn("days_since_last_seen", item)
            self.assertFalse(item["covered"])

    def test_evidence_strength_orders_before_count(self):
        report = json.loads(json.dumps(SAMPLE_REPORT))
        # brand+process evidence outranks higher-count brand-only evidence.
        report["candidates"][0]["evidence"] = ["brand", "process"]
        report["candidates"][0]["count"] = 1
        report["candidates"][1]["evidence"] = ["brand"]
        report["candidates"][1]["count"] = 99
        self._write_report(report)
        status, data = self._get("/api/learn")
        self.assertEqual(status, 200)
        domains = [item["domain"] for item in data["candidates"]]
        self.assertEqual(domains[0], "cdn-claude-x.example.com")

    def test_brand_evidence_outranks_process_only(self):
        report = json.loads(json.dumps(SAMPLE_REPORT))
        report["candidates"][0]["evidence"] = ["process"]
        report["candidates"][0]["count"] = 99
        report["candidates"][1]["evidence"] = ["brand"]
        report["candidates"][1]["count"] = 1
        self._write_report(report)
        status, data = self._get("/api/learn")
        self.assertEqual(status, 200)
        domains = [item["domain"] for item in data["candidates"]]
        self.assertEqual(domains[0], "api-gemini-x.example.net")

    def _snippet_catalog(self):
        return {
            "claude": {"aliases": ["claude"], "known_domains": ["claude.ai"]},
            "gemini": {"aliases": ["gemini"], "known_domains": ["gemini.google.com"]},
        }

    def test_snippet_endpoint_empty_without_suggestions_file(self):
        status, data = self._get("/api/learn/snippet")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["missing"])
        self.assertEqual(data["snippet"], "")
        self.assertEqual(data["entries"], 0)

    def test_snippet_endpoint_renders_visible_candidates(self):
        self._write_report()
        with mock.patch.object(
            ui.learn, "load_service_catalog", return_value=self._snippet_catalog()
        ):
            status, data = self._get("/api/learn/snippet")
        self.assertEqual(status, 200)
        self.assertEqual(data["entries"], 2)
        self.assertIn("services:", data["snippet"])
        self.assertIn("  claude:", data["snippet"])
        self.assertIn("      - cdn-claude-x.example.com", data["snippet"])
        self.assertIn("  gemini:", data["snippet"])
        self.assertIn("      - api-gemini-x.example.net", data["snippet"])

    def test_snippet_endpoint_excludes_already_adopted_candidates(self):
        self._write_report()
        (self.out / "adopted-domains.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "services": {
                        "claude": {
                            "domains": {
                                "cdn-claude-x.example.com": {"adopted_at": "2026-02-01T10:00:00+0800"}
                            }
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.object(
            ui.learn, "load_service_catalog", return_value=self._snippet_catalog()
        ):
            _status, data = self._get("/api/learn/snippet")
        self.assertEqual(data["entries"], 1)
        self.assertNotIn("cdn-claude-x.example.com", data["snippet"])
        self.assertIn("api-gemini-x.example.net", data["snippet"])

    def test_snippet_endpoint_excludes_dismissed_candidates(self):
        self._write_report()
        self._post("/api/learn/dismiss", {"domain": "api-gemini-x.example.net"})
        with mock.patch.object(
            ui.learn, "load_service_catalog", return_value=self._snippet_catalog()
        ):
            _status, data = self._get("/api/learn/snippet")
        self.assertEqual(data["entries"], 1)
        self.assertIn("cdn-claude-x.example.com", data["snippet"])
        self.assertNotIn("api-gemini-x.example.net", data["snippet"])

    def test_dismiss_persists_and_hides_candidate(self):
        self._write_report()
        status, result = self._post("/api/learn/dismiss", {"domain": "api-gemini-x.example.net"})
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])

        dismissed_file = self.out / learn.DISMISSED_FILE
        self.assertTrue(dismissed_file.is_file())
        stored = learn.load_dismissed(dismissed_file)
        self.assertIn("api-gemini-x.example.net", stored)

        _status, data = self._get("/api/learn")
        domains = [item["domain"] for item in data["candidates"]]
        self.assertEqual(domains, ["cdn-claude-x.example.com"])
        self.assertEqual(data["dismissed"], 1)

    def test_dismiss_rejects_invalid_domain(self):
        _status, result = self._post("/api/learn/dismiss", {"domain": "not a domain!!"})
        self.assertFalse(result["ok"])
        self.assertIn("error", result)

    def test_dismiss_missing_domain_is_bad_request(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/api/learn/dismiss", {})
        self.assertEqual(ctx.exception.code, 400)

    def test_unavailable_learner_state_is_reported(self):
        report = dict(SAMPLE_REPORT, available=False, reason="external-controller unavailable")
        report["candidates"] = []
        self._write_report(report)
        _status, data = self._get("/api/learn")
        self.assertFalse(data["available"])
        self.assertIn("unavailable", data["reason"])
        self.assertEqual(data["candidates"], [])

    def test_runtime_endpoint_missing_history_is_empty_state(self):
        status, data = self._get("/api/runtime")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["missing"])
        self.assertEqual(data["events"], [])

    def test_runtime_endpoint_summarizes_newest_first_without_probe_urls(self):
        secretish_url = "https://nas.internal.example/health"
        events = [
            {
                "type": "verified-apply",
                "checked_at": "2026-02-01T09:00:00+08:00",
                "status": "ok",
                "regressions": [],
                "improvements": [],
                "before": {"checks": [{"url": secretish_url}]},
            },
            {
                "type": "verified-apply",
                "checked_at": "2026-02-01T10:00:00+08:00",
                "status": "fail",
                "regressions": [{"id": "intranet"}],
                "improvements": [{"id": "generate204"}],
                "auto_rollback": {"ok": True},
                "after": {"checks": [{"url": secretish_url}]},
            },
            {
                "type": "agent-plan",
                "checked_at": "2026-02-01T10:01:00+08:00",
                "mode": "dry-run",
                "ok": True,
            },
        ]
        (self.out / ui.HISTORY_FILE).write_text(
            "".join(json.dumps(event) + "\n" for event in events),
            encoding="utf-8",
        )
        status, data = self._get("/api/runtime")
        self.assertEqual(status, 200)
        self.assertFalse(data["missing"])
        self.assertEqual(data["events"][0]["status"], "fail")
        self.assertEqual(data["events"][0]["regressions"], 1)
        self.assertEqual(data["events"][0]["regression_ids"], ["intranet"])
        self.assertEqual(data["events"][0]["auto_rollback"], "restored")
        self.assertEqual(len(data["events"]), 2)
        self.assertEqual(data["trends"]["kind"], "ai-rulec-runtime-trends")
        self.assertEqual(data["trends"]["status_counts"], {"fail": 1, "ok": 1})
        self.assertEqual(data["trends"]["latest"]["status"], "fail")
        self.assertEqual(data["trends"]["regressions"]["total"], 1)
        self.assertNotIn(secretish_url, json.dumps(data))


class DismissHelperTests(unittest.TestCase):
    def test_roundtrip_and_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / learn.DISMISSED_FILE
            result = learn.dismiss_domain(path, "CDN-Claude-X.Example.COM.")
            self.assertIn("cdn-claude-x.example.com", result)
            self.assertEqual(learn.load_dismissed(path), result)

    def test_load_dismissed_tolerates_missing_and_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.json"
            self.assertEqual(learn.load_dismissed(missing), {})
            bad = Path(tmp) / "bad.json"
            bad.write_text("not json", encoding="utf-8")
            self.assertEqual(learn.load_dismissed(bad), {})

    def test_dismiss_rejects_invalid_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                learn.dismiss_domain(Path(tmp) / "d.json", "!!!")


if __name__ == "__main__":
    unittest.main()
