"""Render local-agent integration instructions for the ai-rulec control plane.

The integration layer is deliberately small: ai-rulec does not try to edit a
harness's existing memory files or guess whether a directory is trusted. It
renders a harness-shaped instruction document, either to stdout or to an
explicit output path. Installing that file remains a user decision.
"""
from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import Any

TARGETS = ("claude-code", "codex", "gemini-cli", "generic")
_SKILL_TARGETS = {"claude-code", "codex"}


class IntegrationError(ValueError):
    """User-facing integration rendering or writing failure."""


def default_filename(target: str) -> str:
    """Default filename when ``--output`` names a directory."""
    if target in _SKILL_TARGETS:
        return "SKILL.md"
    if target == "gemini-cli":
        return "AI-RULEC-GEMINI.md"
    return "AI-RULEC.md"


def _validate_target(target: str) -> str:
    normalized = (target or "").strip().lower()
    if normalized not in TARGETS:
        raise IntegrationError(
            f"unknown agent target {target!r}; expected one of: {', '.join(TARGETS)}"
        )
    return normalized


def _frontmatter(target: str) -> str:
    if target not in _SKILL_TARGETS:
        return ""
    description = (
        "Use ai-rulec's redacted agent-context and narrow agent-plan boundary "
        "when inspecting, diagnosing, or changing ai-rulec-managed local AI "
        "proxy/routing configuration. Use whenever network or proxy rules for "
        "Claude, Codex, Gemini, or other AI services need controlled, verified, "
        "rollback-capable changes."
    )
    # Deliberately no allowed-tools pre-approval: even read-only context may
    # expose local traffic metadata, and --yes mutations must remain behind the
    # harness's normal permission prompt plus explicit user approval.
    return (
        "---\n"
        "name: ai-rulec\n"
        f"description: {description}\n"
        "---\n\n"
    )


_CORE_INSTRUCTIONS = """# ai-rulec control plane

Use `ai-rulec` as the control plane for inspecting or changing ai-rulec-managed
AI service routing. Do not treat mihomo/Clash profile files, provider files,
subscriptions, backups, or ai-rulec state as files to edit directly.

## Required workflow

1. Read the redacted control-plane context first:

   ```bash
   ai-rulec agent-context --latest
   ```

   Add `--refresh-health` only when fresh network health evidence is necessary;
   it actively probes configured endpoints. Do not use
   `--include-learned-domains` unless the user explicitly agrees to expose
   learned traffic metadata to you.

   Use `runtime.trends` as long-term memory: repeated regression
   canaries, current status streaks, rollback outcomes, source attribution, and
   limited-evidence events are facts from prior verified applies. If a deeper
   view is needed, run the read-only `ai-rulec runtime-trends --json` command
   instead of reading `runtime-history.jsonl` directly. Use
   `build.coverage_diff` as compact catalog-change memory: it reports service
   additions/removals and per-service coverage-count changes without domain values. Do not
   read the full `coverage-diff.json` artifact directly unless the user
   explicitly agrees to expose detailed catalog-change data; removed entries
   can include hosts originally learned from local traffic.
   `build.coverage.curation_conflicts` is count-only evidence of deterministic
   catalog bugs (duplicate curated hosts, shared-apex overclaims, alias
   collisions). Report the counts to the user and point them at
   `coverage.json` `conflicts.curation` for the values; do not paste host
   values into chat unless the user asks, since adopted hosts can be
   traffic-derived. `build.coverage.sources` is public upstream metadata you
   may quote freely: a source with `empty: true` means its fetch failed or
   its files went empty — report that fact; high `unrouted_domains` is a
   broad source's inherent shape, not a problem.

2. If the user only asked for diagnosis, explain the relevant fields from the
   context. Do not invent missing state, node names, or secret material.

3. If a change is needed, write exactly one schema-v1 plan JSON file. Example:

   ```json
   {
     "schema_version": 1,
     "kind": "ai-rulec-plan",
     "summary": "pin openai to the manual stable exit",
     "actions": [
       {
         "type": "apply",
         "mapping": {
           "openai": "手动选择"
         }
       }
     ]
   }
   ```

   Choose service names and egress groups only from the current context. Never
   write a concrete subscription proxy node into a plan; use an existing
   client-maintained `select` group. Use `DIRECT` only when the affected
   service explicitly permits it through `egress_policy.direct`; respect each
   service's `egress_policy` and any `egress_policy_violation` warning.

4. Validate the exact plan file:

   ```bash
   ai-rulec agent-plan validate plan.json --latest
   ```

   Validation errors mean the plan is invalid. Rewrite the plan; never bypass
   validation by editing files or running ad-hoc network commands.

5. Run the non-mutating execution preview:

   ```bash
   ai-rulec agent-plan execute plan.json --latest --dry-run
   ```

   Show the user the plan summary, action, validation warnings, and expected
   effect. A dry-run is the default execution mode even if `--dry-run` is
   omitted.

6. Only after the user explicitly approves that exact plan and mutation, run:

   ```bash
   ai-rulec agent-plan execute plan.json --latest --yes
   ```

   Real execution is intentionally narrow: backup, mihomo validation, atomic
   profile write, core reload, verified runtime checks, and automatic rollback
   on regression. If it exits nonzero after rollback, report that the plan was
   rejected by evidence; do not retry by weakening verification.

   After a real mutation, reread `agent-context --latest` when explaining the
   result. Compare the new event with `runtime.trends` instead of
   treating one successful check as proof of long-term stability.

7. For cache repair or rollback, use the corresponding narrow plan action:

   ```json
   {"type": "doctor", "fix": true}
   ```

   ```json
   {"type": "rollback", "restore_rules": true}
   ```

   A rollback plan never names a backup path. ai-rulec chooses the latest
   ai-rulec-created backup for the target profile.

8. To close the learned-domain loop, use only the narrow adoption action:

   ```json
   {
     "type": "adopt-learned",
     "service": "openai",
     "domains": ["exact.observed-host.example"]
   }
   ```

   Every domain must be the exact lowercase host currently present in the
   learner candidates and attributed to the same service. Never invent a
   domain, widen to an apex, adopt a shared infrastructure apex, or edit
   services.yaml/catalog files manually. Real execution writes the build-local
   adoption overlay, rebuilds from the recorded build inputs, then performs
   the same backup + verified apply + automatic rollback chain. The re-apply
   may create or migrate missing generated groups using the profile's inferred
   egress; validation discloses that side effect and rejects an automatic-switch
   inference forbidden by the affected services' egress_policy. If evidence
   fails, ai-rulec also rolls the adoption overlay back.

## Hard boundaries

- Never directly edit profile, provider, subscription, backup, watch state,
  services.yaml/catalog files, or adoption overlay files as a substitute for
  `agent-plan`.
- Never execute self-written shell, Python, AppleScript, or proxy-client
  commands to change routing around ai-rulec's validation boundary.
- Never ask for, print, or transmit controller secrets, subscription URLs,
  proxy node names, node server addresses, full process paths, or learned
  traffic metadata beyond what the redacted context exposes.
- Never treat a successful Claude/OpenAI/Gemini page load as proof that the
  rest of the network still works; rely on verified runtime evidence.
- Never disable verified runtime or automatic rollback inside an agent plan.
- If `ai-rulec` is unavailable, no profile is discovered, or validation fails,
  stop and report the limitation instead of bypassing the control plane.

## Interpretation rules

- `agent-context` is a redacted local control-plane view, not a sandbox and not
  a complete network audit.
- `auto_switch_risk` is a fact about the current egress; whether it is a
  violation depends on the service's `egress_policy.stability`. A primary
  DIRECT hop is governed separately by `egress_policy.direct`.
- `build.coverage_diff` alerts are deterministic facts about consecutive build
  artifacts, not proof of why upstream or local catalog inputs changed.
- `required` services must not use `url-test`, `fallback`, or `load-balance`
  groups. `preferred` services may produce warnings. `optional` services may
  deliberately use automatic switching. `direct: forbid` is the conservative
  default; only `warn` or `allow` services may use DIRECT in a plan.
- Existing preserved manual selections should not be overwritten unless the
  user asked for that specific service mapping.
- A valid plan is not proof that the whole profile is risk-free; read preserved
  warnings and runtime history before claiming success.

---

Generated by `ai-rulec agent-init`. Regenerate this file after upgrading
ai-rulec so the workflow and safety boundaries stay current.
"""


