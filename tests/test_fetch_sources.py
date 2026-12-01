"""Tests for ai_rulec.fetch_sources (tarball fetch without git)."""

from __future__ import annotations

import io
import json
import os
import tarfile
import tempfile
import unittest

from ai_rulec.fetch_sources import (
    MARKER,
    fetch_sources,
    file_urls,
    read_marker_commit,
)

SHA = "a" * 40


def make_tarball(files: dict[str, str], prefix: str = "repo-x") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(f"{prefix}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeResp:
    def __init__(self, blob: bytes, url: str = ""):
        self._blob = blob
        self.url = url

    def read(self) -> bytes:
        return self._blob


def fake_opener(mapping: dict[str, bytes], final_urls: dict[str, str] | None = None):
    def open_url(url: str):
        for key, blob in mapping.items():
            if key in url:
                final = (final_urls or {}).get(key, url)
                return FakeResp(blob, final)
        raise OSError(f"unexpected url: {url}")

    return open_url


def tarball_mapping(blob: bytes) -> dict[str, bytes]:
    return {"archive/HEAD.tar.gz": blob}


FINAL = {k: f"https://codeload.github.com/x/y/tar.gz/{SHA}" for k in ("archive/HEAD.tar.gz",)}


class FetchSourcesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "src")

    def tearDown(self):
        self.tmp.cleanup()

    def fetch(self, blob: bytes | None = None, **kw):
        blob = blob if blob is not None else make_tarball({"data/ai.yaml": "- a.com\n"})
        mapping = tarball_mapping(blob)
        for _, url in file_urls():
            key = url.split("download/")[-1] if "download/" in url else url.rsplit("/", 1)[-1]
            mapping[key] = b"payload"
        opener = fake_opener(mapping, FINAL)
        return fetch_sources(self.root, opener=opener, **kw)

    def test_fetches_repos_and_files(self):
        report = self.fetch()
        self.assertTrue(report["ok"])
        for repo in report["repos"]:
            self.assertEqual(repo["status"], "fetched", repo)
            self.assertEqual(repo["commit"], SHA)
            target = os.path.join(self.root, repo["name"])
            self.assertTrue(os.path.isfile(os.path.join(target, "data", "ai.yaml")))
            with open(os.path.join(target, MARKER)) as fh:
                self.assertEqual(json.load(fh)["commit"], SHA)
        for item in report["files"]:
            self.assertEqual(item["status"], "fetched", item)
            self.assertTrue(os.path.isfile(os.path.join(self.root, item["path"])))

    def test_second_run_skips_everything(self):
        self.fetch()
        report = self.fetch()
        self.assertTrue(all(r["status"] == "skipped" for r in report["repos"]))
        self.assertTrue(all(f["status"] == "skipped" for f in report["files"]))

    def test_force_refetches(self):
        self.fetch()
        report = self.fetch(force=True)
        self.assertTrue(all(r["status"] == "fetched" for r in report["repos"]))

    def test_existing_git_clone_is_skipped(self):
        # a pre-existing git clone (no marker) must be treated as present
        target = os.path.join(self.root, "v2fly_domain-list-community")
        os.makedirs(os.path.join(target, ".git"))
        report = self.fetch()
        entry = next(r for r in report["repos"] if r["name"] == "v2fly_domain-list-community")
        self.assertEqual(entry["status"], "skipped")

    def test_path_traversal_members_are_dropped(self):
        blob = make_tarball({"../evil.txt": "x", "ok.txt": "y"})
        report = self.fetch(blob)
        self.assertTrue(report["ok"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "evil.txt")))
        target = os.path.join(self.root, report["repos"][0]["name"])
        self.assertTrue(os.path.isfile(os.path.join(target, "ok.txt")))

    def test_opener_failure_marks_repo_failed(self):
        def broken(url: str):
            raise OSError("network down")

        report = fetch_sources(self.root, opener=broken)
        self.assertFalse(report["ok"])
        self.assertTrue(all(r["status"] == "failed" for r in report["repos"]))
        self.assertIn("network down", report["repos"][0]["error"])

    def test_read_marker_commit(self):
        self.assertIsNone(read_marker_commit(self.root))
        self.fetch()
        target = os.path.join(self.root, "v2fly_domain-list-community")
        self.assertEqual(read_marker_commit(target), SHA[:12])

    def test_source_commit_prefers_marker(self):
        from ai_rulec.sources import _source_commit

        self.fetch()
        target = os.path.join(self.root, "v2fly_domain-list-community")
        self.assertEqual(_source_commit(target), SHA[:12])

    def test_layout_matches_sources_yaml_roots(self):
        # The directories fetch_sources writes must be exactly the roots
        # sources.yaml tells the builder to read.
        import yaml

        with open("ai_rulec/data/sources.yaml", encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)
        expected = {entry["root"] for entry in cfg["sources"]}
        from ai_rulec.fetch_sources import REPOS

        actual = {name for name, _ in REPOS}
        actual |= {rel.split(os.sep)[0] for rel, _ in file_urls()}
        self.assertEqual(actual, expected)

    def test_cli_smoke(self):
        from ai_rulec.cli import main

        # missing everything but offline-safe: the parser wiring exists
        with self.assertRaises(SystemExit) as cm:
            main(["fetch-sources", "--help"])
        self.assertEqual(cm.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
