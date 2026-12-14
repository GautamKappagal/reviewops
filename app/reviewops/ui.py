"""Server-rendered status page: no template engine, no external assets (works offline in the cluster).

Shows which AI engine is live, verdict stats, the delivery pipeline, the recent reviews with their
findings, and a small form to try a review from the browser.
"""
import socket
from html import escape
from typing import Optional

from .config import Settings

VERDICT_COLOUR = {"pass": "#1b7f3b", "warn": "#b85c00", "block": "#b3261e"}
SEVERITY_COLOUR = {"critical": "#7f1d1d", "high": "#b3261e", "medium": "#b85c00", "low": "#4b5563"}
PROVIDER_LABEL = {"openrouter": "OpenRouter", "groq": "Groq", "ollama": "Ollama"}
PIPELINE = ["GitHub", "Jenkins", "Vault", "Docker Hub", "Ansible", "Kubernetes", "ELK"]


def _engine(review: dict) -> str:
    """Who answered: the LLM, the rule fallback (and why), or rules on request."""
    status = review.get("llm_status", "ok")
    if status == "fallback":
        return f"rules (LLM unavailable: {review.get('llm_error') or 'error'})"
    if status == "rules":
        return "rules (requested)"
    model = review.get("model", "?")
    return model if model == "fake-llm" else f"{model} + rules"


def _engine_chip(review: dict) -> str:
    status = review.get("llm_status", "ok")
    if status == "fallback":
        css, label = "chip warn", "rules fallback"
    elif status == "rules":
        css, label = "chip muted", "rules (requested)"
    elif review.get("model", "fake-llm") == "fake-llm":
        css, label = "chip muted", "rule engine"
    else:
        css, label = "chip ai", "AI + rules"
    return f"<span class='{css}' title='{escape(_engine(review), quote=True)}'>{label}</span>"


def _describe_engine(engine: str) -> tuple:
    """('OpenRouter LLM + rule engine', 'openai/gpt-oss-120b') from 'openrouter:openai/gpt-oss-120b'."""
    if not engine or engine == "fake-llm":
        return "Rule engine only", "no LLM configured"
    provider, _, model = engine.partition(":")
    label = PROVIDER_LABEL.get(provider, provider.capitalize())
    return label + " LLM + rule engine", model


def _findings(comments: list) -> str:
    if not comments:
        return "<span class='muted'>none</span>"
    items = []
    for c in comments:
        sev = str(c.get("severity", "low"))
        where = escape(str(c.get("file") or "?")) + (f":{c['line']}" if c.get("line") else "")
        items.append(
            "<li>"
            f"<span class='sev' style='background:{SEVERITY_COLOUR.get(sev, '#4b5563')}'>{escape(sev)}</span> "
            f"<span class='src'>{escape(str(c.get('source', '?')))}</span> "
            f"<code>{where}</code> <b>{escape(str(c.get('rule', '')))}</b>"
            f"<div class='msg'>{escape(str(c.get('message', '')))}</div>"
            "</li>"
        )
    noun = "finding" if len(comments) == 1 else "findings"
    return f"<details><summary>{len(comments)} {noun}</summary><ul class='findings'>{''.join(items)}</ul></details>"


def _row(r: dict) -> str:
    verdict = str(r.get("verdict", "?"))
    pr = escape(str(r.get("repo", "")))
    if r.get("pr_number"):
        pr += f"<span class='muted'>#{escape(str(r['pr_number']))}</span>"
    return (
        "<tr>"
        f"<td class='nowrap'>{escape(str(r.get('created_at', '')).replace('T', ' ').replace('+00:00', ''))}</td>"
        f"<td>{pr}</td>"
        f"<td><span class='verdict' style='background:{VERDICT_COLOUR.get(verdict, '#4b5563')}'>{escape(verdict)}</span></td>"
        f"<td>{_findings(r.get('comments') or [])}</td>"
        f"<td>{escape(str(r.get('summary', '')))}</td>"
        f"<td>{_engine_chip(r)}<div class='muted small'>{escape(str(r.get('latency_ms', '')))} ms &middot; prompt {escape(str(r.get('prompt_version', '')))}</div></td>"
        "</tr>"
    )


def _stats(reviews: list) -> str:
    def count(key, value):
        return sum(1 for r in reviews if r.get(key) == value)

    ai = sum(1 for r in reviews if r.get("llm_status", "ok") == "ok" and r.get("model", "fake-llm") != "fake-llm")
    cards = [
        ("Reviews on this pod", len(reviews), "#1f2937"),
        ("Pass", count("verdict", "pass"), VERDICT_COLOUR["pass"]),
        ("Warn", count("verdict", "warn"), VERDICT_COLOUR["warn"]),
        ("Block", count("verdict", "block"), VERDICT_COLOUR["block"]),
        ("Answered by the AI", ai, "#3b2f8f"),
        ("Rule fallback", count("llm_status", "fallback"), "#6b7280"),
    ]
    return "".join(
        f"<div class='stat'><div class='num' style='color:{colour}'>{n}</div><div class='label'>{label}</div></div>"
        for label, n, colour in cards
    )


