"""Reviewer backends. Each returns a JSON string: {"summary": str, "comments": [..]}.

  fake    deterministic rule engine (FakeLLM): CI, tests, and the fallback for the others
  ollama  local LLM through Ollama
  openrouter  hosted LLM through OpenRouter's OpenAI-compatible API (the deployed backend)
  groq        hosted LLM through Groq's OpenAI-compatible API (free tier; the previous deployed backend)

A backend that cannot answer raises LLMUnavailable; reviewer.run_review then falls back to the rules.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Optional, Protocol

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


class LLMUnavailable(RuntimeError):
    """The LLM could not answer (no key, rate limit, network error, unusable reply)."""


_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_duration(text: Optional[str]) -> Optional[float]:
    """Seconds from a Retry-After value ("12") or a Groq reset header ("46.087s", "7h26m24s", "250ms")."""
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    parts = _DURATION.findall(text)
    return sum(float(value) * _UNITS[unit] for value, unit in parts) if parts else None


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


class OpenAICompatibleLLM:
    """Hosted LLM behind an OpenAI-compatible /chat/completions API (OpenRouter, Groq).

    Hosted APIs have quotas and outages, so:
      - a per-process budget (max_calls_per_min) stops bursts such as a load test from using up the quota;
      - HTTP 429 with a short wait is retried; a long wait (daily limit) or HTTP 402 (credits used up)
        opens a circuit breaker so later requests go straight to the rule engine;
      - every failure is raised as LLMUnavailable, so the review falls back to the rules.
    Subclasses set the provider name, URL and key variable.
    """

    PROVIDER = "LLM provider"     # for messages, e.g. "OpenRouter rate limit"
    PREFIX = "llm"                # engine name prefix, e.g. "openrouter:openai/gpt-oss-120b"
    KEY_ENV = "LLM_API_KEY"
    URL = ""
    EXTRA_HEADERS: dict = {}
    MAX_CIRCUIT_SECONDS = 900   # re-probe the provider at least every 15 minutes

    def __init__(self, api_key: str, model: str, timeout: int = 60, max_calls_per_min: int = 5,
                 max_retry_wait: float = 30.0, retries: int = 2, opener=None, sleep=time.sleep,
                 clock=time.monotonic):
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.url = self.URL
        self.name = f"{self.PREFIX}:{model}"
        self.max_calls_per_min = max_calls_per_min
        self.max_retry_wait = max_retry_wait
        self.retries = retries
        self._open = opener or urllib.request.urlopen
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._recent_calls = []      # monotonic timestamps of calls in the last 60 s
        self._open_until = 0.0       # circuit breaker: no provider calls before this time

    def _take_budget(self) -> None:
        with self._lock:
            now = self._clock()
            if now < self._open_until:
                raise LLMUnavailable(f"{self.PROVIDER} paused for {self._open_until - now:.0f}s after a rate limit")
            self._recent_calls = [t for t in self._recent_calls if now - t < 60]
            if len(self._recent_calls) >= self.max_calls_per_min:
                raise LLMUnavailable(f"local budget of {self.max_calls_per_min} {self.PROVIDER} calls/minute reached")
            self._recent_calls.append(now)

    def _pause(self, seconds: float) -> None:
        with self._lock:
            self._open_until = max(self._open_until, self._clock() + min(seconds, self.MAX_CIRCUIT_SECONDS))

    def complete(self, prompt: str, diff: str) -> str:
        if not self.api_key:
            raise LLMUnavailable(f"{self.KEY_ENV} is not configured")
        self._take_budget()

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
                "User-Agent": "ReviewOps/1.0",
                **self.EXTRA_HEADERS,
            }
        )

        for attempt in range(self.retries + 1):
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    result = json.loads(resp.read().decode())
                return result["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as err:
                if err.code == 429:
                    wait = (parse_duration(err.headers.get("retry-after"))
                            or parse_duration(err.headers.get("x-ratelimit-reset-tokens")) or 5.0)
                    if wait <= self.max_retry_wait and attempt < self.retries:
                        self._sleep(wait)          # per-minute token limit: wait it out and retry
                        continue
                    self._pause(wait)              # daily limit or repeated 429: stop calling the provider for now
                    raise LLMUnavailable(f"{self.PROVIDER} rate limit (retry in {wait:.0f}s)") from err
                if err.code == 402:
                    self._pause(self.MAX_CIRCUIT_SECONDS)   # no credits left: don't hammer the API
                    raise LLMUnavailable(f"{self.PROVIDER}: out of credits (HTTP 402)") from err
                if err.code >= 500 and attempt < self.retries:
                    self._sleep(2.0)
                    continue
                raise LLMUnavailable(f"{self.PROVIDER} returned HTTP {err.code}") from err
            except (urllib.error.URLError, TimeoutError, OSError) as err:
                raise LLMUnavailable(f"{self.PROVIDER} unreachable ({err.__class__.__name__})") from err
            except (KeyError, IndexError, TypeError, ValueError) as err:
                raise LLMUnavailable(f"unexpected response from {self.PROVIDER}") from err
        raise LLMUnavailable(f"{self.PROVIDER} did not answer after retries")


class OpenRouterLLM(OpenAICompatibleLLM):
    """OpenRouter (the deployed backend): one API key for many hosted models, pay per token.

    We use openai/gpt-oss-120b, the same model evaluated on Groq, at about $0.0003 per review and
    without Groq's 100-requests-a-day cap. HTTP 402 means the key's credit is used up.
    """

    PROVIDER = "OpenRouter"
    PREFIX = "openrouter"
    KEY_ENV = "OPENROUTER_API_KEY"
    URL = "https://openrouter.ai/api/v1/chat/completions"
    EXTRA_HEADERS = {"X-Title": "ReviewOps"}   # app name shown in OpenRouter's usage log


class GroqLLM(OpenAICompatibleLLM):
    """Groq's free tier (openai/gpt-oss-120b: 100 requests/day, 8,000 tokens/minute). Optional backend."""

    PROVIDER = "Groq"
    PREFIX = "groq"
    KEY_ENV = "GROQ_API_KEY"
    URL = "https://api.groq.com/openai/v1/chat/completions"


def get_llm(settings: Settings) -> LLMClient:
    if settings.llm_backend == "ollama":
        return OllamaLLM(settings.ollama_url, settings.ollama_model)

    if settings.llm_backend == "openrouter":
        return OpenRouterLLM(settings.openrouter_api_key, settings.openrouter_model,
                             max_calls_per_min=settings.openrouter_max_calls_per_min)

    if settings.llm_backend == "groq":
        return GroqLLM(settings.groq_api_key, settings.groq_model,
                       max_calls_per_min=settings.groq_max_calls_per_min)

    return FakeLLM()
