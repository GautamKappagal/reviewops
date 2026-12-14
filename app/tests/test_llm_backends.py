"""Hosted LLM backends (OpenRouter, Groq) and the rule fallback. No network: urlopen is replaced by fakes."""
import io
import json
import unittest
import urllib.error
from email.message import Message

from reviewops.config import Settings
from reviewops.llm import FakeLLM, GroqLLM, LLMUnavailable, OpenRouterLLM, get_llm, parse_duration
from reviewops.reviewer import run_review

SETTINGS = Settings(app_version="test", prompt_version="v1", llm_backend="groq", ollama_url="http://x",
                    ollama_model="m", openrouter_api_key="k", openrouter_model="test-model",
                    openrouter_max_calls_per_min=5, groq_api_key="k", groq_model="test-model", groq_max_calls_per_min=5,
                    max_history=5)

SECRET_DIFF = """diff --git a/app/db.py b/app/db.py
--- a/app/db.py
+++ b/app/db.py
@@ -1,1 +1,2 @@
 import os
+DB_PASSWORD = "hunter2-prod"
"""


def groq_reply(summary, comments):
    body = {"choices": [{"message": {"content": json.dumps({"summary": summary, "comments": comments})}}]}
    return io.BytesIO(json.dumps(body).encode())


def http_error(code, headers=None):
    msg = Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return urllib.error.HTTPError("https://api.groq.com", code, "error", msg, io.BytesIO(b"{}"))


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Opener:
    """Plays back a list of responses (BytesIO) or exceptions, one per call."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self, request, timeout=None):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def groq(opener, clock=None, sleeps=None, **kwargs):
    return GroqLLM("k", "test-model", opener=opener, clock=clock or FakeClock(),
                   sleep=(sleeps.append if sleeps is not None else (lambda s: None)), **kwargs)


class ParseDurationTests(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(parse_duration("12"), 12.0)
        self.assertAlmostEqual(parse_duration("46.087s"), 46.087)
        self.assertAlmostEqual(parse_duration("2m59.5s"), 179.5)
        self.assertEqual(parse_duration("7h26m24s"), 26784.0)
        self.assertEqual(parse_duration("250ms"), 0.25)
        self.assertIsNone(parse_duration(None))
        self.assertIsNone(parse_duration("soon"))


class GroqTests(unittest.TestCase):
    def test_returns_model_content(self):
        llm = groq(Opener(groq_reply("ok", [])))
        self.assertEqual(json.loads(llm.complete("p", "d"))["summary"], "ok")

    def test_short_rate_limit_is_retried(self):
        sleeps = []
        opener = Opener(http_error(429, {"retry-after": "3"}), groq_reply("ok", []))
        llm = groq(opener, sleeps=sleeps)
        self.assertEqual(json.loads(llm.complete("p", "d"))["summary"], "ok")
        self.assertEqual(sleeps, [3.0])
        self.assertEqual(opener.calls, 2)

    def test_daily_limit_opens_circuit(self):
        clock = FakeClock()
        opener = Opener(http_error(429, {"retry-after": "3600"}))
        llm = groq(opener, clock=clock)
        with self.assertRaises(LLMUnavailable):
            llm.complete("p", "d")
        clock.now += 60   # still paused: no second call reaches Groq
        with self.assertRaises(LLMUnavailable):
            llm.complete("p", "d")
        self.assertEqual(opener.calls, 1)

    def test_local_budget_protects_quota(self):
        opener = Opener(*[groq_reply("ok", []) for _ in range(3)])
        llm = groq(opener, max_calls_per_min=2)
        llm.complete("p", "d")
        llm.complete("p", "d")
        with self.assertRaises(LLMUnavailable):
            llm.complete("p", "d")
        self.assertEqual(opener.calls, 2)

    def test_network_and_auth_errors_become_unavailable(self):
        for err in (urllib.error.URLError("down"), TimeoutError(), http_error(401)):
            with self.assertRaises(LLMUnavailable):
                groq(Opener(err)).complete("p", "d")

    def test_missing_key(self):
        with self.assertRaises(LLMUnavailable):
            GroqLLM("", "m").complete("p", "d")

    def test_get_llm_selects_backend(self):
        self.assertIsInstance(get_llm(SETTINGS), GroqLLM)
        self.assertIsInstance(get_llm(Settings(**{**SETTINGS.__dict__, "llm_backend": "openrouter"})), OpenRouterLLM)
        self.assertIsInstance(get_llm(Settings(**{**SETTINGS.__dict__, "llm_backend": "fake"})), FakeLLM)


class OpenRouterTests(unittest.TestCase):
    def test_calls_openrouter_with_model_and_key(self):
        seen = {}

        def opener(request, timeout=None):
            seen["url"], seen["auth"] = request.full_url, request.get_header("Authorization")
            seen["model"] = json.loads(request.data)["model"]
            return groq_reply("ok", [])

        llm = OpenRouterLLM("k", "openai/gpt-oss-120b", opener=opener, clock=FakeClock())
        self.assertEqual(llm.name, "openrouter:openai/gpt-oss-120b")
        self.assertIn('"summary": "ok"', llm.complete("p", "d"))
        self.assertEqual(seen, {"url": "https://openrouter.ai/api/v1/chat/completions",
                                "auth": "Bearer k", "model": "openai/gpt-oss-120b"})

    def test_out_of_credits_opens_circuit(self):
        opener = Opener(http_error(402), groq_reply("ok", []))
        llm = OpenRouterLLM("k", "m", opener=opener, clock=FakeClock())
        with self.assertRaisesRegex(LLMUnavailable, "OpenRouter: out of credits"):
            llm.complete("p", "d")
        with self.assertRaisesRegex(LLMUnavailable, "OpenRouter paused"):
            llm.complete("p", "d")
        self.assertEqual(opener.calls, 1)

    def test_missing_key_names_the_variable(self):
        with self.assertRaisesRegex(LLMUnavailable, "OPENROUTER_API_KEY"):
            OpenRouterLLM("", "m").complete("p", "d")


class FallbackTests(unittest.TestCase):
    def test_llm_answer_is_used(self):
        comment = {"file": "app/db.py", "line": 2, "severity": "high", "rule": "secret", "message": "m"}
        llm = groq(Opener(groq_reply("found one", [comment])))
        result = run_review({"diff": SECRET_DIFF}, llm, SETTINGS)
        self.assertEqual(result["verdict"], "block")
        self.assertEqual(result["llm_status"], "ok")
        self.assertEqual(result["model"], "groq:test-model")

    def test_unavailable_llm_falls_back_to_rules(self):
        llm = groq(Opener(urllib.error.URLError("down")))
        result = run_review({"diff": SECRET_DIFF}, llm, SETTINGS)
        self.assertEqual(result["llm_status"], "fallback")
        self.assertEqual(result["model"], "fake-llm")
        self.assertEqual(result["llm_backend"], "groq:test-model")
        self.assertEqual(result["verdict"], "block")      # the rules still catch the secret
        self.assertIn("unreachable", result["llm_error"])

    def test_llm_low_severity_remark_is_advisory(self):
        clean = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,2 @@\n x = 1\n+y = x + 1\n"
        remark = {"file": "a.py", "line": 2, "severity": "medium", "rule": "naming", "message": "m"}
        result = run_review({"diff": clean}, groq(Opener(groq_reply("one remark", [remark]))), SETTINGS)
        self.assertEqual(result["verdict"], "pass")              # shown, but does not fail the change
        self.assertEqual([c["source"] for c in result["comments"]], ["llm"])

    def test_llm_can_escalate_beyond_the_rules(self):
        traversal = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,2 @@\n import os\n"
                     "+data = open(os.path.join(BASE, request.args['name'])).read()\n")
        finding = {"file": "a.py", "line": 2, "severity": "high", "rule": "path-traversal", "message": "m"}
        rules_only = run_review({"diff": traversal}, FakeLLM(), SETTINGS)
        with_llm = run_review({"diff": traversal}, groq(Opener(groq_reply("traversal", [finding]))), SETTINGS)
        self.assertEqual(rules_only["verdict"], "pass")
        self.assertEqual(with_llm["verdict"], "block")

    def test_rule_findings_are_kept_next_to_llm_comments(self):
        llm = groq(Opener(groq_reply("nothing", [])))
        result = run_review({"diff": SECRET_DIFF}, llm, SETTINGS)
        self.assertEqual(result["verdict"], "block")              # the model missed it, the rules did not
        self.assertIn("rules", [c["source"] for c in result["comments"]])

    def test_rules_mode_skips_the_llm(self):
        opener = Opener()
        result = run_review({"diff": SECRET_DIFF, "mode": "rules"}, groq(opener), SETTINGS)
        self.assertEqual(result["llm_status"], "rules")
        self.assertEqual(opener.calls, 0)


if __name__ == "__main__":
    unittest.main()
