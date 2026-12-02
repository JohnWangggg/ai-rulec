from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

from ai_rulec import cli
from ai_rulec.agent_context import build_agent_context, display_path
from ai_rulec.coverage_diff import compare_coverage


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def make_layout(root: Path) -> tuple[Path, Path, Path]:
    profile = root / "profiles" / "demo.yaml"
    write_yaml(
        profile,
        {
            "mixed-port": 65001,
            "proxies": [
                {
                    "name": "Secret Node",
                    "type": "ss",
                    "server": "secret-node.example",
                    "port": 443,
                }
            ],
            "proxy-groups": [
                {"name": "手动选择", "type": "select", "proxies": ["Secret Node"]},
                {"name": "自动选择", "type": "url-test", "proxies": ["Secret Node"]},
                {"name": "AI-openai", "type": "select", "proxies": ["手动选择", "DIRECT"]},
                {"name": "AI-anthropic", "type": "select", "proxies": ["Secret Node", "DIRECT"]},
                {"name": "AI-copilot", "type": "select", "proxies": ["自动选择", "DIRECT"]},
                {"name": "AI", "type": "select", "proxies": ["AI-openai", "AI-anthropic", "AI-copilot"]},
            ],
            "rule-providers": {
                "openai": {
                    "type": "file",
                    "behavior": "classical",
                    "path": "./AI-Rules/openai.yaml",
                }
            },
            "rules": [
                "RULE-SET,openai-domain,AI-openai",
                "RULE-SET,openai,AI-openai",
                "RULE-SET,anthropic,AI-anthropic",
                "RULE-SET,copilot,AI-copilot",
                "MATCH,DIRECT",
            ],
        },
    )
    write_yaml(root / "config.yaml", {"mixed-port": 65001})

    out = root / "out"
    out.mkdir(parents=True)
    (out / "catalog.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "generated_at": "2026-01-01T00:00:00+00:00",
                "domains": {"openai.example": {}},
                "processes": {},
                "ip_asns": {},
                "ip_cidrs": {},
                "url_regex": {},
            }
        ),
        encoding="utf-8",
    )
    (out / "coverage.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "generated_at": "2026-01-01T00:00:00+00:00",
                "services": {"openai": {}, "anthropic": {}, "copilot": {}},
                "summary": {"services": 3, "domains": 1},
            }
        ),
        encoding="utf-8",
    )
    write_yaml(
        out / "mihomo-meta.yaml",
        {
            "x-ai-rulec-egress-policies": {
                "openai": {"stability": "required"},
                "copilot": {"stability": "required"},
            },
            "rule-providers": {"openai": {"type": "file", "path": "./AI-Rules/openai.yaml"}},
            "proxy-groups": [{"name": "AI-openai", "type": "select", "proxies": ["DIRECT"]}],
            "rules": ["RULE-SET,openai,AI-openai"],
        },
    )
    return profile, out, out / "mihomo-meta.yaml"


