"""Core logic tests. Pure stdlib, so they run with unittest or pytest."""
import unittest

from reviewops.config import Settings
from reviewops.diffutil import added_lines
from reviewops.llm import FakeLLM
from reviewops.reviewer import decide_verdict, parse_llm_output, run_review
from reviewops.store import ReviewStore
from reviewops.ui import render_index

# Keyword arguments, so adding a setting can't silently shift the others (positional args broke build #18).
SETTINGS = Settings(app_version="test", prompt_version="v1", llm_backend="fake", ollama_url="http://x",
                    ollama_model="m", openrouter_api_key="", openrouter_model="test-model",
                    openrouter_max_calls_per_min=5, groq_api_key="", groq_model="test-model", groq_max_calls_per_min=5,
                    max_history=5)

SECRET_DIFF = """diff --git a/app/db.py b/app/db.py
--- a/app/db.py
+++ b/app/db.py
@@ -1,3 +1,4 @@
 import os
+DB_PASSWORD = "hunter2-prod"
 def connect():
     pass
"""

CLEAN_DIFF = """diff --git a/app/util.py b/app/util.py
--- a/app/util.py
+++ b/app/util.py
@@ -1,2 +1,4 @@
 def add(a, b):
     return a + b
+
+def sub(a, b):
+    return a - b
"""


class DiffTests(unittest.TestCase):
    def test_added_lines_have_file_and_line_numbers(self):
        added = list(added_lines(SECRET_DIFF))
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0].file, "app/db.py")
        self.assertEqual(added[0].line, 2)

    def test_bare_snippet_fallback(self):
        added = list(added_lines("+x = eval(user_input)\n y = 1\n"))
        self.assertEqual(len(added), 1)


class ReviewerTests(unittest.TestCase):
    def test_secret_is_blocked(self):
        result = run_review({"diff": SECRET_DIFF}, FakeLLM(), SETTINGS)
        self.assertEqual(result["verdict"], "block")
        self.assertEqual(result["comments"][0]["rule"], "hardcoded-secret")
        self.assertEqual(result["comments"][0]["line"], 2)

    def test_clean_diff_passes(self):
        result = run_review({"diff": CLEAN_DIFF}, FakeLLM(), SETTINGS)
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(result["comments"], [])

    def test_high_scanner_finding_blocks_even_if_llm_is_silent(self):
        payload = {"diff": CLEAN_DIFF, "findings": [
            {"tool": "trivy", "rule": "CVE-2024-0001", "severity": "high", "message": "vulnerable lib"}]}
        result = run_review(payload, FakeLLM(), SETTINGS)
        self.assertEqual(result["verdict"], "block")
        self.assertEqual(result["comments"][0]["source"], "scanner:trivy")

    def test_duplicates_are_removed(self):
        payload = {"diff": SECRET_DIFF, "findings": [
            {"tool": "semgrep", "rule": "hardcoded-secret", "severity": "high",
             "file": "app/db.py", "line": 2, "message": "dup"}]}
        result = run_review(payload, FakeLLM(), SETTINGS)
        self.assertEqual(len(result["comments"]), 1)

    def test_sql_concat_with_inner_quote_is_flagged(self):
        diff = "@@ -1,1 +1,2 @@\n x = 1\n+cur.execute(\"SELECT * FROM t WHERE n = '\" + name + \"'\")\n"
        result = run_review({"diff": diff}, FakeLLM(), SETTINGS)
        self.assertEqual(result["verdict"], "block")
        self.assertEqual(result["comments"][0]["rule"], "sql-injection")

    def test_parameterized_sql_is_not_flagged(self):
        diff = "@@ -1,1 +1,2 @@\n x = 1\n+cur.execute(\"SELECT * FROM t WHERE n = %s\", (name,))\n"
        self.assertEqual(run_review({"diff": diff}, FakeLLM(), SETTINGS)["verdict"], "pass")

    def _rules(self, added_line):
        diff = f"@@ -1,1 +1,2 @@\n x = 1\n+{added_line}\n"
        return [c["rule"] for c in run_review({"diff": diff}, FakeLLM(), SETTINGS)["comments"]]

    def test_new_rules_flag_bugs(self):
        self.assertEqual(self._rules("obj = pickle.loads(blob)"), ["insecure-deserialization"])
        self.assertEqual(self._rules("cfg = yaml.load(text, Loader=yaml.Loader)"), ["insecure-deserialization"])
        self.assertEqual(self._rules("app.run(debug=True)"), ["debug-mode-enabled"])
        self.assertEqual(self._rules("api_key = random.randint(0, 10**9)"), ["weak-randomness"])

    def test_new_rules_ignore_safe_code(self):
        self.assertEqual(self._rules("cfg = yaml.safe_load(text)"), [])
        self.assertEqual(self._rules("cfg = yaml.load(text, Loader=yaml.SafeLoader)"), [])
        self.assertEqual(self._rules("token = secrets.token_hex(16)"), [])
        self.assertEqual(self._rules("delay = random.random()"), [])

    def test_secret_rule_ignores_variable_references(self):
        self.assertEqual(self._rules('VAULT_TOKEN="$(cat /keys/token)"'), [])
        self.assertEqual(self._rules('password="$DH_TOKEN"'), [])
        self.assertEqual(self._rules('password="hunter2-prod"'), ["hardcoded-secret"])

    def test_comments_are_not_flagged(self):
        self.assertEqual(self._rules("# never call eval(x) on user input"), [])
        self.assertEqual(self._rules("x = eval(user_input)  # bad"), ["dangerous-eval"])

    def test_decide_verdict(self):
        self.assertEqual(decide_verdict([]), "pass")
        self.assertEqual(decide_verdict([{"severity": "low"}]), "warn")
        self.assertEqual(decide_verdict([{"severity": "critical"}]), "block")

    def test_parse_handles_wrapped_and_invalid_json(self):
        summary, comments = parse_llm_output('Sure! {"summary":"ok","comments":[{"severity":"HIGH","message":"m"}]} bye')
        self.assertEqual(summary, "ok")
        self.assertEqual(comments[0]["severity"], "high")
        summary, comments = parse_llm_output("not json at all")
        self.assertEqual(comments, [])
        self.assertIn("not json", summary)


