from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

from ai_rulec import cli
from ai_rulec.coverage_diff import (
    compare_coverage,
    compact_summary,
    diff_path_for_out,
    load_baseline,
)
from ai_rulec.verify import verify_outputs


def coverage(services: dict[str, dict]) -> dict:
    return {
        "schema_version": 1,
        "generated_at": "2026-01-01T00:00:00Z",
        "services": services,
    }


def service(
    domains: list[str] | None = None,
    processes: list[str] | None = None,
    sources: list[str] | None = None,
) -> dict:
    return {
        "domains": domains or [],
        "processes": processes or [],
        "ip_asns": [],
        "ip_cidrs": [],
        "sources": sources or [],
    }


class CoverageDiffTests(unittest.TestCase):
    def test_compare_coverage_reports_stable_set_changes(self) -> None:
        before = coverage(
            {
                "openai": service(
                    domains=["openai.com", "cdn.openai.com"],
                    processes=["Codex"],
                    sources=["fixture", "curated"],
                ),
                "removed": service(domains=["removed.example"]),
            }
        )
        after = coverage(
            {
                "openai": service(
                    domains=["openai.com", "api.openai.com"],
                    processes=["Codex", "ChatGPT"],
                    sources=["fixture", "curated"],
                ),
                "added": service(domains=["added.example"]),
            }
        )

        diff = compare_coverage(before, after)

        self.assertEqual(diff["baseline"]["status"], "compared")
        self.assertEqual(diff["services_added"], ["added"])
        self.assertEqual(diff["services_removed"], ["removed"])
        entry = diff["services"]["openai"]
        self.assertEqual(entry["domains_added"], ["api.openai.com"])
        self.assertEqual(entry["domains_removed"], ["cdn.openai.com"])
        self.assertEqual(entry["processes_added"], ["ChatGPT"])
        self.assertEqual(entry["domain_count"], {"before": 2, "after": 2})
        self.assertEqual(diff["totals"]["domains"], {"added": 2, "removed": 2})
        self.assertEqual(diff["totals"]["processes"], {"added": 1, "removed": 0})
        self.assertEqual(diff["totals"]["services"]["changed"], 1)
        self.assertEqual(
            diff["services"]["added"]["domains_added"], ["added.example"]
        )
        self.assertEqual(
            diff["services"]["removed"]["domains_removed"], ["removed.example"]
        )
        self.assertEqual(
            diff["alerts"], [{"type": "service_removed", "service": "removed"}]
        )

    def test_compare_coverage_alerts_when_service_loses_all_domains(self) -> None:
        before = coverage({"svc": service(domains=["a.example", "b.example"])})
        after = coverage({"svc": service()})

        diff = compare_coverage(before, after, baseline_status="compared")

        self.assertEqual(
            diff["alerts"],
            [{"type": "service_lost_all_domains", "service": "svc", "before": 2}],
        )
        self.assertEqual(diff["services"]["svc"]["domains_removed"], ["a.example", "b.example"])

    def test_missing_and_invalid_baseline_are_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "coverage.json")
            baseline, status, error = load_baseline(path)
            self.assertIsNone(baseline)
            self.assertEqual(status, "missing")
            self.assertIsNone(error)

            Path(path).write_text("not json", encoding="utf-8")
            baseline, status, error = load_baseline(path)
            self.assertIsNone(baseline)
            self.assertEqual(status, "invalid")
            self.assertIsNotNone(error)

            diff = compare_coverage(
                None,
                coverage({"svc": service(domains=["present.example"])}),
                baseline_status=status,
                baseline_error=error,
            )
            self.assertEqual(diff["baseline"]["status"], "invalid")
            self.assertEqual(diff["totals"]["services"], {"added": 0, "removed": 0, "changed": 0})
            self.assertEqual(diff["totals"]["domains"], {"added": 0, "removed": 0})
            self.assertEqual(diff["services_added"], [])
            self.assertEqual(diff["services"], {})

    def test_compact_summary_omits_domain_and_process_values(self) -> None:
        before = coverage({"svc": service(domains=["secretish-host.example"])})
        after = coverage({"svc": service()})
        diff = compare_coverage(before, after, baseline_status="compared")

        compact = compact_summary(diff)
        rendered = json.dumps(compact)

        self.assertEqual(compact["baseline"], "compared")
        self.assertEqual(compact["domains_removed"], 1)
        self.assertEqual(compact["alert_count"], 1)
        self.assertEqual(compact["alerts"][0]["service"], "svc")
        self.assertEqual(compact["services"]["svc"]["domains_removed"], 1)
        self.assertEqual(compact["services"]["svc"]["domain_count"], {"before": 1, "after": 0})
        self.assertNotIn("secretish-host.example", rendered)


