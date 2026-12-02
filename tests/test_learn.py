from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import yaml

from ai_rulec import cli
from ai_rulec import watch as watch_module
from ai_rulec.learn import (
    LEARNED_FILE,
    analyze_connections,
    annotate_candidates,
    brand_matches,
    discover_controller,
    fetch_connections,
    process_matches,
    read_suggestions,
    render_snippet,
    sample_connections,
)
from ai_rulec.watch import reconcile_once


SERVICES = {
    "anthropic": {
        "aliases": ["anthropic", "claude"],
        "known_domains": ["claude.ai", "o1158394.ingest.us.sentry.io"],
    },
    "openai": {
        "aliases": ["openai", "chatgpt"],
        "known_domains": ["openai.com"],
    },
    "meta": {
        "aliases": ["meta", "mcp"],
        "known_domains": ["meta.ai"],
    },
}


def write_config(root: Path, extra: dict | None = None) -> Path:
    payload = {"mixed-port": 65001}
    payload.update(extra or {})
    config = root / "config.yaml"
    config.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return config


def payload_for(host: str, chains: list[str] | None = None, rule: str = "") -> dict:
    return {
        "connections": [
            {
                "id": "1",
                "metadata": {"host": host, "destinationIP": "203.0.113.10"},
                "chains": chains if chains is not None else ["DIRECT"],
                "rule": rule,
            }
        ]
    }


class ControllerDiscoveryTests(unittest.TestCase):
    def test_discovers_loopback_controller_and_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = write_config(
                Path(tmp),
                {"external-controller": ":9090", "secret": "test-secret"},
            )
            found = discover_controller(config)
        self.assertTrue(found["configured"])
        self.assertTrue(found["supported"])
        self.assertEqual(found["url"], "http://127.0.0.1:9090")
        self.assertEqual(found["secret"], "test-secret")

    def test_missing_controller_is_a_report_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = write_config(Path(tmp), {"external-controller": ""})
            found = discover_controller(config)
        self.assertFalse(found["configured"])
        self.assertIn("not configured", found["reason"])


