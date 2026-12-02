"""Local web console: the same actions as the CLI, without memorising flags.

Design constraints:

* Loopback only. A random token is required on every request, and cross-origin
  requests are rejected, so a random web page cannot drive the proxy.
* No external assets and no bundler: one HTML string, plain ``fetch``.
* Long actions (rebuild, apply) run through the CLI in a subprocess so the UI
  cannot drift from the command-line behaviour.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

from . import learn, paths
from .adopt import adopted_path_for_out, load_adoptions, merge_adopted_services
from .egress import load_egress_policies
from .profile import discover_profiles, pick_profile
from .runtime_check import HISTORY_FILE
from .runtime_trends import load_trends, read_verified_apply_events
from .status import profile_status

HEALTH_TTL = 60.0
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
ACTIONS = {
    "apply": ["apply", "--latest", "--verify-runtime", "--json"],
    "doctor": ["doctor", "--latest", "--fix", "--json"],
    "rollback": ["rollback", "--latest", "--json"],
    "rebuild": [
        "build",
        "--out",
        "__OUT__",
        "--formats",
        "all",
        "--asn-mode",
        "drop",
        "--probe",
        "--probe-proxy",
        "auto",
    ],
}

_state_lock = threading.Lock()
_action_lock = threading.Lock()
_health_cache: dict[str, object] = {"at": 0.0, "data": None}


def _latest_profile() -> str | None:
    picked = pick_profile(discover_profiles().get("profiles") or [])
    return str(picked["path"]) if picked else None


def _group_egress(profile_path: str) -> dict[str, list[str]]:
    try:
        data = yaml.safe_load(Path(profile_path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    out: dict[str, list[str]] = {}
    for group in data.get("proxy-groups") or []:
        name = group.get("name")
        if isinstance(name, str) and (name == "AI" or name.startswith("AI-")):
            out[name] = [str(item) for item in group.get("proxies") or []]
    return out


def _state() -> dict[str, object]:
    profile = _latest_profile()
    if profile is None:
        return {"ok": False, "error": "no profile discovered"}
    try:
        report = profile_status(
            profile,
            egress_policies=load_egress_policies(paths.resolve_meta(None)),
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return {"ok": False, "error": str(exc), "profile": profile}
    info = report.get("profile_info") or {}
    cache = report.get("cache") or {}
    return {
        "ok": report.get("ok"),
        "profile": report.get("profile"),
        "client": info.get("client"),
        "managed": info.get("managed"),
        "groups": info.get("proxy_groups"),
        "rules": info.get("rules"),
        "providers": info.get("providers"),
        "target": info.get("target_hint"),
        "port": report.get("port"),
        "port_open": report.get("port_open"),
        "cache": cache.get("summary"),
        "watch": report.get("watch"),
        "backups": report.get("backups") or {},
        "egress": _group_egress(profile),
        "warnings": report.get("warnings") or [],
        "errors": report.get("errors") or [],
    }


def _subprocess_env() -> dict[str, str]:
    """Environment for a child ``ai-rulec``: keep, never replace, PYTHONPATH."""
    env = dict(os.environ)
    package_parent = str(Path(__file__).resolve().parent.parent)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        package_parent + os.pathsep + existing if existing else package_parent
    )
    if "SOURCE_ROOT" not in env:
        for candidate in (Path.cwd(), Path(package_parent)):
            if (candidate / ".sources").is_dir():
                env["SOURCE_ROOT"] = str(candidate / ".sources")
                env.setdefault("AI_RULEC_PROJECT", str(candidate))
                break
    return env


def _health(force: bool = False) -> dict[str, object]:
    now = time.time()
    with _state_lock:
        cached = _health_cache.get("data")
        if not force and cached is not None and now - float(_health_cache["at"]) < HEALTH_TTL:
            return cached  # type: ignore[return-value]
    proc = subprocess.run(
        [sys.executable, "-m", "ai_rulec", "health", "--json"],
        capture_output=True,
        text=True,
        timeout=180,
        env=_subprocess_env(),
    )
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        data = {"ok": False, "error": (proc.stderr or proc.stdout).strip()[-2000:]}
    with _state_lock:
        _health_cache["at"] = now
        _health_cache["data"] = data
    return data


def _health_payload(force: bool = False) -> dict[str, object]:
    """``/api/health`` body: always carry ``ok`` and ``skipped``.

    The child exits 2 when it skipped the sweep because the proxy route is
    down; the JSON still parses, so the page can say "the client is not
    running" instead of rendering 0 ok / 0 down as if every agent passed.
    """
    data = dict(_health(force))
    data.setdefault("ok", None)
    data.setdefault("skipped", None)
    if "error" in data and data["ok"] is None:
        data["ok"] = False
    return data


def _runtime_payload(limit: int = 8) -> dict[str, object]:
    """Summarize verified-apply history without exposing probe URLs to the page."""
    path = paths.resolve_out() / HISTORY_FILE
    trends = load_trends(path)
    if not path.is_file():
        return {"ok": True, "missing": True, "path": str(path), "events": [], "trends": trends}
    events: list[dict[str, object]] = []
    try:
        # History is append-only and unbounded; the panel only needs a bounded tail.
        raw_events = read_verified_apply_events(path, limit=limit)
    except OSError as exc:
        return {
            "ok": False,
            "missing": False,
            "path": str(path),
            "error": str(exc),
            "events": [],
            "trends": trends,
        }
    for event in raw_events:
        regressions = event.get("regressions")
        improvements = event.get("improvements")
        changed = event.get("changed")
        limitations = event.get("limitations")
        regressions = regressions if isinstance(regressions, list) else []
        improvements = improvements if isinstance(improvements, list) else []
        changed = changed if isinstance(changed, list) else []
        limitations = limitations if isinstance(limitations, list) else []
        rollback = event.get("auto_rollback")
        rollback = rollback if isinstance(rollback, dict) else {}
        events.append(
            {
                "checked_at": event.get("checked_at"),
                "status": event.get("status"),
                "regressions": len(regressions),
                "regression_ids": [
                    str(item.get("id"))
                    for item in regressions
                    if isinstance(item, dict) and item.get("id")
                ],
                "improvements": len(improvements),
                "changed": len(changed),
                "limitations": [str(item) for item in limitations],
                "auto_rollback": (
                    "restored" if rollback.get("ok") else "failed" if rollback else None
                ),
                "proxy": event.get("proxy"),
            }
        )
    return {"ok": True, "missing": False, "path": str(path), "events": events, "trends": trends}


def _learn_paths() -> tuple[Path, Path]:
    """``(learned-domains.json, learned-dismissed.json)`` inside the build dir."""
    out = paths.resolve_out()
    return out / learn.LEARNED_FILE, out / learn.DISMISSED_FILE


def _learn_payload() -> dict[str, object]:
    """``/api/learn`` body: review candidates, dismissed ones filtered out.

    The payload is deliberately total: a missing suggestions file (the learner
    has never sampled, or the build directory is gone) is an empty state, not
    an error.  Dismissals are reapplied here even if the on-disk report was
    written before the operator dismissed a domain.
    """
    learned_path, dismissed_path = _learn_paths()
    dismissed = learn.load_dismissed(dismissed_path)
    report = learn.read_suggestions(learned_path)
    if report is None:
        return {
            "ok": True,
            "missing": True,
            "configured": None,
            "available": None,
            "reason": None,
            "generated_at": None,
            "summary": {},
            "dismissed": len(dismissed),
            "covered_count": 0,
            "candidates": [],
        }
    candidates = [
        item
        for item in report.get("candidates") or []
        if isinstance(item, dict) and item.get("domain") not in dismissed
    ]
    # Coverage is a read-time derivation: adoption or manual edits change the
    # catalog independently of sampling, so a covered host leaves the review
    # queue here even if watch has not sampled since the change.
    catalog = merge_adopted_services(
        learn.load_service_catalog(),
        load_adoptions(adopted_path_for_out(paths.resolve_out(None))),
    )
    counts = learn.annotate_candidates(candidates, catalog)
    active = [
        item
        for item in candidates
        if not item.get("covered") and not item.get("stale_evidence")
    ]
    active.sort(
        key=lambda item: (
            0 if "brand" in (item.get("evidence") or []) else 1,
            -len(item.get("evidence") or []),
            -int(item.get("count") or 0),
            str(item.get("domain") or ""),
        )
    )
    return {
        "ok": True,
        "missing": False,
        "configured": report.get("configured"),
        "available": report.get("available"),
        "reason": report.get("reason"),
        "generated_at": report.get("generated_at"),
        "summary": report.get("summary") or {},
        "dismissed": len(dismissed),
        "covered_count": counts["covered"],
        "stale_count": counts.get("stale", 0),
        "candidates": active,
    }


def _learn_snippet_payload() -> dict[str, object]:
    """Paste-ready services.yaml fragment for the currently visible candidates."""
    payload = _learn_payload()
    candidates = payload.get("candidates") or []
    catalog = merge_adopted_services(
        learn.load_service_catalog(),
        load_adoptions(adopted_path_for_out(paths.resolve_out(None))),
    )
    fragment = learn.render_snippet({"candidates": candidates}, catalog)
    return {
        "ok": True,
        "missing": payload.get("missing"),
        "available": payload.get("available"),
        "reason": payload.get("reason"),
        "dismissed": payload.get("dismissed"),
        "candidates": len(candidates),
        "entries": sum(
            1 for line in fragment.splitlines() if line.strip().startswith("- ")
        ),
        "snippet": fragment,
    }


def _dismiss_candidate(domain: str) -> dict[str, object]:
    _learned_path, dismissed_path = _learn_paths()
    try:
        with _state_lock:
            dismissed = learn.dismiss_domain(dismissed_path, domain)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except OSError as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, "domain": learn.normalize_host(domain), "dismissed": len(dismissed)}


def _run_action(action: str) -> dict[str, object]:
    argv = ACTIONS.get(action)
    if argv is None:
        return {"ok": False, "error": f"unknown action: {action}"}
    out = str(paths.resolve_out())
    argv = [out if item == "__OUT__" else item for item in argv]
    started = time.time()
    with _action_lock:
        proc = subprocess.run(
            [sys.executable, "-m", "ai_rulec", *argv],
            capture_output=True,
            text=True,
            timeout=900,
            env=_subprocess_env(),
        )
    output = (proc.stdout or "").strip()
    try:
        parsed = json.loads(output)
    except ValueError:
        parsed = None
    return {
        "ok": proc.returncode == 0 and (parsed or {}).get("ok") is not False,
        "action": action,
        "returncode": proc.returncode,
        "seconds": round(time.time() - started, 1),
        "result": parsed,
        "output": output[-4000:],
        "stderr": (proc.stderr or "").strip()[-2000:],
    }


PAGE = """<!doctype html>
<html lang="zh">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ai-rulec</title>
<link rel="icon" href="data:,">
<style>
:root{--bg:#0f1115;--card:#171a21;--line:#282d38;--fg:#e6e9ef;--muted:#98a0b3;
--ok:#3ecf8e;--warn:#e5b567;--bad:#ef6b73;--accent:#6aa9ff}
@media (prefers-color-scheme:light){:root{--bg:#f6f7fa;--card:#fff;--line:#e3e6ee;
--fg:#1a1d24;--muted:#5d6475;--accent:#2f6fed}}
*{box-sizing:border-box}
body{margin:0;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
background:var(--bg);color:var(--fg)}
main{max-width:1080px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:20px;margin:0 0 4px;font-weight:650}
.sub{color:var(--muted);font-size:12px;word-break:break-all}
.row{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:14px 16px;flex:1 1 180px;min-width:160px}
.card .k{color:var(--muted);font-size:12px}
.card .v{font-size:22px;font-weight:600;margin-top:2px}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}
.ok{background:var(--ok)}.warn{background:var(--warn)}.bad{background:var(--bad)}
button{background:var(--card);color:var(--fg);border:1px solid var(--line);
border-radius:8px;padding:9px 14px;font-size:13px;cursor:pointer}
button:hover{border-color:var(--accent)}
button.primary{background:var(--accent);color:#fff;border-color:transparent}
button:disabled{opacity:.5;cursor:default}
table{width:100%;border-collapse:collapse;margin-top:8px}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);font-size:13px}
th{color:var(--muted);font-weight:500;font-size:12px}
pre{background:var(--card);border:1px solid var(--line);border-radius:8px;
padding:12px;overflow:auto;max-height:260px;font-size:12px;white-space:pre-wrap}
.pill{font-size:11px;padding:2px 8px;border-radius:99px;border:1px solid var(--line);color:var(--muted)}
.tag{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
</style>
<main>
<h1>ai-rulec <span id="pill" class="pill">…</span></h1>
<div class="sub" id="profile">…</div>

<div class="row">
  <div class="card"><div class="k">规则组 / 规则 / provider</div><div class="v" id="counts">–</div></div>
  <div class="card"><div class="k">Provider 缓存</div><div class="v" id="cache">–</div></div>
  <div class="card"><div class="k">代理端口</div><div class="v" id="port">–</div></div>
  <div class="card"><div class="k">后台看护</div><div class="v" id="watch">–</div></div>
</div>

<div class="row">
  <button class="primary" data-action="apply">重新应用</button>
  <button data-action="doctor">修复缓存</button>
  <button data-action="rollback">回滚</button>
  <button data-action="rebuild">重建规则</button>
  <button id="refresh">刷新</button>
</div>

<h3>AI 出口</h3>
<table><thead><tr><th>组</th><th>出口</th></tr></thead><tbody id="egress"></tbody></table>

<h3>Agent 连通性 <span class="pill" id="health-at">–</span></h3>
<table><thead><tr><th>Agent</th><th>状态</th><th>原因</th></tr></thead><tbody id="agents"></tbody></table>

<h3>运行时验证 <span class="pill" id="runtime-at">–</span></h3>
<div class="sub" style="margin:2px 0 6px">「重新应用」会先采样一组有界联网冒烟检查，再对比应用前后的变化；历史保存在本机 runtime-history.jsonl。</div>
<div class="sub" id="runtime-trends" style="margin:2px 0 8px"></div>
<table><thead><tr><th>时间</th><th>结果</th><th>退化</th><th>改善</th><th>变化</th><th>回滚</th></tr></thead><tbody id="runtime"></tbody></table>

<h3>学习候选 <span class="pill" id="learn-at">–</span></h3>
<div class="sub" id="learn-hint" style="margin:2px 0 6px">疑似漏网的 AI 域名。受控闭环可走 agent-plan 的 adopt-learned；人工 fallback 是点「复制采纳片段」，手动合入 config/services.yaml 并「重建规则」。本控制台不直接改规则；「忽略」后该域名不再出现在列表中。</div>
<table><thead><tr><th>域名</th><th>候选服务</th><th>证据</th><th>次数</th><th>首见</th><th>末见</th><th></th></tr></thead><tbody id="learned"></tbody></table>
<div style="margin-top:8px"><button id="copy-snippet" disabled>复制采纳片段</button></div>
<pre id="snippet" style="display:none"></pre>

<h3>注意</h3>
<table><tbody id="notes"></tbody></table>

<h3>操作日志</h3>
<pre id="log">就绪。</pre>
</main>
<script>
const token = new URLSearchParams(location.search).get('token') || '';
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const api = (path) => fetch(path + (path.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(token));

function pill(ok) {
  const el = $('pill');
  el.textContent = ok ? '正常' : '需要注意';
  el.style.color = ok ? 'var(--ok)' : 'var(--warn)';
}
function dot(status) {
  const cls = status === 'ok' ? 'ok' : (status === 'degraded' || status === 'warning') ? 'warn' : 'bad';
  return `<span class="dot ${cls}"></span>${esc(status)}`;
}
async function loadState() {
  const r = await api('/api/state');
  const s = await r.json();
  pill(s.ok);
  $('profile').textContent = s.profile || s.error || '';
  $('counts').textContent = s.error ? '–' : `${s.groups} / ${s.rules} / ${s.providers}`;
  const c = s.cache || {};
  $('cache').textContent = s.error ? '–' : `${c.ok ?? 0}/${c.managed ?? 0}`;
  $('port').textContent = s.error ? '–' : `${s.port ?? '?'} ${s.port_open ? '✓' : '✗'}`;
  const w = s.watch || {};
  $('watch').textContent = s.error ? '–' : (w.last_action || '无状态') + (w.stale ? ' (stale)' : '');
  const notes = [...(s.errors || []).map((x) => ['错误', x]), ...(s.warnings || []).map((x) => ['提示', x])];
  $('notes').innerHTML = notes.map(([kind, text]) =>
    `<tr><td class="tag">${esc(kind)}</td><td class="sub">${esc(text)}</td></tr>`).join('')
    || '<tr><td colspan="2" style="color:var(--muted)">无</td></tr>';
  $('egress').innerHTML = Object.entries(s.egress || {}).map(([name, list]) =>
    `<tr><td class="tag">${esc(name)}</td><td class="tag">${esc(list.join(' → '))}</td></tr>`).join('')
    || '<tr><td colspan="2" style="color:var(--muted)">暂无 AI 组</td></tr>';
}
async function loadHealth(force=false) {
  const r = await api('/api/health' + (force ? '?force=1' : ''));
  const h = await r.json();
  $('health-at').textContent = h.skipped ? '客户端未运行' : (h.ok === undefined || h.ok === null ? '不可用' : `${h.summary?.ok ?? 0} ok / ${h.summary?.degraded ?? 0} 降级 / ${h.summary?.down ?? 0} 断开`);
  $('agents').innerHTML = h.skipped
    ? `<tr><td colspan="3" style="color:var(--muted)">${esc(h.skipped)}</td></tr>`
    : (h.agents || []).map((a) =>
    `<tr><td>${esc(a.display_name || a.name)}</td><td>${dot(a.status)}</td><td class="sub">${esc(a.reason || '')}</td></tr>`).join('')
    || '<tr><td colspan="3" style="color:var(--muted)">无可检查的 agent</td></tr>';
}
const shortTime = (s) => s ? String(s).replace('T', ' ').slice(0, 16) : '–';
async function loadRuntime() {
  const r = await api('/api/runtime');
  const d = await r.json();
  const items = d.events || [];
  if (d.missing) {
    $('runtime-at').textContent = '尚无数据';
    $('runtime-trends').textContent = '';
    $('runtime').innerHTML = '<tr><td colspan="6" style="color:var(--muted)">还没有运行时验证记录；点击「重新应用」后自动生成。</td></tr>';
    return;
  }
  const latest = items[0] || {};
  const trends = d.trends || {};
  const counts = trends.status_counts || {};
  const countText = Object.entries(counts).map(([name, value]) => `${name} ${value}`).join(' / ');
  const repeated = ((trends.regressions || {}).repeated || []).map((item) => `${item.id}×${item.count}`).join(', ');
  const rollback = trends.auto_rollback || {};
  const sources = trends.sources || {};
  const sourceText = Object.entries(sources).map(([name, value]) => `${name} ${value}`).join(' / ');
  const trendParts = [
    countText || '–',
    `连续 ${trends.current_streak?.status || '–'} × ${trends.current_streak?.events || 0}`,
    `回滚 ${rollback.restored || 0} 成功 / ${rollback.failed || 0} 失败`,
    `证据受限 ${(trends.limitations || {}).events || 0}`,
  ];
  if (sourceText) trendParts.push(`来源 ${sourceText}`);
  if (repeated) trendParts.push(`重复退化 ${repeated}`);
  $('runtime-trends').textContent = (trends.window || {}).events
    ? `趋势：${trendParts.join('；')}`
    : '';
  $('runtime-at').textContent = items.length ? `${latest.status || '–'} / ${items.length} 次` : '暂无记录';
  $('runtime').innerHTML = items.map((e) => {
    const ids = (e.regression_ids || []).join(', ');
    const reg = e.regressions ? `${e.regressions}${ids ? ' · ' + ids : ''}` : '0';
    const limitation = (e.limitations || [])[0] || '';
    return `<tr><td class="sub">${esc(shortTime(e.checked_at))}</td><td title="${esc(limitation)}">${dot(e.status)}</td>` +
      `<td class="sub">${esc(reg)}</td><td>${esc(e.improvements || 0)}</td>` +
      `<td>${esc(e.changed || 0)}</td><td class="sub">${esc(e.auto_rollback || '–')}</td></tr>`;
  }).join('') || '<tr><td colspan="6" style="color:var(--muted)">暂无记录。</td></tr>';
}
const evidenceText = (c) => {
  const kinds = c.evidence || [];
  const parts = [];
  if (kinds.includes('brand')) parts.push('品牌');
  if (kinds.includes('process')) parts.push('进程');
  const procs = (c.processes || []).slice(0, 2);
  if (procs.length) parts.push(procs.join(', '));
  return parts.join(' · ') || '–';
};
async function loadLearn() {
  const r = await api('/api/learn');
  const d = await r.json();
  const items = d.candidates || [];
  $('copy-snippet').disabled = !items.length;
  if (!items.length) $('snippet').style.display = 'none';
  if (d.missing) {
    $('learn-at').textContent = '尚无数据';
  } else if (d.available === false) {
    $('learn-at').textContent = '学习器不可用';
  } else {
    $('learn-at').textContent = `${items.length} 个候选` + (d.dismissed ? ` / 已忽略 ${d.dismissed}` : '') + (d.covered_count ? ` / 已覆盖 ${d.covered_count}` : '') + (d.stale_count ? ` / 证据失效 ${d.stale_count}` : '');
  }
  $('learn-hint').style.display = items.length ? '' : 'none';
  if (d.missing) {
    $('learned').innerHTML = '<tr><td colspan="7" style="color:var(--muted)">还没有学习数据：学习器随后台看护采样后自动生成 learned-domains.json。</td></tr>';
    return;
  }
  if (d.available === false && !items.length) {
    $('learned').innerHTML = `<tr><td colspan="7" style="color:var(--muted)">学习器当前不可用：${esc(d.reason || '未知原因')}</td></tr>`;
    return;
  }
  $('learned').innerHTML = items.map((c) =>
    `<tr><td class="tag">${esc(c.domain)}</td><td class="tag">${esc((c.services || []).join(', '))}</td>` +
    `<td class="sub">${esc(evidenceText(c))}</td>` +
    `<td>${esc(c.count)}</td><td class="sub">${esc(shortTime(c.first_seen))}</td><td class="sub">${esc(shortTime(c.last_seen))}</td>` +
    `<td><button data-dismiss="${esc(c.domain)}">忽略</button></td></tr>`).join('')
    || '<tr><td colspan="7" style="color:var(--muted)">暂无候选 — 目前没有疑似漏网的 AI 域名。</td></tr>';
  document.querySelectorAll('button[data-dismiss]').forEach((b) =>
    b.addEventListener('click', () => dismiss(b.dataset.dismiss)));
}
async function dismiss(domain) {
  if (!confirm(`忽略 ${domain}？\n之后如需恢复，删除 out/learned-dismissed.json 中对应条目即可。`)) return;
  try {
    const r = await fetch('/api/learn/dismiss?token=' + encodeURIComponent(token), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({domain})
    });
    const out = await r.json();
    if (!out.ok) $('log').textContent = '忽略失败：' + (out.error || '未知错误');
    await loadLearn();
  } catch (e) {
    $('log').textContent = String(e);
  }
}
async function copySnippet() {
  const button = $('copy-snippet');
  button.disabled = true;
  try {
    const r = await api('/api/learn/snippet');
    const out = await r.json();
    if (!out.snippet) {
      $('snippet').style.display = 'none';
      $('log').textContent = out.missing
        ? '还没有学习数据，无法生成采纳片段。'
        : '没有可采纳的新域名；候选可能已被 known_domains 覆盖。';
      return;
    }
    $('snippet').textContent = out.snippet;
    $('snippet').style.display = '';
    let copied = false;
    try {
      await navigator.clipboard.writeText(out.snippet);
      copied = true;
    } catch (e) {}
    $('log').textContent = (copied ? '已复制 ' : '已生成但未自动复制；请手动复制下方 ')
      + `${out.entries} 条 known_domains 片段。注意：config/services.yaml 是整文件覆盖，请合入现有配置后重建规则。`;
  } catch (e) {
    $('log').textContent = String(e);
  } finally {
    button.disabled = false;
  }
}
async function act(action) {
  const buttons = [...document.querySelectorAll('button[data-action]')];
  buttons.forEach((b) => b.disabled = true);
  $('log').textContent = `$ ai-rulec ${action}\n运行中…`;
  try {
    const r = await fetch('/api/action?token=' + encodeURIComponent(token), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action})
    });
    const out = await r.json();
    $('log').textContent = (out.output || out.error || '') + (out.stderr ? String.fromCharCode(10) + out.stderr : '');
    await loadState(); await loadHealth(true); await loadRuntime();
  } catch (e) {
    $('log').textContent = String(e);
  } finally {
    buttons.forEach((b) => b.disabled = false);
  }
}
document.querySelectorAll('button[data-action]').forEach((b) =>
  b.addEventListener('click', () => act(b.dataset.action)));
