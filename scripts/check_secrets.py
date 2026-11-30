#!/usr/bin/env python3
"""Scan tracked files (and optionally git history) for obvious secrets.

This is a guardrail, not a full secret scanner. It deliberately uses narrow
patterns to keep false positives low; review every hit manually.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

PATTERNS: dict[str, re.Pattern[str]] = {
    "private-key": re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC |PGP )?PRIVATE KEY-----"),
    "openai-key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    "github-token": re.compile(r"\b(?:ghp_|github_pat_)[A-Za-z0-9_]{20,}"),
    "aws-key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "google-key": re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    "slack-token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    "proxy-uri": re.compile(r"\b(?:vmess|vless|trojan|ss|hysteria2?)://"),
    "credential-assignment": re.compile(
        r"(?i)\b(?:api[_-]?key|apikey|secret|password|passwd|access[_-]?token|auth[_-]?token)"
        r"\b\s*[:=]\s*['\"]?[^\s'\"#]{8,}"
    ),
    "absolute-home": re.compile(r"/(?:Users|home)/[\w.-]+"),
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
}


# Exact dummy values used in test fixtures.  Real credentials never say
# "test-secret"; treating them as hits would force tests into obfuscation.
PLACEHOLDER_VALUES = {
    "test-secret",
    "test-token",
    "test-key",
    "dummy",
    "changeme",
    "redacted",
}


def _is_documentation_email(email: str) -> bool:
    """Reserved documentation domains are fixtures, not deliverable identities."""
    host = email.rsplit("@", 1)[-1].lower()
    return (
        host in {"example.com", "example.net", "example.org"}
        or host.endswith(".test")
        or host.endswith(".example")
    )


def _credential_value(match: re.Match) -> str:
    """The right-hand side of a credential-looking assignment."""
    return match.group(0).split("=", 1)[-1].split(":", 1)[-1].strip().strip("'\"")


def _is_code_expression(value: str) -> bool:
    """``secret = data.get(`` is an assignment of code, not a committed secret.

    Real leaked credentials are bare tokens; they never contain a parenthesis.
    Without this guard every legitimate line that *handles* a credential
    (reading config, passing it to a HTTP helper) would be unwritable.
    """
    return "(" in value


def _mask(value: str, keep: int = 6) -> str:
    return value[:keep] + "…" if len(value) > keep else "…"


def scan_text(text: str, where: str) -> list[str]:
    hits: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, rx in PATTERNS.items():
            match = rx.search(line)
            if not match:
                continue
            # GitHub noreply addresses are meant to be published; flagging the
            # exact identity we rewrote the history to would be a false alarm.
            if name == "email" and (
                match.group(0).lower().endswith("@users.noreply.github.com")
                or _is_documentation_email(match.group(0))
            ):
                continue
            if (
                name == "absolute-home"
                and match.group(0) in {"/home/" + "user", "/home/" + "user2"}
                and "when home is" in line
            ):
                # One already-committed comment used these canonical placeholders
                # while explaining sibling home prefixes.  Keep the exemption
                # tied to that explanatory phrasing; current source uses
                # /home/<user> instead and does not rely on it.
                continue
            if name == "credential-assignment":
                value = _credential_value(match)
                if _is_code_expression(value) or value in PLACEHOLDER_VALUES:
                    continue
            hits.append(f"{where}:{lineno}: {name}: {_mask(match.group(0))}")
    return hits


def scan_files(refs: list[str] | None = None) -> list[str]:
    if refs is None:
        raw = subprocess.check_output(["git", "ls-files", "-z"])
        refs = [p.decode() for p in raw.split(b"\0") if p]
    hits: list[str] = []
    for ref in refs:
        path = Path(ref)
        if not path.is_file():
            continue
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        hits.extend(scan_text(text, ref))
    return hits


def scan_identities() -> list[str]:
    """Flag author/committer emails that are not GitHub noreply addresses.

    ``git log -p --format=`` drops commit headers, so a real name or work email
    in the author line would otherwise never be reported by :func:`scan_history`.
    """
    raw = subprocess.check_output(
        ["git", "log", "--all", "--format=%H%x00%an%x00%ae%x00%cn%x00%ce"],
        text=True,
        errors="replace",
    )
    hits: list[str] = []
    seen: set[tuple[str, str]] = set()
    for line in raw.splitlines():
        parts = line.split("\0")
        if len(parts) != 5:
            continue
        sha, _name, author, _cname, committer = parts
        for role, email in (("author", author), ("committer", committer)):
            if email.lower().endswith("@users.noreply.github.com"):
                continue
            if (role, email) in seen:
                continue
            seen.add((role, email))
            hits.append(f"git-identity {sha[:7]} {role}: {_mask(email)}")
    # Annotated tags carry their own tagger header.  ``git log`` never shows
    # it, yet ``git push --tags`` publishes it verbatim.
    tags = subprocess.check_output(
        ["git", "for-each-ref", "refs/tags", "--format=%(refname:short)%00%(taggeremail)"],
        text=True,
        errors="replace",
    )
    for line in tags.splitlines():
        parts = line.split("\0")
        if len(parts) != 2:
            continue
        tag, raw_email = parts
        email = raw_email.strip().strip("<>")
        if not email or email.lower().endswith("@users.noreply.github.com"):
            continue
        hits.append(f"git-identity {tag} tagger: {_mask(email)}")
    return hits


def scan_history() -> list[str]:
    diff = subprocess.check_output(
        ["git", "log", "-p", "--all", "--no-ext-diff", "--format="],
        text=True,
        errors="replace",
    )
    hits: list[str] = []
    for line in diff.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            hits.extend(scan_text(line[1:], "git-history"))
    return hits


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true", help="also scan added lines in git history")
    parser.add_argument("--all", action="store_true", help="scan all files, not only tracked files")
    args = parser.parse_args()

    if args.all:
        refs = [str(p) for p in Path(".").rglob("*") if p.is_file() and ".git" not in p.parts]
        hits = scan_files(refs)
    else:
        hits = scan_files()
    if args.history:
        hits += scan_history()
        hits += scan_identities()

    for hit in hits:
        print(hit)
    print(f"{len(hits)} potential secret(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