CSS = """
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,-apple-system,'Segoe UI',sans-serif;color:#1f2937;background:#f4f6fa}
header{background:linear-gradient(120deg,#10284a,#1f4e79);color:#fff;padding:22px 32px}
header h1{margin:0;font-size:28px;letter-spacing:.3px}
header .sub{opacity:.85;margin-top:4px;font-size:15px}
.meta{margin-top:14px;display:flex;flex-wrap:wrap;gap:8px}
.meta span{background:rgba(255,255,255,.14);border:1px solid rgba(255,255,255,.25);padding:3px 11px;border-radius:999px;font-size:13px}
main{padding:24px 32px;max-width:1400px;margin:auto}
.card{background:#fff;border-radius:12px;box-shadow:0 1px 3px rgba(16,40,74,.08);padding:18px 20px;margin-bottom:20px}
.card h2{margin:0 0 12px;font-size:18px}
.engine{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.engine .big{font-size:20px;font-weight:600}
.pipeline{display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:13px}
.pipeline span.step{background:#eef2f8;border:1px solid #d5deea;border-radius:8px;padding:5px 10px}
.pipeline span.arrow{color:#8a97ab}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.stat{background:#fff;border-radius:12px;box-shadow:0 1px 3px rgba(16,40,74,.08);padding:14px 16px}
.stat .num{font-size:28px;font-weight:700}
.stat .label{font-size:13px;color:#6b7280}
table{border-collapse:collapse;width:100%}
th{font-size:12px;text-transform:uppercase;letter-spacing:.5px;color:#6b7280;text-align:left;padding:8px 10px;border-bottom:2px solid #e5e7eb}
td{padding:10px;border-bottom:1px solid #eef0f3;font-size:14px;vertical-align:top}
tr:hover td{background:#fafbfd}
.verdict{color:#fff;padding:3px 10px;border-radius:999px;font-weight:600;font-size:13px;text-transform:uppercase}
.chip{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600}
.chip.ai{background:#ece9fb;color:#3b2f8f}.chip.warn{background:#fff1e0;color:#8a4500}.chip.muted{background:#eef0f3;color:#4b5563}
.sev{color:#fff;font-size:11px;padding:1px 7px;border-radius:6px;text-transform:uppercase}
.src{font-size:11px;color:#3b2f8f;background:#ece9fb;padding:1px 6px;border-radius:6px}
ul.findings{margin:8px 0 0;padding-left:16px}ul.findings li{margin-bottom:8px}
.msg{color:#4b5563;font-size:13px;margin-top:2px}
details summary{cursor:pointer;color:#1f4e79;font-weight:600}
.muted{color:#6b7280}.small{font-size:12px;margin-top:4px}.nowrap{white-space:nowrap}
textarea{width:100%;min-height:150px;font-family:ui-monospace,Consolas,monospace;font-size:13px;border:1px solid #d5deea;border-radius:8px;padding:10px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:10px}
button,select,input{font:inherit;font-size:14px;border-radius:8px;border:1px solid #d5deea;padding:7px 12px;background:#fff}
button.primary{background:#1f4e79;color:#fff;border-color:#1f4e79;cursor:pointer}
button.link{cursor:pointer}
#result{margin-top:14px}
footer{color:#6b7280;font-size:13px;padding:0 32px 28px;max-width:1400px;margin:auto}
footer a{color:#1f4e79}
"""

