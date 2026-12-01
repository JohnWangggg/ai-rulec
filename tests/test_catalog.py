"""Catalog ownership tests: the flags that drive strict filtering must fire."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import yaml

from ai_rulec.catalog import build_catalog, curation_compact
from ai_rulec.emit import emit_all
from ai_rulec.models import Rule

SERVICES = {
    "openai": {
        "display_name": "OpenAI",
        "aliases": ["openai", "chatgpt"],
        "known_domains": ["openai.com", "chatgpt.com"],
        "known_processes": ["ChatGPT"],
    },
    "meta": {
        "display_name": "Meta AI",
        # "meta" is a bare brand alias: it must only match the first label.
        "aliases": ["meta", "muse"],
        "known_domains": ["muse.ai", "ai.meta.com"],
        "known_processes": ["muse"],
    },
}


def _domain(value: str, hint: str | None, source: str = "jinx") -> Rule:
    return Rule(
        source=source,
        path=f".sources/{source}.yaml",
        lineno=1,
        kind="domain_suffix",
        value=value,
        service_hint=hint,
    )


class OwnerMatchingTests(unittest.TestCase):
    def test_bare_alias_anchors_at_the_first_label(self) -> None:
        # No service hint: ownership has to come from the domain itself.
        catalog, _ = build_catalog(
            [_domain("shop.meta.example", None), _domain("meta.example", None)],
            SERVICES,
            {},
        )
        domains = catalog["domains"]
        # "shop.meta.example" starts with "shop", so the bare alias "meta"
        # must not claim it for the Meta service.
        self.assertNotIn("meta", domains["shop.meta.example"]["services"])
        self.assertIn("unknown_service", domains["shop.meta.example"]["flags"])
        self.assertIn("meta", domains["meta.example"]["services"])

    def test_dotted_alias_still_matches_as_a_suffix(self) -> None:
        services = dict(SERVICES)
        services["copilot"] = {
            "display_name": "Copilot",
            "aliases": ["github-copilot.io"],
            "known_domains": [],
            "known_processes": [],
        }
        catalog, _ = build_catalog(
            [_domain("api.github-copilot.io", None)], services, {}
        )
        self.assertIn(
            "copilot", catalog["domains"]["api.github-copilot.io"]["services"]
        )

    def test_hint_conflicting_with_the_domain_owner_is_flagged(self) -> None:
        # jinx files the OpenAI-owned domain under a Meta hint: a real
        # cross-repository conflict, and the only thing this flag is for.
        catalog, coverage = build_catalog([_domain("chatgpt.com", "meta")], SERVICES, {})
        self.assertIn("chatgpt.com", coverage["conflicts"]["hint_domain_mismatch"])
        # The hint wins for ownership (it is what the source intends), but the
        # conflict stays visible.
        self.assertIn("meta", catalog["domains"]["chatgpt.com"]["services"])

    def test_matching_hint_is_not_a_conflict(self) -> None:
        catalog, coverage = build_catalog(
            [_domain("chatgpt.com", "openai")], SERVICES, {}
        )
        self.assertEqual(coverage["conflicts"]["hint_domain_mismatch"], [])
        self.assertNotIn("hint_domain_mismatch", catalog["domains"]["chatgpt.com"]["flags"])


    def test_curated_known_domain_beats_bare_alias_collision(self) -> None:
        # copilot.tencent.com starts with the bare "copilot" alias used by
        # GitHub Copilot, but services.yaml explicitly owns it for Tencent
        # CodeBuddy. Curated evidence must win over that brand collision.
        services = {
            "copilot": {
                "aliases": ["copilot", "github-copilot"],
                "known_domains": ["githubcopilot.com"],
                "known_processes": [],
            },
            "codebuddy": {
                "aliases": ["codebuddy"],
                "known_domains": ["copilot.tencent.com"],
                "known_processes": [],
            },
        }
        catalog, _ = build_catalog(
            [
                _domain("copilot.tencent.com", None),
                _domain("api.copilot.tencent.com", None),
            ],
            services,
            {},
        )
        self.assertEqual(
            catalog["domains"]["copilot.tencent.com"]["primary_service"],
            "codebuddy",
        )
        self.assertEqual(
            catalog["domains"]["api.copilot.tencent.com"]["primary_service"],
            "codebuddy",
        )


class SharedApexTests(unittest.TestCase):
    """Non-brand-suffix hosts: the full host may be curated, the shared
    apex must never become service traffic."""

    SERVICES = {
        "anthropic": {
            "display_name": "Anthropic",
            "aliases": ["anthropic", "claude"],
            "known_domains": [
                "anthropic.com",
                "anthropic.auth0.com",
                "servd-anthropic-website.b-cdn.net",
                "o1158394.ingest.us.sentry.io",
            ],
            "known_processes": [],
        },
    }

    def test_curated_host_under_shared_apex_escapes_shared_generic(self) -> None:
        # sentry.io is in SHARED_DOMAINS, so any subdomain is "shared"; but an
        # org-specific ingest host pinned in known_domains is curated and must
        # not be flagged shared_generic (which would exclude it from strict
        # output and re-create the direct-IP telemetry leak).
        catalog, _ = build_catalog(
            [_domain("o1158394.ingest.us.sentry.io", None)],
            self.SERVICES,
            {},
        )
        entry = catalog["domains"]["o1158394.ingest.us.sentry.io"]
        self.assertIn("shared", entry["flags"])
        self.assertNotIn("shared_generic", entry["flags"])
        self.assertEqual(entry["primary_service"], "anthropic")

    def test_shared_apex_itself_stays_generic_even_with_curated_subdomain(self) -> None:
        catalog, _ = build_catalog(
            [_domain("auth0.com", None), _domain("anthropic.auth0.com", None)],
            self.SERVICES,
            {},
        )
        apex = catalog["domains"]["auth0.com"]
        self.assertIn("shared_generic", apex["flags"])
        host = catalog["domains"]["anthropic.auth0.com"]
        self.assertNotIn("shared_generic", host["flags"])
        # The first label carries the brand, so even without curation this
        # host was never generic; the apex is the one that matters.
        self.assertEqual(host["primary_service"], "anthropic")

    def test_uncurated_host_under_shared_apex_is_generic(self) -> None:
        # cdn.auth0.com is shared auth0 infrastructure, not Anthropic-specific:
        # no brand in the first label, no curation -> excluded in strict mode.
        catalog, _ = build_catalog(
            [_domain("cdn.auth0.com", "anthropic")], self.SERVICES, {}
        )
        self.assertIn("shared_generic", catalog["domains"]["cdn.auth0.com"]["flags"])

    def test_known_domains_attribute_hintless_aggregate_entries(self) -> None:
        # loyalsoldier-style aggregate entries carry no service hint; ownership
        # must come from the curated known_domains suffix match.
        catalog, _ = build_catalog(
            [_domain("servd-anthropic-website.b-cdn.net", None, source="loyalsoldier")],
            self.SERVICES,
            {},
        )
        entry = catalog["domains"]["servd-anthropic-website.b-cdn.net"]
        self.assertEqual(entry["primary_service"], "anthropic")
        self.assertNotIn("unknown_service", entry["flags"])


class V2flyAttributeParsingTests(unittest.TestCase):
    def test_trailing_category_attributes_are_stripped(self) -> None:
        # v2fly tags telemetry lines like
        # "full:o33249.ingest.sentry.io @ads @telemetry"; the attributes must
        # not kill the domain (normalize_domain rejects whitespace).
        from ai_rulec.sources import parse_rule_string

        rule = parse_rule_string(
            "full:o33249.ingest.sentry.io @ads @telemetry",
            "v2fly",
            "data/openai",
            1,
            "openai",
            None,
        )
        self.assertIsNotNone(rule)
        self.assertEqual(rule.value, "o33249.ingest.sentry.io")
        self.assertEqual(rule.kind, "domain")

    def test_plain_suffix_with_attribute_is_stripped(self) -> None:
        from ai_rulec.sources import parse_rule_string

        rule = parse_rule_string(
            "example.com @telemetry", "v2fly", "data/x", 1, None, None
        )
        self.assertIsNotNone(rule)
        self.assertEqual(rule.value, "example.com")


if __name__ == "__main__":
    unittest.main()


class CuratedSeedTests(unittest.TestCase):
    """A domain pinned in services.yaml must enter the catalog even when no
    upstream source carries it — otherwise the learn -> adopt loop is a no-op."""

    def _services(self):
        return {
            "copilot": {
                "aliases": ["copilot"],
                "known_domains": [
                    "copilot.microsoft.com",  # present in sources below
                    "production-copilot-host-westus3.webpubsub.azure.com",  # net-new
                ],
            }
        }

    def test_netnew_curated_domain_is_seeded_with_ownership(self):
        rules = [
            Rule(kind="domain", value="copilot.microsoft.com", source="src",
                 path="p", lineno=1, service_hint=None),
        ]
        catalog, _coverage = build_catalog(rules, self._services(), {})
        seeded = catalog["domains"].get(
            "production-copilot-host-westus3.webpubsub.azure.com")
        self.assertIsNotNone(seeded)
        self.assertEqual(seeded["primary_service"], "copilot")
        self.assertEqual(seeded["services"]["copilot"]["sources"], ["curated"])
        self.assertIn("curated", {item["source"] for item in seeded["sources"]})

    def test_source_backed_domain_keeps_original_source(self):
        rules = [
            Rule(kind="domain", value="copilot.microsoft.com", source="src",
                 path="p", lineno=1, service_hint=None),
        ]
        catalog, _coverage = build_catalog(rules, self._services(), {})
        entry = catalog["domains"]["copilot.microsoft.com"]
        self.assertIn("src", {item["source"] for item in entry["sources"]})
        # not duplicated or overridden by the curated seed
        self.assertNotIn("curated", {item["source"] for item in entry["sources"]})

    def test_netnew_curated_process_is_seeded_with_ownership(self):
        services = self._services()
        services["copilot"]["known_processes"] = ["copilot-helper"]
        catalog, coverage = build_catalog([], services, {})
        seeded = [
            item for item in catalog["processes"]
            if item["value"] == "copilot-helper"
        ]
        self.assertEqual(len(seeded), 1)
        self.assertEqual(seeded[0]["service"], "copilot")
        self.assertEqual(seeded[0]["source"], "curated")
        self.assertEqual(coverage["services"]["copilot"]["processes"], ["copilot-helper"])
        self.assertEqual(coverage["services"]["copilot"]["process_count"], 1)

    def test_source_backed_process_is_not_duplicated_by_curated_seed(self):
        services = self._services()
        services["copilot"]["known_processes"] = ["copilot-helper"]
        rules = [
            Rule(kind="process", value="copilot-helper", source="src",
                 path="p", lineno=1, service_hint="copilot"),
        ]
        catalog, coverage = build_catalog(rules, services, {})
        matches = [
            item for item in catalog["processes"]
            if item["value"] == "copilot-helper" and item["service"] == "copilot"
        ]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["source"], "src")
        self.assertEqual(coverage["services"]["copilot"]["process_count"], 1)

    def test_same_curated_process_can_be_seeded_for_two_services(self):
        services = {
            "github": {"aliases": [], "known_domains": [], "known_processes": ["git"]},
            "gitlab": {"aliases": [], "known_domains": [], "known_processes": ["git"]},
        }
        catalog, coverage = build_catalog([], services, {})
        owners = sorted(
            item["service"] for item in catalog["processes"] if item["value"] == "git"
        )
        self.assertEqual(owners, ["github", "gitlab"])
        self.assertEqual(coverage["services"]["github"]["processes"], ["git"])
        self.assertEqual(coverage["services"]["gitlab"]["processes"], ["git"])

    def test_curated_process_reaches_classical_provider_not_domain_provider(self):
        services = self._services()
        services["copilot"]["known_processes"] = ["copilot-helper"]
        catalog, coverage = build_catalog([], services, {})
        with tempfile.TemporaryDirectory() as raw:
            emit_all(catalog, coverage, services, raw, formats=("mihomo",))
            classical = (Path(raw) / "AI-Rules" / "copilot.yaml").read_text(
                encoding="utf-8"
            )
            domain_only = (Path(raw) / "AI-Rules" / "copilot.domain.yaml").read_text(
                encoding="utf-8"
            )
        self.assertIn("PROCESS-NAME,copilot-helper", classical)
        self.assertNotIn("PROCESS-NAME,copilot-helper", domain_only)
        # behavior=domain providers use mihomo's domain-set syntax, not
        # classical RULE text. "+." preserves DOMAIN-SUFFIX semantics:
        # the exact host and every subdomain both match.
        self.assertIn("- +.copilot.microsoft.com", domain_only)
        self.assertNotIn("DOMAIN-SUFFIX,", domain_only)

    def test_process_only_service_skips_empty_domain_stage(self):
        services = {
            "helper": {
                "aliases": [],
                "known_domains": [],
                "known_processes": ["helper-cli"],
            }
        }
        catalog, coverage = build_catalog([], services, {})
        with tempfile.TemporaryDirectory() as raw:
            emit_all(catalog, coverage, services, raw, formats=("mihomo",))
            config = yaml.safe_load(
                (Path(raw) / "mihomo-config.yaml").read_text(encoding="utf-8")
            )
        self.assertEqual(
            config["rules"],
            ["RULE-SET,helper,AI-helper", "MATCH,DIRECT"],
        )

    def test_mihomo_rules_are_domain_first_then_classical(self):
        services = {
            "github": {
                "aliases": [],
                "known_domains": ["github.com"],
                "known_processes": ["git"],
            },
            "gitlab": {
                "aliases": [],
                "known_domains": ["gitlab.com"],
                "known_processes": ["git"],
            },
        }
        catalog, coverage = build_catalog([], services, {})
        with tempfile.TemporaryDirectory() as raw:
            emit_all(catalog, coverage, services, raw, formats=("mihomo",))
            config = yaml.safe_load(
                (Path(raw) / "mihomo-config.yaml").read_text(encoding="utf-8")
            )
        self.assertEqual(
            config["rules"],
            [
                "RULE-SET,github-domain,AI-github",
                "RULE-SET,gitlab-domain,AI-gitlab",
                "RULE-SET,github,AI-github",
                "RULE-SET,gitlab,AI-gitlab",
                "MATCH,DIRECT",
            ],
        )


class CurationConflictTests(unittest.TestCase):
    """Curation self-consistency: deterministic catalog bugs with no valid
    interpretation, distinct from legitimate ecosystem overlaps."""

    def test_duplicate_known_domain_across_services_is_flagged(self) -> None:
        services = {
            "alpha": {"aliases": [], "known_domains": ["dup.example.com", "alpha.com"]},
            "beta": {"aliases": [], "known_domains":["dup.example.com", "beta.com"]},
        }
        _, coverage = build_catalog([], services, {})
        curation = coverage["conflicts"]["curation"]
        self.assertEqual(
            curation["duplicate_known_domains"],
            {"dup.example.com": ["alpha", "beta"]},
        )

    def test_same_service_duplicate_is_not_a_conflict(self) -> None:
        services = {
            "alpha": {"aliases": [], "known_domains": ["alpha.com", "alpha.com"]},
        }
        _, coverage = build_catalog([], services, {})
        self.assertEqual(
            coverage["conflicts"]["curation"]["duplicate_known_domains"], {}
        )

    def test_shared_apex_overclaim_is_flagged(self) -> None:
        services = {
            "alpha": {"aliases": [], "known_domains": ["sentry.io"]},
            "beta": {"aliases": [], "known_domains": ["o1.ingest.sentry.io"]},
        }
        _, coverage = build_catalog([], services, {})
        curation = coverage["conflicts"]["curation"]
        # Curating the bare apex claims every tenant of the shared infrastructure.
        self.assertEqual(curation["shared_apex_overclaims"], {"sentry.io": "alpha"})
        # A tenant-specific host under the shared apex is the documented use.
        self.assertNotIn("o1.ingest.sentry.io", curation["shared_apex_overclaims"])

    def test_alias_collision_across_services_is_flagged(self) -> None:
        services = {
            "alpha": {"aliases": ["shared-alias"]},
            "beta": {"aliases": ["shared-alias"]},
        }
        _, coverage = build_catalog([], services, {})
        self.assertEqual(
            coverage["conflicts"]["curation"]["alias_collisions"],
            {"shared-alias": ["alpha", "beta"]},
        )

    def test_service_id_colliding_with_another_services_alias_is_flagged(self) -> None:
        services = {
            "copilot": {"aliases": ["github-copilot"]},
            "other": {"aliases": ["copilot"]},
        }
        _, coverage = build_catalog([], services, {})
        self.assertEqual(
            coverage["conflicts"]["curation"]["alias_collisions"],
            {"copilot": ["copilot", "other"]},
        )

    def test_clean_catalog_has_no_curation_conflicts(self) -> None:
        _, coverage = build_catalog([], SERVICES, {})
        curation = coverage["conflicts"]["curation"]
        self.assertEqual(curation["duplicate_known_domains"], {})
        self.assertEqual(curation["shared_apex_overclaims"], {})
        self.assertEqual(curation["alias_collisions"], {})

    def test_compact_counts_only_expose_counts(self) -> None:
        services = {
            "alpha": {"aliases": ["shared-alias"], "known_domains": ["dup.example.com"]},
            "beta": {"aliases": ["shared-alias"], "known_domains": ["dup.example.com"]},
        }
        _, coverage = build_catalog([], services, {})
        compact = curation_compact(coverage["conflicts"]["curation"])
        self.assertEqual(
            compact,
            {
                "duplicate_known_domains": 1,
                "shared_apex_overclaims": 0,
                "alias_collisions": 1,
            },
        )
        self.assertNotIn("dup.example.com", json.dumps(compact))

    def test_normalization_applies_before_comparison(self) -> None:
        services = {
            "alpha": {"aliases": [], "known_domains": ["Dup.Example.com."]},
            "beta": {"aliases": [], "known_domains": ["dup.example.com"]},
        }
        _, coverage = build_catalog([], services, {})
        self.assertEqual(
            coverage["conflicts"]["curation"]["duplicate_known_domains"],
            {"dup.example.com": ["alpha", "beta"]},
        )


class SourceMatrixTests(unittest.TestCase):
    """Per-source contribution stats: public upstream metadata, seeded from
    source_meta so silent fetch failures stay visible."""

    def _build(self, rules, services, meta):
        return build_catalog(rules, services, meta)

    def test_zero_rule_source_appears_empty(self) -> None:
        # A configured source whose files are missing/empty contributes no
        # rules; it must still appear in the matrix instead of vanishing.
        meta = {"jinx": {"files": {}}, "deadsrc": {"files": {}}}
        _, coverage = self._build(
            [_domain("openai.com", "openai")], SERVICES, meta
        )
        sources = coverage["sources"]
        self.assertIn("deadsrc", sources)
        self.assertTrue(sources["deadsrc"]["empty"])
        self.assertEqual(sources["deadsrc"]["domain_rules"], 0)
        self.assertFalse(sources["jinx"]["empty"])

    def test_routed_and_unrouted_split(self) -> None:
        meta = {"jinx": {"files": {}}}
        rules = [
            _domain("openai.com", "openai"),
            _domain("unattributable.example", None),
        ]
        _, coverage = self._build(rules, SERVICES, meta)
        jinx = coverage["sources"]["jinx"]
        self.assertEqual(jinx["domain_rules"], 2)
        self.assertEqual(jinx["routed_domains"], 1)
        self.assertEqual(jinx["unrouted_domains"], 1)
        self.assertEqual(jinx["services"], ["openai"])

    def test_process_asn_cidr_counts(self) -> None:
        from ai_rulec.models import Rule

        def _rule(kind: str, value: str) -> Rule:
            return Rule(
                source="jinx",
                path=".sources/jinx.yaml",
                lineno=1,
                kind=kind,
                value=value,
                service_hint="openai",
            )

        meta = {"jinx": {"files": {}}}
        rules = [
            _rule("process", "ChatGPT"),
            _rule("ip_asn", "AS14061"),
            _rule("ip_cidr", "1.2.3.0/24"),
        ]
        _, coverage = self._build(rules, SERVICES, meta)
        jinx = coverage["sources"]["jinx"]
        self.assertEqual(jinx["process_rules"], 1)
        self.assertEqual(jinx["ip_asn_rules"], 1)
        self.assertEqual(jinx["ip_cidr_rules"], 1)
        self.assertFalse(jinx["empty"])

    def test_curated_seeds_do_not_count_as_source_contribution(self) -> None:
        # Curated known_domains enter the catalog seeded with source "curated";
        # they are the user's own catalog, not upstream contribution.
        meta = {"jinx": {"files": {}}}
        _, coverage = self._build([], SERVICES, meta)
        jinx = coverage["sources"]["jinx"]
        self.assertEqual(jinx["domain_rules"], 0)
        self.assertTrue(jinx["empty"])

    def test_multi_source_domain_counts_once_per_source(self) -> None:
        meta = {"jinx": {"files": {}}, "v2fly": {"files": {}}}

        def _both(value: str) -> list:
            return [
                _domain(value, "openai", source="jinx"),
                _domain(value, "openai", source="v2fly"),
            ]

        _, coverage = self._build(_both("openai.com"), SERVICES, meta)
        self.assertEqual(coverage["sources"]["jinx"]["domain_rules"], 1)
        self.assertEqual(coverage["sources"]["v2fly"]["domain_rules"], 1)
