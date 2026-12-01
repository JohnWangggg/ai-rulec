"""Fetch upstream rule sources without requiring git or bash.

Replaces scripts/fetch_sources.sh and the mirrored copy inside
scripts/install.ps1 with one implementation that ships inside the
package, so pip-installed users and the platform installers share the
same code path. Git clones are replaced by GitHub tarball downloads:
the redirect to codeload embeds the commit sha, so provenance is kept
without a git binary or the GitHub API.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

REPOS: list[tuple[str, str]] = [
    ("v2fly_domain-list-community", "v2fly/domain-list-community"),
    ("jinxinkai_clash-ai-rules", "jinxinkai/clash-ai-rules"),
    ("G4free_clash-ruleset", "G4free/clash-ruleset"),
    ("ma-wenqian_ai-proxy-rules", "ma-wenqian/ai-proxy-rules"),
    ("SukkaW_Surge", "SukkaW/Surge"),
]

BM7_NAMES = ["OpenAI", "Anthropic", "Claude", "Gemini", "BardAI", "Copilot"]
LOYALSOLDIER_NAMES = ["direct", "proxy", "reject"]

MARKER = ".ai-rulec-fetch.json"
USER_AGENT = "ai-rulec-fetch-sources"

Opener = Callable[[str], Any]


def _default_opener(timeout: int) -> Opener:
    def open_url(url: str) -> Any:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        return urllib.request.urlopen(req, timeout=timeout)

    return open_url


def file_urls() -> list[tuple[str, str]]:
    """(relative path under the sources root, download url) pairs."""
    out: list[tuple[str, str]] = []
    for name in BM7_NAMES:
        out.append(
            (
                os.path.join("bm7", f"{name}.yaml"),
                "https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/"
                f"master/rule/Clash/{name}/{name}.yaml",
            )
        )
    for name in LOYALSOLDIER_NAMES:
        out.append(
            (
                os.path.join("loyalsoldier", f"{name}.txt"),
                "https://github.com/Loyalsoldier/clash-rules/releases/"
                f"latest/download/{name}.txt",
            )
        )
    return out


def _non_empty_dir(path: str) -> bool:
    return os.path.isdir(path) and bool(os.listdir(path))


def _commit_from_url(url: str) -> str | None:
    m = re.search(r"/tar\.gz/([0-9a-f]{40})(?:\?|$)", url)
    if m:
        return m.group(1)
    return None


def _extract_repo(blob: bytes, target: str) -> None:
    """Extract a GitHub tarball into target, stripping the top-level prefix."""
    staging = tempfile.mkdtemp(prefix="ai-rulec-fetch-", dir=os.path.dirname(target) or None)
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for member in tar.getmembers():
                if not (member.isfile() or member.isdir()):
                    continue
                parts = [
                    p
                    for p in member.name.replace("\\", "/").split("/")
                    if p not in ("", ".")
                ]
                if len(parts) < 2:
                    continue  # everything lives below the repo-<sha>/ prefix
                rel = parts[1:]
                if any(p == ".." for p in rel):
                    continue
                dest = os.path.join(staging, *rel)
                if member.isdir():
                    os.makedirs(dest, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                src = tar.extractfile(member)
                if src is None:
                    continue
                with open(dest, "wb") as fh:
                    shutil.copyfileobj(src, fh)
                os.chmod(dest, 0o644)
        if os.path.isdir(target):
            shutil.rmtree(target)
        os.replace(staging, target)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _write_file(path: str, blob: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="ai-rulec-fetch-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def fetch_sources(
    root: str,
    *,
    force: bool = False,
    timeout: int = 300,
    opener: Opener | None = None,
) -> dict[str, Any]:
    """Fetch every upstream source below root; return a per-item report."""
    open_url = opener or _default_opener(timeout)
    os.makedirs(root, exist_ok=True)
    report: dict[str, Any] = {"root": root, "repos": [], "files": [], "ok": True}

    for name, slug in REPOS:
        item: dict[str, Any] = {"name": name, "status": "skipped", "commit": None, "error": None}
        target = os.path.join(root, name)
        if _non_empty_dir(target) and not force:
            report["repos"].append(item)
            continue
        try:
            resp = open_url(f"https://github.com/{slug}/archive/HEAD.tar.gz")
            blob = resp.read()
            item["commit"] = _commit_from_url(getattr(resp, "url", "") or "")
            _extract_repo(blob, target)
            marker = {
                "repo": slug,
                "commit": item["commit"],
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }
            with open(os.path.join(target, MARKER), "w", encoding="utf-8") as fh:
                json.dump(marker, fh, indent=2)
                fh.write("\n")
            item["status"] = "fetched"
        except Exception as exc:  # network, tar, disk — report per repo
            item["status"] = "failed"
            item["error"] = f"{type(exc).__name__}: {exc}"
            report["ok"] = False
        report["repos"].append(item)

    for rel, url in file_urls():
        item = {"path": rel, "status": "skipped", "error": None}
        target = os.path.join(root, rel)
        if os.path.isfile(target) and os.path.getsize(target) > 0 and not force:
            report["files"].append(item)
            continue
        try:
            _write_file(target, open_url(url).read())
            item["status"] = "fetched"
        except Exception as exc:
            item["status"] = "failed"
            item["error"] = f"{type(exc).__name__}: {exc}"
            report["ok"] = False
        report["files"].append(item)

    return report


def read_marker_commit(root: str) -> str | None:
    """Commit recorded by fetch_sources for a tarball-extracted repo, if any."""
    try:
        with open(os.path.join(root, MARKER), encoding="utf-8") as fh:
            commit = json.load(fh).get("commit")
            return str(commit)[:12] if commit else None
    except (OSError, ValueError):
        return None
