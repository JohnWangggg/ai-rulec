from __future__ import annotations

import json
import unittest
import urllib.error
from unittest import mock

from ai_rulec import consistency

TRACE = "fl=1\nh={host}\nip={ip}\nts=1\n"


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self.status = status
        self._body = body

    def geturl(self) -> str:
        return "http://example.test/"

    def read(self, size: int = -1) -> bytes:
        return self._body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class RouterOpener:
    """Answers according to (substring -> body/exception) routing rules."""

    def __init__(self, routes: list[tuple[str, object]]) -> None:
        self.routes = routes
        self.urls: list[str] = []

    def open(self, request: object, timeout: float | None = None) -> FakeResponse:
        url = request.full_url if hasattr(request, "full_url") else str(request)
        self.urls.append(url)
        for needle, outcome in self.routes:
            if needle in url:
                if isinstance(outcome, BaseException):
                    raise outcome
                return FakeResponse(str(outcome).encode("utf-8"))
        raise urllib.error.URLError("no route")


def trace_body(host: str, ip: str) -> str:
    return TRACE.format(host=host, ip=ip)


def geo(country: str, offset: int = -28800, tz: str = "America/Los_Angeles") -> str:
    return json.dumps(
        {
            "status": "success",
            "country": country,
            "countryCode": country,
            "timezone": tz,
            "offset": offset,
            "query": "x",
        }
    )


SERVICES = {
    "alpha": {"known_domains": ["a.example.com", "b.example.com"]},
    "beta": {"known_domains": ["c.example.com", "d.example.com"]},
}


def baseline(ip: str = "1.2.3.4", country: str = "US", offset: int = -28800) -> dict:
    return {
        "status": "ok",
        "ip": ip,
        "geo": {
            "status": "success",
            "country": country,
            "countryCode": country,
            "timezone": "America/Los_Angeles",
            "offset": offset,
            "query": ip,
        },
        "error": None,
    }


def patch_opener(routes: list[tuple[str, object]]):
    opener = RouterOpener(routes)
    return mock.patch.object(consistency, "_opener", lambda proxy_url: opener), opener


class ExitConsistencyTests(unittest.TestCase):
    def run_exit(self, routes, bl=None):
        patcher, opener = patch_opener(routes)
        with patcher:
            result = consistency.check_exit_consistency(
                SERVICES, bl if bl is not None else baseline(), proxy_url=None, timeout=1
            )
        return result

    def test_all_consistent_passes(self) -> None:
        routes = [
            ("cdn-cgi/trace", None),  # placeholder replaced below
        ]
        routes = [
            ("a.example.com", trace_body("a.example.com", "1.2.3.4")),
            ("b.example.com", trace_body("b.example.com", "1.2.3.4")),
            ("c.example.com", trace_body("c.example.com", "1.2.3.4")),
            ("d.example.com", trace_body("d.example.com", "1.2.3.4")),
            ("ip-api.com", geo("US")),
        ]
        result = self.run_exit(routes)
        self.assertEqual(result["status"], "ok")
        for item in result["services"]:
            self.assertEqual(item["status"], "ok", item)

    def test_divergent_domain_detected(self) -> None:
        routes = [
            ("a.example.com", trace_body("a.example.com", "1.2.3.4")),
            ("b.example.com", trace_body("b.example.com", "9.9.9.9")),
            ("c.example.com", trace_body("c.example.com", "1.2.3.4")),
            ("d.example.com", trace_body("d.example.com", "1.2.3.4")),
            ("ip-api.com", geo("US")),
        ]
        result = self.run_exit(routes)
        self.assertEqual(result["status"], "fail")
        alpha = next(i for i in result["services"] if i["service"] == "alpha")
        self.assertEqual(alpha["status"], "fail")
        self.assertIn("b.example.com", alpha["reason"])
        beta = next(i for i in result["services"] if i["service"] == "beta")
        self.assertEqual(beta["status"], "ok")

    def test_exit_differs_from_baseline_fails(self) -> None:
        routes = [
            ("a.example.com", trace_body("a.example.com", "5.5.5.5")),
            ("b.example.com", trace_body("b.example.com", "5.5.5.5")),
            ("c.example.com", trace_body("c.example.com", "5.5.5.5")),
            ("d.example.com", trace_body("d.example.com", "5.5.5.5")),
            ("ip-api.com", geo("US")),
        ]
        result = self.run_exit(routes)
        self.assertEqual(result["status"], "fail")
        self.assertIn("baseline", result["services"][0]["reason"])

    def test_non_cloudflare_domain_skipped(self) -> None:
        routes = [
            ("a.example.com", trace_body("a.example.com", "1.2.3.4")),
            ("b.example.com", "<html>404</html>"),
            ("c.example.com", urllib.error.URLError("timed out")),
            ("d.example.com", trace_body("d.example.com", "1.2.3.4")),
            ("ip-api.com", geo("US")),
        ]
        result = self.run_exit(routes)
        alpha = next(i for i in result["services"] if i["service"] == "alpha")
        self.assertEqual(alpha["skipped"], ["b.example.com"])
        beta = next(i for i in result["services"] if i["service"] == "beta")
        self.assertEqual(beta["unreachable"], ["c.example.com"])
        self.assertEqual(result["status"], "ok")

    def test_no_trace_answers_is_unknown_not_error(self) -> None:
        routes = [("cdn-cgi/trace", urllib.error.URLError("timed out"))]
        result = self.run_exit(routes)
        self.assertEqual(result["status"], "unknown")
        for item in result["services"]:
            self.assertEqual(item["status"], "unknown")


