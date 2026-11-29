"""Cheap liveness probes for a service pack.

Two probe kinds are supported: one HTTPS request (status membership is what
counts, so a 403 from a Cloudflare-fronted API is still "reachable") and one
plain argv command (``git ls-remote`` and friends). Nothing here reads proxy
settings from the environment: egress is either direct or the exact URL that
was passed in.
"""

from __future__ import annotations

import os
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable

USER_AGENT = "ai-rulec-devprobe/0.1"
PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _opener(proxy_url: str | None) -> urllib.request.OpenerDirector:
    """Build an opener that never consults ``*_proxy`` environment variables.

    An explicit (possibly empty) ``ProxyHandler`` is what stops
    ``build_opener`` from installing its default environment-reading one.
    """
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else {}
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies))


def _classify(exc: BaseException) -> str:
    """Map an exception to the probe_http error_type vocabulary."""
    if isinstance(exc, urllib.error.URLError) and isinstance(
        exc.reason, BaseException
    ):
        exc = exc.reason
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(exc, socket.gaierror):
        return "dns"
    if isinstance(exc, ssl.SSLError):
        return "tls"
    return "network"


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.URLError) and isinstance(
        exc.reason, BaseException
    ):
        exc = exc.reason
    return str(exc) or exc.__class__.__name__


def probe_http(
    url: str,
    *,
    expect: Iterable[int] = (200,),
    proxy_url: str | None = None,
    timeout: float = 6.0,
) -> dict:
    """GET ``url`` and report whether the status is one of ``expect``."""
    expected = {int(code) for code in expect}
    result: dict[str, Any] = {
        "ok": False,
        "status": None,
        "latency_ms": 0,
        "error": None,
        "error_type": None,
    }
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"}
    )
    started = time.monotonic()
    try:
        response = _opener(proxy_url).open(request, timeout=timeout)
        try:
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            result["status"] = int(status) if status is not None else None
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
    except urllib.error.HTTPError as exc:
        # 4xx/5xx arrive as exceptions but still carry the real status code.
        result["status"] = int(exc.code)
        exc.close()
    except Exception as exc:  # noqa: BLE001 - classified, never re-raised
        result["latency_ms"] = _ms(started)
        result["error_type"] = _classify(exc)
        result["error"] = _error_text(exc)
        return result
    result["latency_ms"] = _ms(started)
    status = result["status"]
    if status is not None and status in expected:
        result["ok"] = True
    else:
        result["error_type"] = "http"
        result["error"] = f"unexpected status {status}"
    return result


def probe_command(
    argv: list[str],
    *,
    proxy_url: str | None = None,
    timeout: float = 10.0,
) -> dict:
    """Run ``argv`` without a shell and report a zero exit as success."""
    result: dict[str, Any] = {
        "ok": False,
        "returncode": None,
        "stdout": "",
        "stderr": "",
        "latency_ms": 0,
        "error": None,
        "error_type": None,
    }
    env = None
    if proxy_url:
        env = dict(os.environ)
        for key in PROXY_ENV_KEYS:
            env[key] = proxy_url
    started = time.monotonic()
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        result["latency_ms"] = _ms(started)
        result["error_type"] = "timeout"
        result["error"] = f"timed out after {timeout:g}s"
        result["stdout"] = _as_text(exc.stdout)
        result["stderr"] = _as_text(exc.stderr)
        return result
    except FileNotFoundError as exc:
        result["latency_ms"] = _ms(started)
        result["error_type"] = "notfound"
        result["error"] = str(exc)
        return result
    except OSError as exc:
        result["latency_ms"] = _ms(started)
        result["error_type"] = "network"
        result["error"] = _error_text(exc)
        return result
    result["latency_ms"] = _ms(started)
    result["returncode"] = completed.returncode
    result["stdout"] = completed.stdout or ""
    result["stderr"] = completed.stderr or ""
    if completed.returncode == 0:
        result["ok"] = True
    else:
        result["error_type"] = "command"
        result["error"] = f"exit {completed.returncode}"
    return result


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _probe_label(probe: dict, index: int) -> str:
    name = probe.get("name")
    if name:
        return str(name)
    if probe.get("type") == "http":
        return str(probe.get("url") or f"probe[{index}]")
    command = probe.get("command")
    if isinstance(command, (list, tuple)) and command:
        return " ".join(str(part) for part in command)
    return f"probe[{index}]"


def _run_probe(probe: dict, *, proxy_url: str | None, timeout: float) -> dict:
    kind = probe.get("type")
    probe_timeout = float(probe.get("timeout", timeout))
    if kind == "http":
        outcome = probe_http(
            str(probe.get("url", "")),
            expect=probe.get("expect", (200,)),
            proxy_url=proxy_url,
            timeout=probe_timeout,
        )
    elif kind == "command":
        outcome = probe_command(
            list(probe.get("command") or []),
            proxy_url=proxy_url,
            timeout=probe_timeout,
        )
    else:
        outcome = {
            "ok": False,
            "latency_ms": 0,
            "error": f"unknown probe type {kind!r}",
            "error_type": "config",
        }
    return {"type": kind, **outcome}


def probe_service(
    name: str,
    cfg: dict,
    *,
    proxy_url: str | None = None,
    timeout: float = 6.0,
) -> dict:
    """Run every probe of one service and aggregate by requirement level."""
    probes = cfg.get("probes") or []
    checks: list[dict] = []
    required_failed: list[str] = []
    optional_failed: list[str] = []
    for index, probe in enumerate(probes):
        if not isinstance(probe, dict):
            probe = {"type": None}
        required = bool(probe.get("required", True))
        check = {
            "name": _probe_label(probe, index),
            "required": required,
            **_run_probe(probe, proxy_url=proxy_url, timeout=timeout),
        }
        checks.append(check)
        if not check["ok"]:
            (required_failed if required else optional_failed).append(check["name"])

    if not checks:
        status = "skipped"
    elif required_failed:
        status = "down"
    elif optional_failed:
        status = "degraded"
    else:
        status = "ok"
    return {
        "name": name,
        "display_name": cfg.get("display_name") or name,
        "status": status,
        "ok": status != "down",
        "required_failed": required_failed,
        "optional_failed": optional_failed,
        "checks": checks,
    }


def probe_all(
    services: dict,
    names: list[str] | None = None,
    *,
    proxy_url: str | None = None,
    timeout: float = 6.0,
    workers: int = 6,
) -> dict:
    """Probe several services concurrently; a single drift is a failure."""
    selected = sorted(names if names is not None else services.keys())
    selected = [name for name in selected if name in services]
    results: dict[str, dict] = {}
    if selected:
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futures = {
                name: pool.submit(
                    probe_service,
                    name,
                    services[name],
                    proxy_url=proxy_url,
                    timeout=timeout,
                )
                for name in selected
            }
            for name in selected:
                results[name] = futures[name].result()

    summary = {"total": len(results), "ok": 0, "degraded": 0, "down": 0, "skipped": 0}
    for result in results.values():
        status = result["status"]
        if status in summary:
            summary[status] += 1
    return {
        "proxy": proxy_url,
        "timeout": timeout,
        "services": results,
        "summary": summary,
        "ok": summary["down"] == 0,
    }