class AgentContextTests(unittest.TestCase):
    def test_profile_services_are_structured_and_proxy_nodes_are_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            context = build_agent_context(profile, out=out, meta=meta)

            services = context["profile"]["services"]
            self.assertEqual(services["openai"]["egress"]["name"], "手动选择")
            self.assertEqual(services["openai"]["egress"]["type"], "group")
            self.assertEqual(services["anthropic"]["egress"]["type"], "proxy-node")
            self.assertTrue(services["anthropic"]["egress"]["redacted"])
            self.assertEqual(services["copilot"]["egress"]["name"], "自动选择")
            self.assertTrue(services["copilot"]["egress"]["auto_switch"])
            self.assertTrue(services["copilot"]["auto_switch_risk"])
            self.assertEqual(services["openai"]["egress_policy"]["stability"], "required")
            self.assertFalse(services["openai"]["egress_policy_violation"])
            self.assertTrue(services["copilot"]["egress_policy_violation"])
            self.assertEqual(
                context["build"]["meta"]["egress_policies"]["openai"]["stability"],
                "required",
            )

            rendered = json.dumps(context, ensure_ascii=False)
            self.assertNotIn("Secret Node", rendered)
            self.assertNotIn("secret-node.example", rendered)
            available = context["profile"]["available_egress_groups"]
            self.assertIn({"name": "自动选择", "type": "url-test", "auto_switch": True}, available)
            self.assertNotIn("AI-openai", [item["name"] for item in available])

    def test_build_coverage_diff_is_compact_and_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            before = {
                "schema_version": 1,
                "generated_at": "2026-01-01T00:00:00+00:00",
                "services": {
                    "openai": {
                        "domains": ["removed-host.example"],
                        "processes": [],
                        "ip_asns": [],
                        "ip_cidrs": [],
                        "sources": [],
                    }
                },
            }
            after = {
                "schema_version": 1,
                "generated_at": "2026-01-02T00:00:00+00:00",
                "services": {
                    "openai": {
                        "domains": [],
                        "processes": [],
                        "ip_asns": [],
                        "ip_cidrs": [],
                        "sources": [],
                    }
                },
            }
            diff = compare_coverage(before, after, baseline_status="compared")
            (out / "coverage-diff.json").write_text(json.dumps(diff), encoding="utf-8")

            context = build_agent_context(profile, out=out, meta=meta)
            section = context["build"]["coverage_diff"]

            self.assertTrue(section["exists"])
            self.assertEqual(section["baseline"], "compared")
            self.assertEqual(section["domains_removed"], 1)
            self.assertEqual(section["alerts"][0]["service"], "openai")
            self.assertNotIn("removed-host.example", json.dumps(section))

    def test_build_curation_conflicts_are_compact_counts_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            coverage = json.loads((out / "coverage.json").read_text(encoding="utf-8"))
            coverage["conflicts"] = {
                "curation": {
                    "duplicate_known_domains": {"adopted-host.example": ["openai", "copilot"]},
                    "shared_apex_overclaims": {"sentry.io": "openai"},
                    "alias_collisions": {},
                }
            }
            (out / "coverage.json").write_text(json.dumps(coverage), encoding="utf-8")

            context = build_agent_context(profile, out=out, meta=meta)
            curation = context["build"]["coverage"]["curation_conflicts"]

            self.assertEqual(curation["duplicate_known_domains"], 1)
            self.assertEqual(curation["shared_apex_overclaims"], 1)
            self.assertEqual(curation["alias_collisions"], 0)
            rendered = json.dumps(context["build"]["coverage"])
            self.assertNotIn("adopted-host.example", rendered)
            self.assertNotIn("sentry.io", rendered)

    def test_build_sources_matrix_is_compact_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            coverage = json.loads((out / "coverage.json").read_text(encoding="utf-8"))
            coverage["sources"] = {
                "jinx": {
                    "domain_rules": 10,
                    "routed_domains": 9,
                    "unrouted_domains": 1,
                    "process_rules": 2,
                    "ip_asn_rules": 0,
                    "ip_cidr_rules": 0,
                    "services": ["openai"],
                    "empty": False,
                },
                "deadsrc": {
                    "domain_rules": 0,
                    "routed_domains": 0,
                    "unrouted_domains": 0,
                    "process_rules": 0,
                    "ip_asn_rules": 0,
                    "ip_cidr_rules": 0,
                    "services": [],
                    "empty": True,
                },
            }
            (out / "coverage.json").write_text(json.dumps(coverage), encoding="utf-8")

            context = build_agent_context(profile, out=out, meta=meta)
            sources = context["build"]["coverage"]["sources"]

            self.assertEqual(sources["jinx"]["domain_rules"], 10)
            self.assertEqual(sources["jinx"]["unrouted_domains"], 1)
            self.assertTrue(sources["deadsrc"]["empty"])
            # The service list stays in the artifact; context keeps counts only
            # to stay compact.
            self.assertNotIn("services", sources["jinx"])

    def test_direct_primary_egress_is_policy_violation_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            data["proxy-groups"].insert(
                2, {"name": "AI-netflix", "type": "select", "proxies": ["DIRECT"]}
            )
            data["rules"].insert(0, "RULE-SET,netflix,AI-netflix")
            write_yaml(profile, data)

            context = build_agent_context(profile, out=out, meta=meta)
            netflix = context["profile"]["services"]["netflix"]
            self.assertEqual(netflix["egress"]["name"], "DIRECT")
            self.assertEqual(netflix["egress_policy"]["direct"], "forbid")
            self.assertTrue(netflix["egress_policy_violation"])
            self.assertEqual(netflix["egress_policy_reasons"], ["direct"])
            self.assertEqual(context["profile"]["direct_exit_targets"][0]["service"], "netflix")

    def test_optional_policy_keeps_raw_auto_switch_fact_but_clears_violation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            data = yaml.safe_load(meta.read_text(encoding="utf-8"))
            data["x-ai-rulec-egress-policies"]["copilot"] = {"stability": "optional"}
            write_yaml(meta, data)
            context = build_agent_context(profile, out=out, meta=meta)
            copilot = context["profile"]["services"]["copilot"]
            self.assertTrue(copilot["egress"]["auto_switch"])
            self.assertTrue(copilot["auto_switch_risk"])
            self.assertFalse(copilot["egress_policy_violation"])
            self.assertEqual(copilot["egress_policy"]["stability"], "optional")

    def test_builtin_generated_groups_are_still_mapped_when_rules_are_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            data = yaml.safe_load(profile.read_text(encoding="utf-8"))
            data["rules"] = ["MATCH,DIRECT"]
            write_yaml(profile, data)
            context = build_agent_context(profile, out=out, meta=meta)
            services = context["profile"]["services"]
            self.assertIn("openai", services)
            self.assertEqual(services["openai"]["group"], "AI-openai")
            self.assertEqual(services["openai"]["egress"]["name"], "手动选择")

    def test_learned_domains_are_hidden_unless_explicitly_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            (out / "learned-domains.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "generated_at": "2026-01-01T00:00:00+00:00",
                        "configured": True,
                        "available": True,
                        "summary": {"candidates": 1},
                        "candidates": [
                            {
                                "domain": "cdn-private.example",
                                "apex": "cdn-private.example",
                                "services": ["openai"],
                                "evidence": ["process"],
                                "processes": ["codex"],
                                "process_matches": ["codex"],
                                "count": 3,
                                "first_seen": "2026-01-01T00:00:00+0000",
                                "last_seen": "2026-01-01T00:01:00+0000",
                                "sample_chains": [["Secret Node"]],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            hidden = build_agent_context(profile, out=out, meta=meta)
            self.assertEqual(hidden["learn"]["candidate_count"], 1)
            self.assertEqual(hidden["learn"]["service_counts"], {"openai": 1})
            self.assertEqual(hidden["learn"]["candidates"], [])
            self.assertNotIn("cdn-private.example", json.dumps(hidden))

            included = build_agent_context(
                profile, out=out, meta=meta, include_learned_domains=True
            )
            candidate = included["learn"]["candidates"][0]
            self.assertEqual(candidate["domain"], "cdn-private.example")
            self.assertEqual(candidate["processes"], ["codex"])
            self.assertNotIn("sample_chains", candidate)
            self.assertNotIn("Secret Node", json.dumps(included))

    def test_covered_learned_candidates_leave_active_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            (out / "learned-domains.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "generated_at": "2026-01-01T00:00:00+00:00",
                        "configured": True,
                        "available": True,
                        "summary": {"candidates": 2},
                        "candidates": [
                            {
                                # Covered by the real bundled catalog: openai.com
                                # is curated, so this host no longer falls back.
                                "domain": "api.openai.com",
                                "services": ["openai"],
                                "evidence": ["brand"],
                                "count": 9,
                                "last_seen": "2026-01-01T00:01:00+0000",
                            },
                            {
                                # Uncovered but genuinely brand-matching: the
                                # openai alias (>= 5 chars) substring-hits.
                                "domain": "cdn-openai-x.example.net",
                                "services": ["openai"],
                                "evidence": ["brand"],
                                "count": 1,
                                "last_seen": "2026-01-01T00:01:00+0000",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            context = build_agent_context(profile, out=out, meta=meta)
            section = context["learn"]

            self.assertEqual(section["candidate_count"], 1)
            self.assertEqual(section["covered_count"], 1)
            self.assertEqual(section["service_counts"], {"openai": 1})

    def test_runtime_history_is_summarized_without_probe_urls_or_backup_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            secret_probe = "https://user:pass@intranet.example/private?token=abc"
            backup_path = str(root / "profiles" / "demo.yaml.bak.1")
            (out / "runtime-history.jsonl").write_text(
                json.dumps(
                    {
                        "type": "verified-apply",
                        "checked_at": "2026-01-01T00:00:00+00:00",
                        "status": "fail",
                        "proxy": "http://proxy-user:proxy-pass@127.0.0.1:7890",
                        "regressions": [{"id": "intranet", "before_ok": True, "after_ok": False}],
                        "improvements": [],
                        "changed": [],
                        "limitations": ["core was not reloaded"],
                        "backup": {"profile": backup_path},
                        "before": {"summary": {"ok": 1, "total": 1}, "checks": [{"url": secret_probe}]},
                        "after": {"summary": {"ok": 0, "total": 1}, "checks": [{"url": secret_probe}]},
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            (out / "agent-plan-history.jsonl").write_text(
                json.dumps(
                    {
                        "type": "agent-plan",
                        "checked_at": "2026-01-01T00:02:00+00:00",
                        "mode": "execute",
                        "ok": False,
                        "profile": str(profile),
                        "plan": {
                            "summary": "pin openai",
                            "action": "apply",
                            "mapping": {"openai": "手动选择"},
                            "target": None,
                        },
                        "result": {"validation_errors": ["unsafe egress"]},
                        "error": "runtime regression with " + backup_path,
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            context = build_agent_context(profile, out=out, meta=meta)
            latest = context["runtime"]["verified_apply_history"]["latest"]
            self.assertEqual(latest["status"], "fail")
            self.assertEqual(latest["regressions"], {"count": 1, "ids": ["intranet"]})
            self.assertEqual(latest["before_checks"], {"ok": 1, "total": 1})
            self.assertEqual(latest["limitations_count"], 1)
            trends = context["runtime"]["trends"]
            self.assertEqual(trends["kind"], "ai-rulec-runtime-trends")
            self.assertEqual(trends["status_counts"], {"fail": 1})
            self.assertEqual(trends["latest"]["status"], "fail")
            self.assertEqual(trends["regressions"]["total"], 1)
            rendered = json.dumps(context)
            self.assertNotIn("intranet.example", rendered)
            self.assertNotIn("proxy-user", rendered)
            self.assertNotIn("token=abc", rendered)
            self.assertNotIn("demo.yaml.bak.1", rendered)
            plan_latest = context["runtime"]["agent_plan_history"]["latest"]
            self.assertEqual(plan_latest["action"], "apply")
            self.assertEqual(plan_latest["mapping"], {"openai": "手动选择"})
            self.assertEqual(plan_latest["validation_errors"], 1)
            self.assertTrue(plan_latest["error_present"])
            self.assertNotIn("runtime regression", json.dumps(plan_latest))

    def test_refresh_health_without_profile_and_redacts_proxy_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _profile, out, meta = make_layout(root)
            proxy = "http://proxy-user:proxy-pass@127.0.0.1:9"

            def fake_check_agents(agents, names, **kwargs):
                return {
                    "agents": [
                        {
                            "name": "demo",
                            "service": "openai",
                            "status": "ok",
                            "reason": None,
                            "route": "proxy",
                            "summary": {"total": 1, "ok": 1},
                        }
                    ],
                    "summary": {"total": 1, "ok": 1, "down": 0, "degraded": 0},
                }

            agents_yaml = root / "agents.yaml"
            write_yaml(
                agents_yaml,
                {
                    "agents": {
                        "demo": {
                            "display_name": "Demo",
                            "service": "openai",
                            "checks": [
                                {"type": "http", "url": "https://example.test", "required": True}
                            ],
                        }
                    }
                },
            )
            with mock.patch("ai_rulec.health.check_agents", side_effect=fake_check_agents), mock.patch(
                "ai_rulec.health.port_open", return_value=True
            ):
                context = build_agent_context(
                    None,
                    out=out,
                    meta=meta,
                    agents_path=str(agents_yaml),
                    proxy_url=proxy,
                    refresh_health=True,
                )
            results = context["health"]["results"]
            self.assertEqual(results["agents"][0]["name"], "demo")
            self.assertTrue(context["health"]["refreshed"])
            self.assertFalse(context["runtime"]["profile_attached"])
            self.assertIn("controller", context["runtime"])
            self.assertIn("backups", context["runtime"])
            rendered = json.dumps(context)
            self.assertNotIn("proxy-user:proxy-pass", rendered)

            with mock.patch("ai_rulec.health.port_open", return_value=False):
                skipped = build_agent_context(
                    None,
                    out=out,
                    meta=meta,
                    agents_path=str(agents_yaml),
                    proxy_url=proxy,
                    refresh_health=True,
                )
            rendered = json.dumps(skipped)
            self.assertIn("http://127.0.0.1:9/ is not listening", rendered)
            self.assertNotIn("proxy-user:proxy-pass", rendered)

    def test_static_agent_catalog_is_present_without_refreshing_network_health(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            context = build_agent_context(profile, out=out, meta=meta)
            health = context["health"]
            self.assertFalse(health["refreshed"])
            self.assertIsNone(health["results"])
            self.assertIn("claude-code", health["catalog"])
            self.assertIn("proxy_behavior", health["catalog"]["claude-code"])
            self.assertIn("no network requests", health["note"])

    def test_home_paths_are_folded_recursively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(Path, "home", return_value=root):
                self.assertEqual(display_path(str(root / "profiles" / "demo.yaml")), "~/profiles/demo.yaml")
                profile, out, meta = make_layout(root)
                context = build_agent_context(profile, out=out, meta=meta)
                self.assertEqual(context["profile"]["path"], "~/profiles/demo.yaml")
                self.assertNotIn(str(root), json.dumps(context))

    def test_cli_outputs_schema_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, out, meta = make_layout(root)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = cli.main(
                    [
                        "agent-context",
                        str(profile),
                        "--out",
                        str(out),
                        "--meta",
                        str(meta),
                    ]
                )
            self.assertEqual(code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["schema_version"], 1)
            self.assertEqual(payload["kind"], "ai-rulec-agent-context")
            self.assertIn("safety_rules", payload)
            capabilities = payload["capabilities"]["read_only"]
            self.assertIn("ai-rulec verify", capabilities)
            self.assertIn("ai-rulec runtime-trends --json", capabilities)
            self.assertNotIn("ai-rulec service list", capabilities)
            self.assertTrue(payload["capabilities"]["runtime_trends"])
            self.assertTrue(payload["capabilities"]["agent_init"])
            self.assertIn(
                "ai-rulec agent-init --for claude-code",
                payload["capabilities"]["agent_init_commands"],
            )


if __name__ == "__main__":
    unittest.main()