class StoreAndUiTests(unittest.TestCase):
    def test_store_keeps_newest_first_and_caps_size(self):
        store = ReviewStore(max_items=2)
        for i in range(3):
            store.add({"i": i})
        self.assertEqual([r["i"] for r in store.recent()], [2, 1])

    def test_ui_shows_version_and_escapes_html(self):
        result = run_review({"diff": SECRET_DIFF, "repo": "<b>x</b>"}, FakeLLM(), SETTINGS)
        page = render_index(SETTINGS, [result])
        self.assertIn("version test", page)
        self.assertNotIn("<b>x</b>", page)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)

    def test_ui_shows_serving_pod(self):
        import socket
        page = render_index(SETTINGS, [])
        self.assertIn(f"Served by pod <code>{socket.gethostname()}</code>", page)

    def test_ui_names_the_ai_engine(self):
        page = render_index(SETTINGS, [], engine="groq:openai/gpt-oss-120b")
        self.assertIn("Groq LLM + rule engine", page)
        self.assertIn("openai/gpt-oss-120b", page)
        self.assertIn("OpenRouter LLM + rule engine", render_index(SETTINGS, [], engine="openrouter:openai/gpt-oss-120b"))
        self.assertIn("Rule engine only", render_index(SETTINGS, [], engine="fake-llm"))

    def test_ui_lists_findings_and_marks_fallback(self):
        result = run_review({"diff": SECRET_DIFF, "repo": "demo/app"}, FakeLLM(), SETTINGS)
        result.update(llm_status="fallback", llm_error="Groq rate limit")
        page = render_index(SETTINGS, [result])
        self.assertIn("hardcoded-secret", page)
        self.assertIn("rules fallback", page)
        self.assertIn("LLM unavailable: Groq rate limit", page)


if __name__ == "__main__":
    unittest.main()