def render_instructions(target: str) -> str:
    """Render the instruction document for one harness target."""
    normalized = _validate_target(target)
    body = _CORE_INSTRUCTIONS
    if normalized in _SKILL_TARGETS:
        return _frontmatter(normalized) + body
    if normalized == "gemini-cli":
        return (
            "<!-- ai-rulec integration fragment: copy into GEMINI.md or keep as a project context file -->\n\n"
            + body
        )
    return body


def resolve_output_path(target: str, output: str | os.PathLike[str]) -> Path:
    """Resolve an explicit output file, expanding directories to default names."""
    normalized = _validate_target(target)
    path = Path(output).expanduser()
    try:
        is_dir = path.is_dir()
    except OSError:
        is_dir = False
    if is_dir or str(output).endswith((os.sep, "/")):
        return path / default_filename(normalized)
    return path


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(temp, path)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp)


def write_instructions(
    target: str,
    output: str | os.PathLike[str],
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Write instructions to an explicit file path and return a small report."""
    normalized = _validate_target(target)
    path = resolve_output_path(normalized, output)
    existed = path.exists()
    if existed and not force:
        raise IntegrationError(f"{path}: already exists; pass --force to overwrite")
    text = render_instructions(normalized)
    try:
        _write_atomic(path, text)
    except OSError as exc:
        raise IntegrationError(f"cannot write {path}: {exc}") from exc
    return {
        "ok": True,
        "target": normalized,
        "path": str(path),
        "filename": path.name,
        "bytes": len(text.encode("utf-8")),
        "overwritten": existed,
        "hint": install_hint(normalized, path),
    }


def install_hint(target: str, path: str | os.PathLike[str]) -> str:
    """Short post-write hint; deliberately factual rather than auto-installing."""
    normalized = _validate_target(target)
    filename = Path(path).name
    if normalized == "claude-code":
        return (
            "Claude Code skill written. For a user-level install, place it at "
            "~/.claude/skills/ai-rulec/SKILL.md; for a project install, use "
            ".claude/skills/ai-rulec/SKILL.md."
        )
    if normalized == "codex":
        return (
            "Codex skill written. For a user-level install, place it at "
            "~/.codex/skills/ai-rulec/SKILL.md."
        )
    if normalized == "gemini-cli":
        return (
            f"Gemini CLI context fragment written as {filename}. Merge it into "
            "GEMINI.md in the project or ~/.gemini/GEMINI.md; ai-rulec does not "
            "overwrite existing Gemini memory files."
        )
    return "Generic ai-rulec agent instructions written."