class VerifyCoverageDiffTests(unittest.TestCase):
    def test_verify_surfaces_coverage_alerts_without_domain_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rules_dir = root / "AI-Rules"
            rules_dir.mkdir()
            (rules_dir / "openai.yaml").write_text(
                "payload:\n  - DOMAIN,openai.com\n", encoding="utf-8"
            )
            provider = {
                "type": "file",
                "behavior": "classical",
                "path": "./AI-Rules/openai.yaml",
            }
            groups = [
                {"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]},
                {"name": "AI", "type": "select", "proxies": ["AI-openai", "DIRECT"]},
            ]
            doc = {
                "rule-providers": {"openai": provider},
                "proxy-groups": groups,
                "rules": ["RULE-SET,openai,AI-openai", "MATCH,DIRECT"],
            }
            for name in ("mihomo-meta.yaml", "mihomo-config.yaml"):
                (root / name).write_text(yaml.safe_dump(doc), encoding="utf-8")
            before = coverage({"svc": service(domains=["removed.example"])})
            after = coverage({"svc": service()})
            diff = compare_coverage(before, after, baseline_status="compared")
            (root / "coverage-diff.json").write_text(
                json.dumps(diff), encoding="utf-8"
            )

            report = verify_outputs(str(root), {"services": {}, "summary": {}})

            self.assertTrue(
                any("service lost all domains: svc" in warning for warning in report["warnings"]),
                report["warnings"],
            )
            self.assertEqual(report["checks"]["coverage_diff"]["alerts"][0]["service"], "svc")
            self.assertNotIn(
                "removed.example",
                json.dumps(report["checks"]["coverage_diff"]),
            )

    def test_verify_warns_when_baseline_could_not_be_compared(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            diff = compare_coverage(
                None,
                coverage({}),
                baseline_status="invalid",
                baseline_error="fixture",
            )
            (root / "coverage-diff.json").write_text(
                json.dumps(diff), encoding="utf-8"
            )

            report = verify_outputs(str(root), {"services": {}, "summary": {}})

            self.assertTrue(
                any("previous coverage.json was invalid" in warning for warning in report["warnings"]),
                report["warnings"],
            )

    def test_verify_warns_for_invalid_coverage_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "coverage-diff.json").write_text("not json", encoding="utf-8")

            report = verify_outputs(str(root), {"services": {}, "summary": {}})

            self.assertTrue(
                any("coverage-diff.json unreadable" in warning for warning in report["warnings"]),
                report["warnings"],
            )
            self.assertEqual(report["checks"]["coverage_diff"], {"status": "invalid"})


class BuildCoverageDiffIntegrationTests(unittest.TestCase):
    def write_fixture(self, root: Path, rules: list[str]) -> tuple[Path, Path, Path]:
        src = root / "src"
        src.mkdir(parents=True, exist_ok=True)
        (src / "openai.list").write_text("\n".join(rules) + "\n", encoding="utf-8")
        sources = root / "sources.yaml"
        sources.write_text(
            yaml.safe_dump(
                {
                    "default_root": str(root),
                    "sources": [
                        {
                            "name": "fixture",
                            "type": "surge",
                            "license": "MIT",
                            "redistributable": True,
                            "root": "src",
                            "files": {"openai": "openai.list"},
                        }
                    ],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        services = root / "services.yaml"
        services.write_text(
            yaml.safe_dump(
                {
                    "services": {
                        "openai": {
                            "display_name": "OpenAI",
                            "aliases": ["openai"],
                            "known_domains": ["openai.com"],
                        }
                    }
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        out = root / "out"
        return sources, services, out

    def run_build(self, sources: Path, services: Path, out: Path) -> dict:
        stdout = io.StringIO()
        with mock.patch("ai_rulec.paths.record_build"), redirect_stdout(stdout):
            rc = cli.main(
                [
                    "build",
                    "--services",
                    str(services),
                    "--sources",
                    str(sources),
                    "--out",
                    str(out),
                    "--skip-verify",
                ]
            )
        self.assertEqual(rc, 0, stdout.getvalue())
        return json.loads(stdout.getvalue())

    def test_build_writes_missing_baseline_then_compares_next_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources, services, out = self.write_fixture(
                root,
                ["DOMAIN-SUFFIX,openai.com", "DOMAIN-SUFFIX,cdn.openai.com"],
            )

            first = self.run_build(sources, services, out)
            diff_path = Path(diff_path_for_out(str(out)))
            self.assertTrue(diff_path.is_file())
            first_diff = json.loads(diff_path.read_text(encoding="utf-8"))
            self.assertEqual(first["coverage_diff"]["baseline"], "missing")
            self.assertEqual(first_diff["baseline"]["status"], "missing")
            self.assertEqual(first_diff["totals"]["services"], {"added": 0, "removed": 0, "changed": 0})
            self.assertEqual(first_diff["totals"]["domains"], {"added": 0, "removed": 0})
            if os.name == "posix":
                self.assertEqual(diff_path.stat().st_mode & 0o777, 0o600)

            second = self.run_build(sources, services, out)
            second_diff = json.loads(diff_path.read_text(encoding="utf-8"))
            self.assertEqual(second["coverage_diff"]["baseline"], "compared")
            self.assertEqual(second_diff["totals"]["domains"], {"added": 0, "removed": 0})
            self.assertEqual(second_diff["alerts"], [])

            (root / "src" / "openai.list").write_text(
                "DOMAIN-SUFFIX,openai.com\n", encoding="utf-8"
            )
            third = self.run_build(sources, services, out)
            third_diff = json.loads(diff_path.read_text(encoding="utf-8"))
            self.assertEqual(third["coverage_diff"]["domains_removed"], 1)
            self.assertEqual(
                third_diff["services"]["openai"]["domains_removed"],
                ["cdn.openai.com"],
            )
            self.assertEqual(third_diff["alerts"], [])


if __name__ == "__main__":
    unittest.main()