$('copy-snippet').addEventListener('click', copySnippet);
$('refresh').addEventListener('click', () => { loadState(); loadHealth(true); loadLearn(); loadRuntime(); });
loadState(); loadHealth(); loadLearn(); loadRuntime();
setInterval(loadState, 8000);
setInterval(loadLearn, 15000);
setInterval(loadRuntime, 15000);
</script>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ai-rulec-ui"
    token = ""

    def log_message(self, *args):  # keep the terminal clean
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ALLOWED_HOSTS

    def _token_ok(self) -> bool:
        query = parse_qs(urlparse(self.path).query)
        supplied = (query.get("token") or [""])[0]
        return bool(self.token) and secrets.compare_digest(supplied, self.token)

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urlparse(origin).hostname in ALLOWED_HOSTS

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: object, status: int = HTTPStatus.OK) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok() or not self._token_ok() or not self._origin_ok():
            self._json({"ok": False, "error": "forbidden"}, HTTPStatus.FORBIDDEN)
            return
        path = urlparse(self.path).path
        if path == "/":
            self._send(HTTPStatus.OK, PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/api/state":
            self._json(_state())
        elif path == "/api/health":
            force = (parse_qs(urlparse(self.path).query).get("force") or ["0"])[0] == "1"
            self._json(_health_payload(force))
        elif path == "/api/runtime":
            self._json(_runtime_payload())
        elif path == "/api/learn":
            self._json(_learn_payload())
        elif path == "/api/learn/snippet":
            self._json(_learn_snippet_payload())
        else:
            self._json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        if not self._host_ok() or not self._token_ok() or not self._origin_ok():
            self._json({"ok": False, "error": "forbidden"}, HTTPStatus.FORBIDDEN)
            return
        path = urlparse(self.path).path
        if path not in {"/api/action", "/api/learn/dismiss"}:
            self._json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            payload = {}
        if path == "/api/learn/dismiss":
            domain = str(payload.get("domain") or "")
            if not domain:
                self._json({"ok": False, "error": "missing domain"}, HTTPStatus.BAD_REQUEST)
                return
            self._json(_dismiss_candidate(domain))
            return
        action = payload.get("action") or (parse_qs(urlparse(self.path).query).get("action") or [""])[0]
        self._json(_run_action(str(action)))


def serve(port: int = 8787, *, open_browser: bool = True) -> None:
    token = secrets.token_urlsafe(18)
    Handler.token = token
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise SystemExit(
            f"ui: cannot bind 127.0.0.1:{port} ({exc}); pass --port to pick another"
        ) from exc
    server.daemon_threads = True
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={token}"
    print(f"ai-rulec ui: {url}")
    print("Ctrl-C to stop. The token is required; the server binds loopback only.")
    if open_browser:
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="ai-rulec ui")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args(argv)
    serve(args.port, open_browser=not args.no_open)
    return 0