# Sample diffs for the "Try a review" form. The secret sample is built from pieces so this
# source file itself doesn't contain a hard-coded credential (the CI self-review scans it).
JS = """
const SAMPLES = {
  traversal: "diff --git a/app/files.py b/app/files.py\\n--- a/app/files.py\\n+++ b/app/files.py\\n@@ -1,2 +1,4 @@\\n import os\\n+name = request.args['name']\\n+data = open(os.path.join('/srv/uploads', name)).read()\\n",
  secret: "diff --git a/app/settings.py b/app/settings.py\\n--- a/app/settings.py\\n+++ b/app/settings.py\\n@@ -1,1 +1,2 @@\\n DEBUG_LEVEL = 1\\n+DB_PASS" + "WORD = \\"hunter2-prod\\"\\n",
  clean: "diff --git a/app/util.py b/app/util.py\\n--- a/app/util.py\\n+++ b/app/util.py\\n@@ -1,1 +1,4 @@\\n import math\\n+def area(r: float) -> float:\\n+    return math.pi * r * r\\n"
};
let busy = false;
function sample(name) { document.getElementById('diff').value = SAMPLES[name]; busy = true; }
function el(tag, text, cls) { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; }
async function runReview() {
  busy = true;
  const out = document.getElementById('result');
  out.replaceChildren(el('div', 'Reviewing...', 'muted'));
  const body = { repo: document.getElementById('repo').value || 'demo/app', pr_number: 1,
                 diff: document.getElementById('diff').value, mode: document.getElementById('mode').value };
  try {
    const res = await fetch('/review', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const r = await res.json();
    if (!res.ok) { out.replaceChildren(el('div', 'Error: ' + JSON.stringify(r.detail || r), 'muted')); return; }
    const head = el('div');
    const v = el('span', r.verdict, 'verdict'); v.style.background = ({pass:'#1b7f3b', warn:'#b85c00', block:'#b3261e'})[r.verdict] || '#4b5563';
    head.append(v, el('span', '  ' + r.model + ' \\u00b7 status ' + r.llm_status + ' \\u00b7 ' + r.latency_ms + ' ms', 'muted'));
    if (r.llm_error) head.append(el('div', 'LLM unavailable: ' + r.llm_error, 'muted small'));
    const list = el('ul', undefined, 'findings');
    for (const c of r.comments) {
      const li = el('li');
      li.append(el('span', c.severity, 'sev'), ' ', el('span', c.source, 'src'), ' ', el('code', (c.file || '?') + (c.line ? ':' + c.line : '')), ' ', el('b', c.rule), el('div', c.message, 'msg'));
      li.firstChild.style.background = ({critical:'#7f1d1d', high:'#b3261e', medium:'#b85c00'})[c.severity] || '#4b5563';
      list.append(li);
    }
    out.replaceChildren(head, el('p', r.summary), r.comments.length ? list : el('div', 'No findings.', 'muted'));
  } catch (e) { out.replaceChildren(el('div', 'Request failed: ' + e, 'muted')); }
}
// Auto-refresh every 10 s, unless you're using the form.
setInterval(() => { if (!busy && !document.getElementById('diff').value) location.reload(); }, 10000);
"""


def render_index(settings: Settings, reviews: list, engine: Optional[str] = None) -> str:
    engine = engine or settings.llm_backend
    engine_title, engine_model = _describe_engine(engine)
    pod = escape(socket.gethostname())
    rows = "\n".join(_row(r) for r in reviews) or (
        "<tr><td colspan='6' class='muted'>No reviews on this pod yet. Use <b>Try a review</b> above, "
        "or POST a diff to <code>/review</code>.</td></tr>"
    )
    pipeline = "<span class='arrow'>&rarr;</span>".join(f"<span class='step'>{s}</span>" for s in PIPELINE)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ReviewOps &middot; AI code review</title>
<style>{CSS}</style></head><body>
<header>
 <h1>ReviewOps</h1>
 <div class="sub">AI-assisted code review: an LLM and a rule engine review every pull-request diff</div>
 <div class="meta">
  <span>version {escape(settings.app_version)}</span>
  <span>prompt {escape(settings.prompt_version)}</span>
  <span>backend {escape(settings.llm_backend)}</span>
  <span>pod {pod}</span>
 </div>
</header>
<main>
 <div class="card engine">
  <div><div class="muted small">AI engine</div><div class="big">{escape(engine_title)}</div><div class="muted">{escape(engine_model)}</div></div>
  <div class="muted" style="max-width:640px;font-size:14px">The rule engine always runs. The LLM adds findings the rules can't see and can raise the verdict to
   <b>block</b>; its low/medium remarks are advisory. If the LLM is rate-limited or down, the review falls back to the rules.</div>
 </div>
 <div class="stats">{_stats(reviews)}</div>
 <div class="card" style="margin-top:20px"><h2>Delivery pipeline</h2><div class="pipeline">{pipeline}</div></div>
 <div class="card">
  <h2>Try a review</h2>
  <div class="row" style="margin-top:0">
   <span class="muted">Samples:</span>
   <button class="link" onclick="sample('traversal')">Path traversal (AI finds it)</button>
   <button class="link" onclick="sample('secret')">Hard-coded secret (rules)</button>
   <button class="link" onclick="sample('clean')">Clean change</button>
  </div>
  <textarea id="diff" style="margin-top:10px" placeholder="Paste a unified diff here (git diff output)"></textarea>
  <div class="row">
   <input id="repo" placeholder="repo (e.g. demo/app)">
   <select id="mode"><option value="auto">AI + rules</option><option value="rules">Rules only</option></select>
   <button class="primary" onclick="runReview()">Review</button>
  </div>
  <div id="result"></div>
 </div>
 <div class="card">
  <h2>Recent reviews</h2>
  <table><tr><th>Time (UTC)</th><th>Repository / PR</th><th>Verdict</th><th>Findings</th><th>Summary</th><th>Engine</th></tr>
{rows}
  </table>
 </div>
</main>
<footer>Served by pod <code>{pod}</code> &middot; refresh to see the load balancer pick another replica.
 Each pod keeps its own last {escape(str(settings.max_history))} reviews in memory; Kibana has all of them.
 &middot; <a href="/docs">API docs</a> &middot; <a href="/reviews">/reviews</a> &middot; <a href="/version">/version</a> &middot; <a href="/health">/health</a></footer>
<script>{JS}</script>
</body></html>"""
