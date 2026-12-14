"""LLM backends. Both return a JSON string: {"summary": str, "comments": [..]}."""
import json
import re
import urllib.request
from typing import Protocol

from .config import Settings
from .diffutil import added_lines

# (rule id, severity, pattern, advice) applied to each ADDED line.
RULES = [
    ("hardcoded-secret", "high",
     # (?![$]) skips shell/template references such as "$DB_PASS" or "$(cat ...)": they are not literals
     re.compile(r"""(?i)(password|passwd|secret|api[_-]?key|token)\s*=\s*['"](?![$])[^'"]{4,}['"]"""),
     "Possible hard-coded credential. Load it from Vault or an environment variable instead."),
    ("dangerous-eval", "high",
     re.compile(r"\b(eval|exec)\s*\("),
     "eval/exec on dynamic input allows code injection. Use a safe parser instead."),
    ("shell-injection", "high",
     re.compile(r"subprocess\.\w+\(.*shell\s*=\s*True|os\.system\("),
     "Running shell commands built from strings risks command injection. Pass an argument list instead."),
    ("sql-injection", "high",
     re.compile(r"""(?i)(["'])\s*(select|insert|update|delete)\b.*?\1\s*\+|\bf["']\s*(select|insert|update|delete)\b[^"']*\{"""),
     "SQL assembled from strings is injectable. Use parameterized queries."),
    ("tls-verify-disabled", "medium",
     re.compile(r"verify\s*=\s*False"),
     "Disabling TLS certificate verification exposes the connection to interception."),
    ("weak-hash", "medium",
     re.compile(r"hashlib\.(md5|sha1)\("),
     "MD5/SHA-1 are weak for security purposes. Use SHA-256 or a password hash such as bcrypt/argon2."),
    ("insecure-deserialization", "high",
     re.compile(r"\b(pickle|marshal)\.loads?\(|\byaml\.load\((?![^)]*SafeLoader)|\byaml\.unsafe_load\("),
     "Deserializing untrusted data can execute arbitrary code. Use json or yaml.safe_load instead."),
    ("debug-mode-enabled", "medium",
     re.compile(r"\.run\(.*\bdebug\s*=\s*True|^\s*DEBUG\s*=\s*True\b"),
     "Debug mode exposes stack traces and an interactive debugger. Keep it off outside local development."),
    ("weak-randomness", "medium",
     re.compile(r"(?i)(token|password|secret|otp|nonce|salt|key)\w*\s*=.*\brandom\.(random|randint|choice|choices|randrange|getrandbits)\("),
     "The random module is predictable. Use the secrets module for tokens, passwords and keys."),
]

COMMENT_PREFIXES = ("#", "//", "--", "/*")


def is_comment(text: str) -> bool:
    return text.lstrip().startswith(COMMENT_PREFIXES)


class LLMClient(Protocol):
    name: str

    def complete(self, prompt: str, diff: str) -> str: ...


class FakeLLM:
    """Deterministic rule-based stand-in. Used for CI, tests and the benchmark."""

    name = "fake-llm"

    def complete(self, prompt: str, diff: str) -> str:
        comments = []
        for added in added_lines(diff):
            if is_comment(added.text):  # a comment that merely names a risky call is not a bug
                continue
            for rule, severity, pattern, advice in RULES:
                if pattern.search(added.text):
                    comments.append({
                        "file": added.file, "line": added.line, "severity": severity,
                        "rule": rule, "message": advice, "source": "llm",
                    })
        if comments:
            summary = f"Found {len(comments)} potential issue(s) in the changed lines."
        else:
            summary = "No issues found in the changed lines."
        return json.dumps({"summary": summary, "comments": comments})


class OllamaLLM:
    """Talks to a local Ollama server (https://ollama.com)."""

    def __init__(self, url: str, model: str, timeout: int = 120):
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.name = f"ollama:{model}"

    def complete(self, prompt: str, diff: str) -> str:
        payload = json.dumps({
            "model": self.model, "prompt": prompt, "stream": False,
            "format": "json", "options": {"temperature": 0},
        }).encode()
        req = urllib.request.Request(
            f"{self.url}/api/generate", data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode())["response"]


class GroqLLM:
    """Hosted LLM backend using Groq's OpenAI-compatible API."""

    def __init__(self, api_key: str, model: str, timeout: int = 90):
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.url = "https://api.groq.com/openai/v1/chat/completions"
        self.name = f"groq:{model}"

    def complete(self, prompt: str, diff: str) -> str:
        if not self.api_key:
            raise RuntimeError("GROQ_API_KEY is not configured")

        system_prompt = """
            You are an experienced security-focused code reviewer.

            Review the supplied code diff and identify genuine security
            vulnerabilities introduced by the changes.

            Return ONLY valid JSON in this structure:
            {
            "summary": "Brief review summary",
            "comments": [
                {
                "file": "filename",
                "line": 1,
                "severity": "low|medium|high|critical",
                "rule": "short-rule-name",
                "message": "Explanation and suggested remediation"
                }
            ]
            }

            Severity classification:
            - critical: Severe vulnerabilities with a direct and significant impact.
            - high: Significant security vulnerabilities with clear potential impact.
            - medium: Meaningful security weaknesses requiring attention.
            - low: Minor security concerns with limited impact.

            Reviewing guidelines:

            1. Only report issues supported by concrete evidence in the
            supplied code. Do not invent vulnerabilities.

            2. Do not report missing input validation unless it creates
            a demonstrable security or correctness problem.

            3. Do not flag MD5 or SHA1 when used exclusively for
            non-security purposes such as cache keys or checksums.

            4. MD5 and SHA1 must be considered serious weaknesses when
            used for password hashing or security-sensitive operations.

            5. Do not assume code runs in production unless the diff
            or supplied context establishes that.

            6. Debug mode should generally be medium severity unless
            there is evidence of production exposure or another
            concrete security risk.

            7. Do not classify ordinary reliability, maintainability,
            or code-quality suggestions as security vulnerabilities.

            8. Do not flag safe SQL queries using parameterized
            statements.

            9. Do not flag dangerous functions merely because they
            appear in comments or documentation.

            10. Distinguish between actual user-controlled input and
                values that are trusted or hardcoded.

            11. Prefer returning an empty comments array over
                reporting speculative findings.

            12. For every finding, identify the specific affected
                line and explain the security impact.

            13. Do not exaggerate severity. Assign the lowest severity
                that accurately represents the demonstrated risk.

            If no genuine security issues are found, return an empty
            comments array and a brief positive summary.
        """

        payload = json.dumps({
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt
                },
                {
                    "role": "user",
                    "content": prompt
                }
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"}
        }).encode()

        req = urllib.request.Request(
            self.url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": "ReviewOps/1.0"
            }
        )

        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            result = json.loads(resp.read().decode())

        return result["choices"][0]["message"]["content"]

def get_llm(settings: Settings) -> LLMClient:
    if settings.llm_backend == "ollama":
        return OllamaLLM(settings.ollama_url, settings.ollama_model)

    if settings.llm_backend == "groq":
        return GroqLLM(settings.groq_api_key, settings.groq_model)

    return FakeLLM()