class AnalyzeConnectionsTests(unittest.TestCase):
    def test_brand_hit_fallback_and_coverage_classification(self) -> None:
        payload = {
            "connections": [
                {
                    "metadata": {"host": "cdn-claude-edge.example.com"},
                    "chains": ["DIRECT"],
                    "rule": "",
                },
                {
                    "metadata": {"host": "assets.openai-dev.net"},
                    "chains": ["PROXY"],
                    "rule": "Match()",
                },
                {
                    "metadata": {"host": "websocket.claude.ai"},
                    "chains": ["DIRECT"],
                    "rule": "",
                },
                {
                    "metadata": {"host": "api-claude.example.com"},
                    "chains": ["proxy-node", "AI-anthropic"],
                    "rule": "DomainSuffix",
                },
                {
                    "metadata": {"host": "example.org"},
                    "chains": ["DIRECT"],
                    "rule": "",
                },
                {"metadata": {"destinationIP": "192.0.2.1"}, "chains": ["DIRECT"]},
            ]
        }
        observations, stats = analyze_connections(payload, SERVICES)
        self.assertEqual(sorted(observations), ["assets.openai-dev.net", "cdn-claude-edge.example.com"])
        self.assertEqual(observations["cdn-claude-edge.example.com"]["services"], {"anthropic"})
        self.assertEqual(observations["assets.openai-dev.net"]["services"], {"openai"})
        self.assertEqual(stats["covered_domain"], 1)
        self.assertEqual(stats["covered_chain"], 1)
        self.assertEqual(stats["fallback"], 4)
        self.assertEqual(stats["candidates"], 2)

    def test_short_aliases_require_a_token_boundary(self) -> None:
        noisy, _ = analyze_connections(payload_for("metadata.example.com"), SERVICES)
        exact, _ = analyze_connections(payload_for("meta.example.com"), SERVICES)
        self.assertEqual(noisy, {})
        self.assertEqual(list(exact), ["meta.example.com"])

    def test_known_curated_telemetry_host_is_not_a_false_positive(self) -> None:
        observations, stats = analyze_connections(
            payload_for("o1158394.ingest.us.sentry.io"), SERVICES
        )
        self.assertEqual(observations, {})
        self.assertEqual(stats["covered_domain"], 1)

    def _process_services(self) -> dict:
        return {
            "anthropic": {
                "aliases": ["anthropic", "claude"],
                "known_domains": ["claude.ai"],
                "known_processes": ["claude", "claude.exe"],
            },
            "openai": {
                "aliases": ["openai"],
                "known_domains": ["openai.com"],
                "known_processes": ["codex", "Codex.exe"],
            },
            "npm": {
                "aliases": ["npm"],
                "known_domains": ["registry.npmjs.org"],
                "known_processes": ["node", "npm"],
            },
        }

    def test_process_path_basename_attributes_unbranded_host(self) -> None:
        payload = {
            "connections": [
                {
                    "metadata": {
                        "host": "cdn-unbranded.example.com",
                        "process": "",
                        "processPath": "C:\\Users\\example\\Claude\\claude.exe",
                    },
                    "chains": ["DIRECT"],
                    "rule": "",
                }
            ]
        }
        observations, stats = analyze_connections(payload, self._process_services())
        entry = observations["cdn-unbranded.example.com"]
        self.assertEqual(entry["services"], {"anthropic"})
        self.assertEqual(entry["evidence"], {"process"})
        self.assertEqual(entry["processes"], {"claude.exe"})
        self.assertEqual(entry["process_matches"], {"claude.exe"})
        self.assertEqual(stats["process_present"], 1)
        self.assertEqual(stats["process_matched"], 1)
        self.assertEqual(stats["process_evidence"], 1)

    def test_process_exact_spelling_wins_over_case_variant(self) -> None:
        matches = process_matches(
            {"process": "codex.exe", "processPath": "C:\\Tools\\codex.exe"},
            self._process_services(),
        )
        self.assertEqual(matches["openai"], ["Codex.exe"])

    def test_brand_evidence_wins_over_unrelated_runtime_process(self) -> None:
        payload = {
            "connections": [
                {
                    "metadata": {
                        "host": "assets.openai-dev.net",
                        "process": "node",
                        "processPath": "/usr/local/bin/node",
                    },
                    "chains": ["DIRECT"],
                    "rule": "",
                }
            ]
        }
        observations, _stats = analyze_connections(payload, self._process_services())
        entry = observations["assets.openai-dev.net"]
        self.assertEqual(entry["services"], {"openai"})
        self.assertEqual(entry["evidence"], {"brand"})
        # The runtime is still useful context, but it must not add npm as a
        # candidate service merely because node is npm's curated process.
        self.assertEqual(entry["processes"], {"node"})
        self.assertEqual(entry["process_matches"], {"node"})

    def test_generic_runtime_is_not_process_only_attribution(self) -> None:
        payload = {
            "connections": [
                {
                    "metadata": {
                        "host": "unbranded-runtime.example.net",
                        "process": "node",
                        "processPath": "/usr/local/bin/node",
                    },
                    "chains": ["DIRECT"],
                    "rule": "",
                }
            ]
        }
        observations, stats = analyze_connections(payload, self._process_services())
        self.assertEqual(observations, {})
        self.assertEqual(stats["process_matched"], 1)
        self.assertEqual(stats["process_evidence"], 0)


