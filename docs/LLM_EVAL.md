# The AI reviewer: design and evaluation

ReviewOps reviews a diff with three engines:
- **Scanner findings** (Semgrep/Trivy) that come with the request.
- **The rule engine** (`fake-llm`): 9 deterministic security rules. It **always runs**, needs no network and is never rate-limited.
- **An LLM**, selected with `LLM_BACKEND`. The deployed backend is **OpenRouter** with `openai/gpt-oss-120b` (a hosted LLM). **Groq** (the same model on a free tier, used first) and **Ollama** (a local LLM) are also supported.

The code that decides the verdict is in [`app/reviewops/reviewer.py`](../app/reviewops/reviewer.py):

| Comment from | Severity `high`/`critical` | Lower severity |
|---|---|---|
| Rules or scanners | `block` | `warn` |
| LLM | `block` (the LLM can escalate) | advisory only: shown, verdict unchanged |

The LLM can **add** blockers, including bugs the rules have no rule for. It can **never approve** a blocker found by the rules.
Its low/medium remarks don't change the verdict, because that's where its false alarms came from (measured below).

## Running a hosted LLM safely
Both hosted backends share one client (`OpenAICompatibleLLM` in `app/reviewops/llm.py`):
- **Groq**, used first: free, but **100 requests/day and 8,000 tokens/minute** for `gpt-oss-120b`. A day of testing plus one deploy used the whole quota.
- **OpenRouter**, deployed now: pay per token, about **$0.00008 per review** for `gpt-oss-120b` (29 benchmark reviews cost $0.0023), with no daily cap. It's the same model, so the quality results below carry over (re-measured, same scores).

The client is built for quotas and outages:

| Situation | Behaviour |
|---|---|
| Short rate limit (HTTP 429, wait ≤ 30 s) | wait for the time the API gives, then retry (up to 2 times) |
| Daily limit, credit used up (HTTP 402), outage, timeout, bad key, unusable reply | `LLMUnavailable`, and the review is answered by rules + scanners (`llm_status=fallback`, reason in `llm_error`) |
| After a long 429 or a 402 | **circuit breaker:** no calls to the API for up to 15 min; requests go straight to the rules |
| A burst of requests (e.g. load test) | **per-pod budget** (`OPENROUTER_MAX_CALLS_PER_MIN`, default 30; Groq: 5); requests over the budget use the rules |
| Client sends `"mode": "rules"` | rules only, no LLM call (the HPA load test does this) |

So a review **never fails because of the LLM**. Every result, log line and the Kibana panel *"who answered"* show which engine answered (`model`, `llm_status`).
The key comes from Vault (`secret/openrouter`). Jenkins reads it, and Ansible turns it into the Kubernetes Secret `reviewops-llm`. It is never in git, the image or the logs.

## Results

### Main benchmark: 21 cases (12 seeded bugs, 9 clean changes) = the eval gate
| Reviewer | Recall | False-positive rate | Latency / review | Gate (recall ≥ 0.80, FP ≤ 0.20) |
|---|---|---|---|---|
| Rule engine only | 1.00 | 0.00 | < 1 ms | passed |
| `llama3.2:1b` via Ollama (local, CPU) | 1.00* | 1.00 | 4–6 s | failed |
| `qwen2.5-coder:3b` via Ollama (local, CPU) | 0.92 | 0.89 | ~7.5 s | failed |
| `gpt-oss-120b` via Groq, **LLM alone** | 1.00 | 0.22 | ~1 s | failed (2 of 9 clean changes) |
| Groq + rules | 1.00 | 0.00 | ~1 s | passed |
| **OpenRouter + rules (deployed)** | **1.00** | **0.00** | ~2.5 s | **passed** |

\* The 1B model comments on every diff, so its "recall" isn't real detection.

What the numbers say:
- **The local models are not usable as gatekeepers.** llama 1B "corrected a newline" on a README change and reported SQL injection in a parameterized query. qwen 3B blocks eval/shell/SQL correctly, but raises remarks on 8 of 9 clean changes.
- **Groq on its own** finds all 12 bugs with the right rule names and lines. Its only false alarms are two **medium** remarks (c03 "untrusted file access", c09 "expose secret env"). The deployed policy treats those as advisory, so the false-positive rate drops to 0.00 with no loss of recall.
- On this benchmark the combined score equals the rules' score, because every one of these 12 bugs has a matching rule (several cases were written together with their rule). That's why the held-out set below exists.

### Held-out cases: 8 cases (6 bugs with no matching rule, 2 safe look-alikes), `benchmark/heldout/`
| Reviewer | Bugs caught | False alarms |
|---|---|---|
| Rule engine only | **0 / 6** | 0 / 2 |
| Groq + rules | 4 / 6 (path traversal, SSRF, missing authorization, JWT signature check off) | 0 / 2 |
| **OpenRouter + rules** | **4 / 6** (the same four) | 0 / 2 |

- This is the measured value of the AI: on bug classes the rules don't know, recall goes from **0.00 to 0.67**, with no false alarms on the safe versions.
- Misses:
  - **XSS** was missed in one run and caught (`high`) in a rerun. The model isn't fully deterministic even at temperature 0.
  - **Open redirect** was found but rated `medium`, which is advisory under the policy. That's the price of a zero false-positive rate on the main set.
- The held-out set is **not** part of the build-time gate (the rule engine would fail it by design). It measures the LLM.

## How it is evaluated in the pipeline
- **Eval gate, stage 3 (build time):** rule engine, in-process, offline and deterministic. It protects the fallback path every review depends on.
- **Canary evaluation, stage 10:** the live canary pod runs **the LLM + rules**. The benchmark runs with `--delay auto` (2 s between cases for OpenRouter, 13 s for Groq's free tier) and reports how many answers came from the LLM and how many from the fallback (`answered by: ...`).
  - If the LLM is unavailable, the canary still answers through the rules and the log shows a warning.
  - With OpenRouter a canary eval costs about $0.002; with Groq it used 21 of the 100 daily requests.

## Reproduce
```powershell
# rules only (what the build-time gate runs)
./dev.ps1 bench
# LLM + rules: main set and held-out set (needs LLM_BACKEND=openrouter and OPENROUTER_API_KEY in .env; 29 requests, ~$0.002)
./dev.ps1 bench-llm
# local LLMs (optional)
docker compose --profile llm up -d ollama
docker compose exec ollama ollama pull qwen2.5-coder:3b
$env:LLM_BACKEND="ollama"; $env:OLLAMA_URL="http://localhost:11434"; $env:OLLAMA_MODEL="qwen2.5-coder:3b"; ./dev.ps1 bench-llm
```
Measured on 2026-12-14/15 on the project laptop (Groq) and on 2026-12-15 (OpenRouter). LLM latency and outputs vary between runs.
