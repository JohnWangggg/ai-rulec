from __future__ import annotations

import os
import stat
import json
import tempfile
import unittest
from pathlib import Path

from ai_rulec.adopt import (
    adopt_domains,
    adoption_domains,
    covered_by_service_domains,
    empty_adoptions,
    load_adoptions,
    merge_adopted_services,
    write_adoptions,
)
from ai_rulec.catalog import build_catalog
from ai_rulec.emit import emit_all
from ai_rulec.paths import expand_portable_path, portable_path


class AdoptionOverlayTests(unittest.TestCase):
    def test_adopt_domains_roundtrip_and_user_only_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "adopted-domains.json"
            data, added, present = adopt_domains(
                path,
                service="openai",
                domains=["cdn.openai-example.com"],
                source="test",
                now="2026-01-01T00:00:00+0000",
            )
            self.assertEqual(added, ["cdn.openai-example.com"])
            self.assertEqual(present, [])
            self.assertEqual(
                adoption_domains(data),
                {"openai": ["cdn.openai-example.com"]},
            )
            loaded = load_adoptions(path)
            meta = loaded["services"]["openai"]["domains"]["cdn.openai-example.com"]
            self.assertEqual(meta["source"], "test")
            if os.name != "nt":
                mode = stat.S_IMODE(path.stat().st_mode)
                self.assertEqual(mode, 0o600)

            _data, added, present = adopt_domains(
                path,
                service="openai",
                domains=["cdn.openai-example.com"],
                source="test",
            )
            self.assertEqual(added, [])
            self.assertEqual(present, ["cdn.openai-example.com"])

    def test_malformed_overlay_loads_as_empty_without_inventing_services(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "adopted-domains.json"
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(load_adoptions(path), empty_adoptions())
            services = {"openai": {"known_domains": ["openai.com"]}}
            merged = merge_adopted_services(services, load_adoptions(path))
            self.assertEqual(merged, services)

    def test_merge_appends_only_uncovered_exact_hosts_for_existing_services(self) -> None:
        services = {
            "openai": {"known_domains": ["openai.com"], "aliases": ["openai"]},
        }
        data = {
            "version": 1,
            "services": {
                "openai": {
                    "domains": {
                        "cdn.openai.com": {},
                        "api.openai.com": {},
                        "other.example.com": {},
                    }
                },
                "unknown": {"domains": {"invented.example.com": {}}},
            },
        }
        merged = merge_adopted_services(services, data)
        known = merged["openai"]["known_domains"]
        self.assertIn("other.example.com", known)
        self.assertNotIn("api.openai.com", known)
        self.assertNotIn("cdn.openai.com", known)
        self.assertNotIn("unknown", merged)
        self.assertTrue(covered_by_service_domains("x.cdn.openai.com", ["cdn.openai.com"]))
        self.assertFalse(covered_by_service_domains("evilcdn.openai.com", ["cdn.openai.com"]))

    def test_emit_lock_preserves_rebuild_metadata(self) -> None:
        services = {
            "openai": {
                "display_name": "OpenAI",
                "aliases": ["openai"],
                "known_domains": ["openai.com"],
                "known_processes": [],
            }
        }
        catalog, coverage = build_catalog([], services, {})
        rebuild = {
            "sources": "~/project/config/sources.yaml",
            "packs": "~/project/config/packs.yaml",
            "pack": "ai",
            "source_root": "~/project/.sources",
            "max_age_days": 90,
        }
        with tempfile.TemporaryDirectory() as tmp:
            emit_all(
                catalog,
                coverage,
                services,
                tmp,
                formats=("mihomo",),
                packs={"ai": {"prefix": "AI", "display_name": "AI"}},
                rebuild=rebuild,
            )
            lock = json.loads((Path(tmp) / "lock.json").read_text(encoding="utf-8"))
        self.assertEqual(lock["rebuild"], rebuild)

    def test_portable_paths_fold_home_and_expand_for_same_user(self) -> None:
        home = Path.home().resolve()
        candidate = home / ".ai-rulec-test-portable-path"
        portable = portable_path(candidate)
        self.assertTrue(portable.startswith("~/"), portable)
        self.assertEqual(expand_portable_path(portable), candidate)


if __name__ == "__main__":
    unittest.main()
