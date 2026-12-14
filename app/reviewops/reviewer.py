"""Core review logic. Plain dicts in, plain dicts out (no web framework needed)."""
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings
from .llm import FakeLLM, LLMClient, LLMUnavailable

SEVERITIES = ("info", "low", "medium", "high", "critical")
BLOCKING = {"high", "critical"}
PROMPT_DIR = Path(__file__).parent / "prompts"


def load_prompt_template(version: str) -> str:
    return (PROMPT_DIR / f"{version}.txt").read_text(encoding="utf-8")


def build_prompt(template: str, diff: str, findings: list) -> str:
    if findings:
        lines = [f"- [{f.get('severity', 'medium')}] {f.get('tool', 'scanner')}:{f.get('rule', '?')} "
                 f"{f.get('file') or ''}:{f.get('line') or ''} {f.get('message', '')}" for f in findings]
        finding_text = "\n".join(lines)
    else:
        finding_text = "(none)"
    return template.replace("{{FINDINGS}}", finding_text).replace("{{DIFF}}", diff)


def parse_llm_output(text: str, source: str = "llm"):
    """Return (summary, comments). Tolerates models that wrap JSON in extra text."""
    data = None
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(text[start:end + 1])
            except ValueError:
                data = None
    if not isinstance(data, dict):
        return (str(text).strip()[:500] or "No review produced."), []

    comments = []
    for raw in data.get("comments") or []:
        if not isinstance(raw, dict):
            continue
        severity = str(raw.get("severity", "low")).lower()
        comments.append({
            "file": raw.get("file"),
            "line": raw.get("line") if isinstance(raw.get("line"), int) else None,
            "severity": severity if severity in SEVERITIES else "low",
            "rule": str(raw.get("rule", "llm-comment")),
            "message": str(raw.get("message", "")),
            "source": source,
        })
    return str(data.get("summary", "")).strip() or "Review complete.", comments


def decide_verdict(comments: list) -> str:
    """Policy lives in code, not in the model.

    - Any high/critical comment blocks, whoever raised it: the LLM can escalate, and it can never
      approve a blocker found by the rules or a scanner.
    - Rule and scanner findings of lower severity give "warn".
    - Lower-severity LLM remarks are advisory: shown to the developer, but they do not change the verdict
      (measured: they are where the LLM's false alarms come from, see docs/LLM_EVAL.md).
    """
    if any(c["severity"] in BLOCKING for c in comments):
        return "block"
    if any(c.get("source") != "llm" for c in comments):
        return "warn"
    return "pass"


def _scanner_comments(findings: list) -> list:
    return [{
        "file": f.get("file"), "line": f.get("line"),
        "severity": f.get("severity", "medium"),
        "rule": f.get("rule", "scanner-finding"),
        "message": f.get("message", ""),
        "source": f"scanner:{f.get('tool', 'scanner')}",
    } for f in findings]


_RULES = FakeLLM()   # the rule engine: always runs, needs no network, never rate-limited


def run_review(payload: dict, llm: LLMClient, settings: Settings) -> dict:
    """Scanner findings + rule engine (always) + the configured LLM (when it can answer).

    llm_status: "ok"       the configured backend answered (for the rule engine itself: always)
                "fallback" the LLM could not answer (rate limit, outage, no key): rules and scanners only
                "rules"    the request asked for mode="rules" (fast path, uses no LLM quota)
    """
    started = time.perf_counter()
    diff = payload.get("diff", "")
    findings = payload.get("findings") or []
    mode = payload.get("mode") or "auto"

    prompt = build_prompt(load_prompt_template(settings.prompt_version), diff, findings)
    rules_summary, rule_comments = parse_llm_output(_RULES.complete(prompt, diff), source="rules")

    summary, llm_comments, engine, llm_status, llm_error = rules_summary, [], _RULES.name, "ok", None
    if llm.name != _RULES.name:
        if mode == "rules":
            llm_status = "rules"
        else:
            try:
                summary, llm_comments = parse_llm_output(llm.complete(prompt, diff), source="llm")
                engine = llm.name
            except LLMUnavailable as err:
                llm_status, llm_error = "fallback", str(err)

    comments, seen = [], set()
    for c in _scanner_comments(findings) + rule_comments + llm_comments:  # scanner facts first
        key = (c["file"], c["line"], c["rule"])
        if key not in seen:
            seen.add(key)
            comments.append(c)

    return {
        "review_id": uuid.uuid4().hex[:12],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repo": payload.get("repo", "unknown/repo"),
        "pr_number": payload.get("pr_number"),
        "verdict": decide_verdict(comments),
        "summary": summary,
        "comments": comments,
        "model": engine,              # the LLM that answered, or fake-llm (rules only)
        "llm_backend": llm.name,      # what is configured
        "llm_status": llm_status,
        "llm_error": llm_error,
        "prompt_version": settings.prompt_version,
        "app_version": settings.app_version,
        "latency_ms": int((time.perf_counter() - started) * 1000),
    }
