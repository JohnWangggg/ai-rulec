from __future__ import annotations

import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from ai_rulec import cli
from ai_rulec.runtime_trends import (
    compute_trends,
    load_trends,
    read_verified_apply_events,
    render_text,
)


def event(
    checked_at: str,
    status: str,
    *,
    regressions: list[dict] | None = None,
    improvements: list[dict] | None = None,
    changed: list[dict] | None = None,
    limitations: list[str] | None = None,
    rollback: dict | None = None,
    source: str | None = None,
) -> dict:
    result = {
        "type": "verified-apply",
        "checked_at": checked_at,
        "status": status,
        "regressions": regressions or [],
        "improvements": improvements or [],
        "changed": changed or [],
    }
    if limitations:
        result["limitations"] = limitations
    if rollback:
        result["auto_rollback"] = rollback
    if source:
        result["source"] = source
    return result


class RuntimeTrendsComputeTests(unittest.TestCase):
    def test_missing_history_is_empty_but_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trends = load_trends(Path(tmp) / "runtime-history.jsonl")
            self.assertFalse(trends["exists"])
            self.assertEqual(trends["window"]["events"], 0)
            self.assertEqual(trends["alerts"], ["no verified apply events recorded"])
            self.assertIsNone(trends["error"])

    def test_computes_status_streak_repeated_canaries_rollback_and_sources(self) -> None:
        events = [
            event(
                "2026-02-01T10:00:00+08:00",
                "fail",
                regressions=[{"id": "generate204"}],
                rollback={"ok": True},
                source="agent-plan",
            ),
            event(
                "2026-02-01T09:00:00+08:00",
                "fail",
                regressions=[{"id": "generate204"}, {"id": "domestic-web"}],
                improvements=[{"id": "ai-trace"}],
                changed=[{"id": "overseas-web"}],
                rollback={"ok": False},
                source="agent-plan",
            ),
            event("2026-02-01T08:00:00+08:00", "warning", limitations=["core was not reloaded"]),
            event("2026-02-01T07:00:00+08:00", "ok"),
        ]
        trends = compute_trends(events, path="runtime-history.jsonl", requested_limit=20)
        self.assertEqual(trends["kind"], "ai-rulec-runtime-trends")
        self.assertEqual(trends["status_counts"], {"fail": 2, "ok": 1, "warning": 1})
        self.assertEqual(trends["current_streak"], {"status": "fail", "events": 2})
        self.assertEqual(trends["regressions"]["events"], 2)
        self.assertEqual(trends["regressions"]["total"], 3)
        self.assertEqual(trends["regressions"]["by_check"], {"domestic-web": 1, "generate204": 2})
        self.assertEqual(trends["regressions"]["repeated"], [{"id": "generate204", "count": 2}])
        self.assertEqual(trends["improvements"]["total"], 1)
        self.assertEqual(trends["changed"]["total"], 1)
        self.assertEqual(trends["limitations"], {"events": 1})
        self.assertEqual(trends["auto_rollback"], {"attempted": 2, "restored": 1, "failed": 1})
        self.assertEqual(trends["sources"], {"agent-plan": 2, "manual": 2})
        alerts = "\n".join(trends["alerts"])
        self.assertIn("latest verified apply ended", alerts)
        self.assertIn("generate204×2", alerts)
        self.assertIn("auto-rollback failed", alerts)
        self.assertIn("half or more", alerts)

    def test_limited_evidence_majority_is_an_alert(self) -> None:
        events = [
            event("2026-02-01T10:00:00+08:00", "warning", limitations=["core was not reloaded"]),
            event("2026-02-01T09:00:00+08:00", "warning", limitations=["core was not reloaded"]),
            event("2026-02-01T08:00:00+08:00", "ok"),
            event("2026-02-01T07:00:00+08:00", "ok"),
        ]
        trends = compute_trends(events)
        self.assertEqual(trends["limitations"], {"events": 2})
        self.assertIn("half or more of the analyzed verified applies have limited evidence", trends["alerts"])

    def test_render_text_is_compact_and_deterministic(self) -> None:
        events = [
            event("2026-02-01T10:00:00+08:00", "fail", regressions=[{"id": "generate204"}]),
            event("2026-02-01T09:00:00+08:00", "fail", regressions=[{"id": "generate204"}]),
        ]
        text = render_text(compute_trends(events))
        self.assertIn("runtime trends: 2 event(s)", text)
        self.assertIn("current streak: fail × 2", text)
        self.assertIn("generate204×2", text)
        self.assertIn("alerts:", text)


class RuntimeTrendsReadTests(unittest.TestCase):
    def test_reads_newest_first_ignores_other_events_and_enforces_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runtime-history.jsonl"
            rows = [
                event("2026-02-01T07:00:00+08:00", "ok"),
                {"type": "agent-plan", "checked_at": "2026-02-01T07:30:00+08:00"},
                event("2026-02-01T08:00:00+08:00", "warning"),
                event("2026-02-01T09:00:00+08:00", "fail"),
            ]
            path.write_text(
                "".join(json.dumps(row) + "\n" for row in rows) + "not-json\n",
                encoding="utf-8",
            )
            events = read_verified_apply_events(path, limit=2)
            self.assertEqual([item["status"] for item in events], ["fail", "warning"])
            trends = load_trends(path, limit=2)
            self.assertEqual(trends["window"]["events"], 2)
            self.assertEqual(trends["window"]["requested"], 2)

    def test_limit_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runtime-history.jsonl"
            path.write_text(json.dumps(event("2026-02-01T07:00:00+08:00", "ok")) + "\n", encoding="utf-8")
            trends = load_trends(path, limit=9999)
            self.assertEqual(trends["window"]["requested"], 200)


class RuntimeTrendsCliTests(unittest.TestCase):
    def test_cli_limit_type_enforces_the_documented_bounds(self) -> None:
        self.assertEqual(cli._runtime_trends_limit("20"), 20)
        for invalid in ("0", "201", "x"):
            with self.assertRaises(argparse.ArgumentTypeError):
                cli._runtime_trends_limit(invalid)

    def run_cli(self, argv: list[str]) -> tuple[int, str]:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = cli.main(argv)
        return rc, stdout.getvalue()

    def test_json_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = root / "mihomo-meta.yaml"
            meta.write_text("rules: []\n", encoding="utf-8")
            history = root / "runtime-history.jsonl"
            history.write_text(
                json.dumps(event("2026-02-01T10:00:00+08:00", "ok")) + "\n",
                encoding="utf-8",
            )
            rc, output = self.run_cli(["runtime-trends", "--meta", str(meta), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(output)
            self.assertEqual(payload["kind"], "ai-rulec-runtime-trends")
            self.assertEqual(payload["status_counts"], {"ok": 1})
            self.assertEqual(payload["latest"]["status"], "ok")

    def test_out_selects_the_build_history_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            history = root / "runtime-history.jsonl"
            history.write_text(
                json.dumps(event("2026-02-01T10:00:00+08:00", "warning")) + "\n",
                encoding="utf-8",
            )
            rc, output = self.run_cli(["runtime-trends", "--out", str(root), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(output)
            self.assertEqual(payload["status_counts"], {"warning": 1})

    def test_human_output_missing_history_is_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = Path(tmp) / "mihomo-meta.yaml"
            meta.write_text("rules: []\n", encoding="utf-8")
            rc, output = self.run_cli(["runtime-trends", "--meta", str(meta)])
            self.assertEqual(rc, 0)
            self.assertIn("no verified apply events", output)


if __name__ == "__main__":
    unittest.main()