class Ipv6Tests(unittest.TestCase):
    def run_ipv6(self, routes, bl=None):
        patcher, _ = patch_opener(routes)
        with patcher:
            return consistency.check_ipv6(
                bl if bl is not None else baseline(), proxy_url=None, timeout=1
            )

    def test_ipv6_unreachable_is_not_a_leak(self) -> None:
        routes = [("api6.ipify.org", urllib.error.URLError("no route to host"))]
        result = self.run_ipv6(routes)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["leak"])
        self.assertIn("unreachable", result["note"])

    def test_ipv6_in_other_country_is_a_leak(self) -> None:
        def geo_for(ip_country):
            return geo(ip_country)

        routes = [
            ("api6.ipify.org", "2001:db8::1"),
            ("2001:db8::1", geo("CN")),
            ("1.2.3.4", geo("US")),
        ]
        result = self.run_ipv6(routes)
        self.assertEqual(result["status"], "fail")
        self.assertTrue(result["leak"])
        self.assertEqual(result["ipv6_country"], "CN")

    def test_ipv6_same_country_passes(self) -> None:
        routes = [
            ("api6.ipify.org", "2001:db8::1"),
            ("2001:db8::1", geo("US")),
        ]
        result = self.run_ipv6(routes)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["leak"])


class DnsTests(unittest.TestCase):
    def run_dns(self, routes, bl=None):
        patcher, _ = patch_opener(routes)
        with patcher:
            return consistency.check_dns(
                bl if bl is not None else baseline(), proxy_url=None, timeout=1
            )

    def edns(self, ip: str) -> str:
        return json.dumps({"dns": {"geo": "somewhere", "ip": ip}})

    def test_cross_country_resolver_warns(self) -> None:
        routes = [
            ("edns.ip-api.com", self.edns("8.8.8.8")),
            ("ip-api.com/json/8.8.8.8", geo("CN")),
        ]
        result = self.run_dns(routes)
        self.assertEqual(result["status"], "warning")
        self.assertTrue(result["leak"])
        self.assertEqual(result["resolver_country"], "CN")

    def test_same_country_passes(self) -> None:
        routes = [
            ("edns.ip-api.com", self.edns("8.8.8.8")),
            ("ip-api.com/json/8.8.8.8", geo("US")),
        ]
        result = self.run_dns(routes)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["leak"])

    def test_endpoint_failure_degrades_unknown(self) -> None:
        routes = [("edns.ip-api.com", urllib.error.URLError("timed out"))]
        result = self.run_dns(routes)
        self.assertEqual(result["status"], "unknown")


class TimezoneTests(unittest.TestCase):
    def test_mismatch_is_warning_not_fail(self) -> None:
        result = consistency.check_timezone(baseline(offset=-28800))
        # The test host's own offset decides the match; either way the status
        # must never be a failure for a hint-level check.
        self.assertIn(result["status"], {"ok", "warning"})
        self.assertNotEqual(result["status"], "fail")

    def test_missing_geo_is_unknown(self) -> None:
        result = consistency.check_timezone({"geo": None, "ip": None})
        self.assertEqual(result["status"], "unknown")