class ConnectionsHandler(BaseHTTPRequestHandler):
    authorization: str | None = None

    def do_GET(self) -> None:  # noqa: N802 - stdlib hook
        type(self).authorization = self.headers.get("Authorization")
        body = json.dumps({"connections": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # silence test server
        return


class FetchConnectionsTests(unittest.TestCase):
    def test_fetch_connections_uses_bearer_secret(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), ConnectionsHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            payload = fetch_connections(base, secret="test-secret", timeout=2.0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(payload, {"connections": []})
        self.assertEqual(ConnectionsHandler.authorization, "Bearer test-secret")


class SampleAggregationTests(unittest.TestCase):
    def test_samples_aggregate_once_per_poll_and_write_stable_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = write_config(
                root, {"external-controller": "127.0.0.1:9090", "secret": "test-secret"}
            )
            state = root / "watch-state.json"
            output = root / LEARNED_FILE

            def fake_fetch(url: str, *, secret: str | None = None, timeout: float = 1.5) -> dict:
                self.assertEqual(url, "http://127.0.0.1:9090")
                self.assertEqual(secret, "test-secret")
                # Two simultaneous sockets for one host still count as one
                # sighting in this polling sample.
                return {"connections": payload_for("api-claude-cdn.example.com")["connections"] * 2}

            first = sample_connections(
                config,
                state_path=state,
                out_path=output,
                services=SERVICES,
                fetcher=fake_fetch,
            )
            second = sample_connections(
                config,
                state_path=state,
                out_path=output,
                services=SERVICES,
                fetcher=fake_fetch,
            )

            self.assertTrue(first["available"])
            self.assertTrue(second["available"])
            self.assertEqual(first["summary"]["new_candidates"], 1)
            self.assertEqual(second["summary"]["new_candidates"], 0)
            self.assertEqual(second["summary"]["samples"], 2)
            self.assertEqual(second["summary"]["candidates"], 1)
            candidate = second["candidates"][0]
            self.assertEqual(candidate["domain"], "api-claude-cdn.example.com")
            self.assertEqual(candidate["apex"], "example.com")
            self.assertEqual(candidate["services"], ["anthropic"])
            self.assertEqual(candidate["count"], 2)
            self.assertTrue(candidate["first_seen"])
            self.assertTrue(candidate["last_seen"])
            self.assertEqual(candidate["sample_chains"], [["DIRECT"]])

            on_disk = read_suggestions(output)
            self.assertIsNotNone(on_disk)
            assert on_disk is not None
            self.assertEqual(
                sorted(on_disk),
                [
                    "available",
                    "candidates",
                    "config",
                    "configured",
                    "controller",
                    "generated_at",
                    "reason",
                    "summary",
                    "version",
                ],
            )
            self.assertNotIn("test-secret", output.read_text(encoding="utf-8"))
            self.assertNotIn("test-secret", state.read_text(encoding="utf-8"))

    def test_process_evidence_is_persisted_without_full_process_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = write_config(root, {"external-controller": "127.0.0.1:9090"})
            state = root / "watch-state.json"
            output = root / LEARNED_FILE
            services = {
                "anthropic": {
                    "aliases": ["claude"],
                    "known_domains": ["claude.ai"],
                    "known_processes": ["claude"],
                }
            }

            home_path = "/Users" + "/local-home/Applications/Claude.app/Contents/MacOS/claude"

            def fake_fetch(url: str, *, secret: str | None = None, timeout: float = 1.5) -> dict:
                return {
                    "connections": [
                        {
                            "metadata": {
                                "host": "cdn-unbranded.example.com",
                                "process": "",
                                "processPath": home_path,
                            },
                            "chains": ["DIRECT"],
                            "rule": "",
                        }
                    ]
                }

            report = sample_connections(
                config,
                state_path=state,
                out_path=output,
                services=services,
                fetcher=fake_fetch,
            )
            candidate = report["candidates"][0]
            self.assertEqual(candidate["services"], ["anthropic"])
            self.assertEqual(candidate["evidence"], ["process"])
            self.assertEqual(candidate["processes"], ["claude"])
            self.assertEqual(candidate["process_matches"], ["claude"])
            self.assertEqual(report["summary"]["last_process_present"], 1)
            self.assertEqual(report["summary"]["last_process_matched"], 1)
            self.assertEqual(report["summary"]["last_process_evidence"], 1)
            for text in (output.read_text(encoding="utf-8"), state.read_text(encoding="utf-8")):
                self.assertNotIn(home_path, text)
                self.assertNotIn("Claude.app", text)

    def test_controller_failure_degrades_without_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = write_config(root, {"external-controller": "127.0.0.1:9090"})
            state = root / "watch-state.json"

            def broken(url: str, *, secret: str | None = None, timeout: float = 1.5) -> dict:
                raise urllib.error.URLError("connection refused")

            report = sample_connections(
                config,
                state_path=state,
                out_path=root / LEARNED_FILE,
                services=SERVICES,
                fetcher=broken,
            )
            self.assertFalse(report["available"])
            self.assertIn("unavailable", report["reason"])
            self.assertEqual(report["summary"]["candidates"], 0)
            stored = json.loads(state.read_text(encoding="utf-8"))
            self.assertIn("unavailable", stored["learn"]["last_error"])
            # The common never-configured/unavailable case must not create noise
            # in out/ before there is anything useful to review.
            self.assertFalse((root / LEARNED_FILE).exists())

    def test_no_controller_is_graceful(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = write_config(root, {"external-controller": ""})
            report = sample_connections(
                config,
                state_path=root / "state.json",
                out_path=root / LEARNED_FILE,
                services=SERVICES,
                fetcher=lambda *args, **kwargs: self.fail("fetch should not run"),
            )
            self.assertFalse(report["available"])
            self.assertFalse(report["configured"])
            self.assertIn("not configured", report["reason"])


class LearnCliTests(unittest.TestCase):
    def test_learn_json_output_is_the_stable_file_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = {
                "version": 1,
                "generated_at": "2026-01-01T00:00:00+0000",
                "config": None,
                "controller": "http://127.0.0.1:9090",
                "configured": True,
                "available": True,
                "reason": None,
                "summary": {"candidates": 1, "samples": 2},
                "candidates": [
                    {
                        "domain": "cdn-claude.example.com",
                        "apex": "cdn-claude.example.com",
                        "services": ["anthropic"],
                        "matches": ["claude"],
                        "count": 2,
                        "first_seen": "2026-01-01T00:00:00+0000",
                        "last_seen": "2026-01-01T00:01:00+0000",
                        "sample_chains": [["DIRECT"]],
                        "sample_rules": [],
                    }
                ],
            }
            (root / LEARNED_FILE).write_text(json.dumps(report), encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = cli.main(["learn", "--out", str(root), "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(stdout.getvalue()), report)

    def test_missing_suggestions_file_is_graceful(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = cli.main(["learn", "--out", tmp, "--json"])
            self.assertEqual(code, 1)
            report = json.loads(stdout.getvalue())
            self.assertFalse(report["available"])
            self.assertEqual(report["candidates"], [])

    def test_human_output_includes_process_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = {
                "version": 1,
                "generated_at": "2026-01-01T00:00:00+0000",
                "config": None,
                "controller": "http://127.0.0.1:9090",
                "configured": True,
                "available": True,
                "reason": None,
                "summary": {"candidates": 1, "samples": 1},
                "candidates": [
                    {
                        "domain": "cdn-unbranded.example.com",
                        "apex": "example.com",
                        "services": ["anthropic"],
                        "matches": [],
                        "processes": ["claude"],
                        "process_matches": ["claude"],
                        "evidence": ["process"],
                        "count": 1,
                        "first_seen": "2026-01-01T00:00:00+0000",
                        "last_seen": "2026-01-01T00:01:00+0000",
                        "sample_chains": [],
                        "sample_rules": [],
                    }
                ],
            }
            (root / LEARNED_FILE).write_text(json.dumps(report), encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = cli.main(["learn", "--out", str(root)])
            self.assertEqual(code, 0)
            self.assertIn("via=process", stdout.getvalue())
            self.assertIn("proc=claude", stdout.getvalue())


class WatchLearningIntegrationTests(unittest.TestCase):
    def test_reconcile_once_records_compact_learning_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "profiles" / "demo.yaml"
            profile.parent.mkdir()
            profile.write_text(
                yaml.safe_dump({"proxies": [], "proxy-groups": [], "rules": []}),
                encoding="utf-8",
            )
            write_config(root)
            learned_report = {
                "available": False,
                "configured": False,
                "controller": None,
                "reason": "external-controller is not configured",
                "summary": {"candidates": 0, "new_candidates": 0, "samples": 0},
                "path": str(root / LEARNED_FILE),
            }
            with mock.patch.object(
                watch_module, "_learn_sample", return_value=learned_report
            ) as sample:
                result = reconcile_once(
                    str(profile),
                    reapply=False,
                    settle=0,
                    state_path=str(root / "watch.json"),
                )
            self.assertTrue(sample.called)
            self.assertEqual(result["learn"]["candidates"], 0)
            self.assertFalse(result["learn"]["available"])

    def test_watch_once_human_output_includes_learned_count(self) -> None:
        canned = {
            "profile": "/tmp/p.yaml",
            "config": "/tmp/config.yaml",
            "action": "cache_ok",
            "ok": True,
            "cache": {"summary": {"ok": 1, "managed": 1}},
            "learn": {"candidates": 2, "available": True},
        }
        output = io.StringIO()
        with mock.patch.object(cli, "watch_config", return_value=canned):
            with contextlib.redirect_stdout(output):
                code = cli.main(["watch", "/tmp/p.yaml", "--once"])
        self.assertEqual(code, 0)
        self.assertIn("learned: 2 candidates", output.getvalue())


class BrandEvidenceNoiseTest(unittest.TestCase):
    """Noise patterns measured on real candidate queues (2026-12)."""

    def test_hyphenated_compound_brand_does_not_yield_short_alias(self) -> None:
        # cdn-go.cn is a CDN provider's compound brand; the hyphen is part of
        # the word, not a boundary containing the alias ``go``.
        services = {"goproxy": {"aliases": ["goproxy", "go"], "known_domains": []}}
        self.assertEqual(brand_matches("weblog.cdn-go.cn", services), {})
        self.assertEqual(brand_matches("tam.cdn-go.cn", services), {})

    def test_short_alias_still_matches_a_full_dot_label(self) -> None:
        services = {"goproxy": {"aliases": ["go"], "known_domains": []}}
        self.assertEqual(brand_matches("go.example.com", services), {"goproxy": ["go"]})

    def test_protocol_subdomain_convention_is_not_brand_evidence(self) -> None:
        # mcp.<vendor> is the ecosystem-wide MCP server convention; it carries
        # no signal about which service the host belongs to.
        services = {"anthropic": {"aliases": ["anthropic", "claude", "mcp"], "known_domains": []}}
        for host in ("mcp.exa.ai", "mcp.context7.com", "mcp.deepwiki.com"):
            self.assertEqual(brand_matches(host, services), {}, host)

    def test_long_alias_substring_matching_is_unaffected(self) -> None:
        services = {"homebrew": {"aliases": ["brew"], "known_domains": []}}
        self.assertEqual(
            brand_matches("analytics.brew.sh", services), {"homebrew": ["brew"]}
        )
        anthropic = {"anthropic": {"aliases": ["claude"], "known_domains": []}}
        self.assertEqual(
            brand_matches("cdn-claude-x.example.com", anthropic), {"anthropic": ["claude"]}
        )


if __name__ == "__main__":
    unittest.main()


class RenderSnippetTest(unittest.TestCase):
    def _services(self):
        return {
            "anthropic": {
                "aliases": ["anthropic", "claude"],
                "known_domains": ["claude.ai", "anthropic.com"],
            },
            "openai": {
                "aliases": ["openai", "chatgpt"],
                "known_domains": ["openai.com"],
            },
        }

    def _candidate(self, domain, services, count=3, apex=None):
        return {
            "domain": domain,
            "apex": apex or domain,
            "services": services,
            "matches": [],
            "count": count,
            "first_seen": "2026-01-01T00:00:00",
            "last_seen": "2026-01-02T00:00:00",
            "sample_chains": [],
            "sample_rules": [],
        }

    def test_groups_by_primary_service_with_evidence(self):
        report = {"candidates": [
            self._candidate("cdn-claude-x.example.com", ["anthropic"], count=7),
            self._candidate("oai-cdn.example.net", ["openai"]),
        ]}
        out = render_snippet(report, self._services())
        self.assertIn("services:", out)
        self.assertIn("  anthropic:", out)
        self.assertIn("      - cdn-claude-x.example.com  # learned: count=7", out)
        self.assertIn("apex=cdn-claude-x.example.com", out)
        self.assertIn("  openai:", out)
        self.assertLess(out.index("anthropic"), out.index("openai"))

    def test_skips_domains_already_covered_by_known(self):
        report = {"candidates": [
            self._candidate("api.anthropic.com", ["anthropic"]),  # subdomain of known
            self._candidate("claude.ai", ["anthropic"]),          # exact known
        ]}
        self.assertEqual(render_snippet(report, self._services()), "")

    def test_alternative_services_noted_in_comment(self):
        report = {"candidates": [
            self._candidate("shared.example.com", ["anthropic", "openai"]),
        ]}
        out = render_snippet(report, self._services())
        self.assertIn("also_matches=openai", out)
        # grouped under the alphabetically-first service only
        entries = [ln for ln in out.splitlines() if ln.strip().startswith("- ")]
        self.assertEqual(len(entries), 1)
        self.assertIn("  anthropic:", out)
        self.assertNotIn("  openai:", out)

    def test_process_evidence_is_noted_in_comment(self):
        candidate = self._candidate("cdn-unbranded.example.com", ["anthropic"])
        candidate["evidence"] = ["process"]
        candidate["process_matches"] = ["claude"]
        out = render_snippet({"candidates": [candidate]}, self._services())
        self.assertIn("via=process", out)
        self.assertIn("proc=claude", out)

    def test_empty_or_malformed_candidates(self):
        self.assertEqual(render_snippet({"candidates": []}, self._services()), "")
        self.assertEqual(render_snippet({}, self._services()), "")
        report = {"candidates": [self._candidate("x.example.com", [])]}
        self.assertEqual(render_snippet(report, self._services()), "")


class AnnotateCandidatesTests(unittest.TestCase):
    """Read-time coverage annotation: covered hosts leave the review queue."""

    SERVICES = {
        "openai": {"aliases": ["openai"], "known_domains": ["openai.com", "chatgpt.com"]},
    }

    def _annotate(self, candidates, now=None):
        from datetime import datetime, timezone

        reference = now or datetime(2026, 12, 1, tzinfo=timezone.utc)
        return annotate_candidates(candidates, self.SERVICES, now=reference)

    def test_covered_host_is_flagged(self):
        candidates = [{"domain": "api.openai.com", "last_seen": "2026-12-01T00:00:00+0000"}]
        counts = self._annotate(candidates)
        self.assertTrue(candidates[0]["covered"])
        self.assertEqual(counts, {"active": 0, "covered": 1, "stale": 0})

    def test_suffix_coverage_counts(self):
        # chatgpt.com curated: any subdomain is covered even if the exact
        # host was never curated itself.
        candidates = [{"domain": "deep.sub.chatgpt.com", "last_seen": "2026-12-01T00:00:00+0000"}]
        self._annotate(candidates)
        self.assertTrue(candidates[0]["covered"])

    def test_uncovered_host_stays_active(self):
        candidates = [{"domain": "uncovered.example", "last_seen": "2026-12-01T00:00:00+0000"}]
        counts = self._annotate(candidates)
        self.assertFalse(candidates[0]["covered"])
        self.assertEqual(counts, {"active": 1, "covered": 0, "stale": 0})

    def test_coverage_is_any_service_not_just_attributed(self):
        # Fallback routing disappears no matter which service covers the host;
        # attribution mismatches are a catalog question, not a review-queue one.
        candidates = [{"domain": "api.openai.com", "services": ["copilot"], "last_seen": "2026-12-01T00:00:00+0000"}]
        self._annotate(candidates)
        self.assertTrue(candidates[0]["covered"])

    def test_brand_only_candidate_with_unreproducible_evidence_is_stale(self):
        # Recorded under older rules: cdn-go.cn matched ``go`` when hyphens
        # counted as token boundaries.  Under current rules it does not, so
        # the candidate is a stale artifact and leaves the active queue.
        candidates = [
            {
                "domain": "weblog.cdn-go.cn",
                "evidence": ["brand"],
                "services": ["goproxy"],
                "last_seen": "2026-12-01T00:00:00+0000",
            }
        ]
        services = {"goproxy": {"aliases": ["goproxy", "go"], "known_domains": []}}
        counts = annotate_candidates(candidates, services)
        self.assertTrue(candidates[0]["stale_evidence"])
        self.assertEqual(counts["stale"], 1)
        self.assertEqual(counts["active"], 0)

    def test_process_evidence_is_never_stale_classified(self):
        # Process evidence is bound to what was observed at sample time; it
        # cannot be honestly re-derived, so such candidates stay active.
        candidates = [
            {
                "domain": "anything.example",
                "evidence": ["brand", "process"],
                "last_seen": "2026-12-01T00:00:00+0000",
            }
        ]
        counts = annotate_candidates(candidates, {"svc": {"aliases": ["nomatch"], "known_domains": []}})
        self.assertFalse(candidates[0]["stale_evidence"])
        self.assertEqual(counts["active"], 1)

    def test_reproducible_brand_evidence_stays_active(self):
        candidates = [
            {
                "domain": "cdn-openai-x.example.net",
                "evidence": ["brand"],
                "last_seen": "2026-12-01T00:00:00+0000",
            }
        ]
        counts = annotate_candidates(candidates, {"openai": {"aliases": ["openai"], "known_domains": []}})
        self.assertFalse(candidates[0]["stale_evidence"])
        self.assertEqual(counts["active"], 1)

    def test_days_since_last_seen_is_plain_arithmetic(self):
        candidates = [{"domain": "x.example", "last_seen": "2026-11-20T10:00:00+0800"}]
        self._annotate(candidates)
        # 2026-11-20T10:00+0800 = 2026-11-20T02:00Z; reference 2026-12-01T00:00Z
        self.assertEqual(candidates[0]["days_since_last_seen"], 10)

    def test_unparseable_timestamp_yields_none_not_error(self):
        candidates = [{"domain": "x.example", "last_seen": "garbage"}]
        self._annotate(candidates)
        self.assertIsNone(candidates[0]["days_since_last_seen"])

    def test_missing_fields_are_tolerated(self):
        candidates = [{"domain": "x.example"}, {}]
        counts = self._annotate(candidates)
        self.assertEqual(counts["active"], 2)
        self.assertIsNone(candidates[0]["days_since_last_seen"])