class DomainSelectionTests(unittest.TestCase):
    def test_distinct_apexes_preferred(self) -> None:
        domains = [
            "api.example.com",
            "cdn.example.com",
            "other.org",
            "third.net",
            "www.example.com",
        ]
        picked = consistency.select_trace_domains(domains, cap=3)
        # The three distinct apexes win over the third example.com alias,
        # even though www.example.com is not the one that gets dropped.
        self.assertEqual(picked, ["api.example.com", "other.org", "third.net"])

    def test_cap_limits_count_and_keeps_order(self) -> None:
        domains = ["a.com", "b.com", "c.com", "d.com", "e.com"]
        self.assertEqual(consistency.select_trace_domains(domains, cap=3), ["a.com", "b.com", "c.com"])

    def test_duplicate_apexes_fill_remaining_slots(self) -> None:
        domains = ["api.example.com", "cdn.example.com", "other.org"]
        picked = consistency.select_trace_domains(domains, cap=2)
        self.assertEqual(picked, ["api.example.com", "other.org"])

    def test_probe_fanout_respects_cap(self) -> None:
        services = {
            "wide": {"known_domains": [f"d{i}.example.com" for i in range(10)]},
        }
        routes = [("cdn-cgi/trace", trace_body("x", "1.2.3.4")), ("ip-api.com", geo("US"))]
        patcher, opener = patch_opener(routes)
        with patcher:
            consistency.probe_traces(services, proxy_url=None, timeout=1)
        probed = [u for u in opener.urls if "cdn-cgi" in u]
        self.assertEqual(len(probed), consistency.MAX_TRACE_DOMAINS)
        self.assertLessEqual(consistency.MAX_TRACE_DOMAINS, 4)


class FetchTimeoutCapTests(unittest.TestCase):
    def test_timeout_is_capped(self) -> None:
        routes = [("", "body")]
        patcher, opener = patch_opener(routes)
        seen: list[float | None] = []
        original_open = opener.open

        def recording_open(request, timeout=None):
            seen.append(timeout)
            return original_open(request, timeout)

        opener.open = recording_open
        with patcher:
            consistency._fetch("http://example.test/", None, timeout=10.0)
        self.assertEqual(seen, [consistency.FETCH_TIMEOUT_CAP])

    def test_shorter_timeout_is_honoured(self) -> None:
        routes = [("", "body")]
        patcher, opener = patch_opener(routes)
        seen: list[float | None] = []
        original_open = opener.open

        def recording_open(request, timeout=None):
            seen.append(timeout)
            return original_open(request, timeout)

        opener.open = recording_open
        with patcher:
            consistency._fetch("http://example.test/", None, timeout=0.5)
        self.assertEqual(seen, [0.5])


class AuditTests(unittest.TestCase):
    def routes(self) -> list[tuple[str, object]]:
        return [
            ("api6.ipify.org", urllib.error.URLError("no route")),
            ("api.ipify.org", "1.2.3.4"),
            ("edns.ip-api.com", json.dumps({"dns": {"geo": "x", "ip": "8.8.8.8"}})),
            ("a.example.com", trace_body("a.example.com", "1.2.3.4")),
            ("b.example.com", trace_body("b.example.com", "1.2.3.4")),
            ("c.example.com", trace_body("c.example.com", "1.2.3.4")),
            ("d.example.com", trace_body("d.example.com", "1.2.3.4")),
            ("ip-api.com", geo("US")),
        ]

    def test_audit_json_structure(self) -> None:
        patcher, _ = patch_opener(self.routes())
        with patcher:
            report = consistency.audit_consistency(SERVICES, proxy_url=None, timeout=1)
        for key in ("ok", "proxy", "checks_requested", "baseline", "checks", "summary", "checked_at"):
            self.assertIn(key, report)
        self.assertEqual(set(report["checks"]), {"exit", "ipv6", "dns", "timezone"})
        summary = report["summary"]
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["fail"], 0)
        self.assertTrue(report["ok"])
        json.dumps(report)  # must be JSON-serialisable

    def test_check_selection(self) -> None:
        patcher, _ = patch_opener(self.routes())
        with patcher:
            report = consistency.audit_consistency(
                SERVICES, proxy_url=None, timeout=1, checks=["ipv6"]
            )
        self.assertEqual(set(report["checks"]), {"ipv6"})

    def test_unknown_check_name_rejected(self) -> None:
        with self.assertRaises(ValueError):
            consistency.audit_consistency(SERVICES, checks=["bogus"])

    def test_full_baseline_failure_degrades(self) -> None:
        routes = [("", urllib.error.URLError("timed out"))]
        patcher, _ = patch_opener(routes)
        with patcher:
            report = consistency.audit_consistency(SERVICES, proxy_url=None, timeout=1)
        self.assertEqual(report["baseline"]["status"], "unknown")
        # Nothing may raise; unreachable endpoints become unknown, not errors.
        self.assertIn(report["checks"]["dns"]["status"], {"unknown"})
        self.assertEqual(report["checks"]["timezone"]["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
