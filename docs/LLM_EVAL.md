# Reviewer backends: rule engine vs. local LLMs

ReviewOps has two interchangeable reviewer backends (`app/reviewops/llm.py`), selected with `LLM_BACKEND`:

| Backend | What it is | Used by |
|---|---|---|
| `fake` (default, reported as `fake-llm`) | Deterministic rule engine: 9 security rules applied to the added lines of the diff | CI tests, the eval gate, the canary eval and the Kubernetes deployment |
| `ollama` | A local LLM served by [Ollama](https://ollama.com), sent the prompt in `app/reviewops/prompts/v1.txt` and asked for JSON comments | Optional; measured below, not deployed |

Both feed the same policy in `reviewer.py`: any `high`/`critical` comment means `block`, any other comment means `warn`, and no comments means `pass`.
The benchmark counts a case as *flagged* when the verdict is not `pass`.

## Results (21 labelled cases: 12 seeded bugs, 9 clean changes; 2026-12-14, CPU only, latency varies between runs)

| Backend | Recall | False-positive rate | Mean latency / review | Eval gate (recall ≥ 0.80, FP ≤ 0.20) |
|---|---|---|---|---|
| Rule engine (`fake-llm`) | **1.00** | **0.00** | < 1 ms | **PASSED** |
| `llama3.2:1b` | 1.00 | 1.00 | 4–6 s | FAILED |
| `qwen2.5-coder:3b` | 0.92 | 0.89 | ~7.5 s | FAILED |

What the LLMs did:
- **llama3.2:1b** comments on every diff, so every verdict is `warn`. Its 1.00 recall is not real detection. On the pickle case its only comment was about a docstring; on a README-only change it "corrected a newline". It also reported SQL injection in a correctly parameterized query.
- **qwen2.5-coder:3b** is clearly better: it blocks the eval, shell and SQL-injection cases with `high` severity. It misses `os.system` (b10), still adds low-severity remarks to 8 of 9 clean changes, and wrongly blocks `ast.literal_eval` (c08).

## What this means
- **The eval gate works.** Swapping in either model would be stopped by the gate before reaching users, because both produce far too many false alarms for a review tool that can fail builds.
- **Why the rule engine is deployed:** it is deterministic (same diff → same verdict, which CI needs), runs in under a millisecond (the HPA test reached about 240 reviews/s), and needs no GPU.
- **The benchmark is not neutral toward the rule engine.** Several cases were added together with the rule that catches them, so the rule engine's perfect score shows coverage of the known bug classes, not general review ability. The LLMs are not tuned to these cases at all.
- **Possible next step:** a hybrid in which the rules decide the verdict and an LLM adds explanations only, never changing the verdict. Another option is to only let LLM comments of medium severity or above count. Either change must pass the same gate.

## Reproduce
```powershell
docker compose --profile llm up -d ollama
docker compose exec ollama ollama pull llama3.2:1b          # or qwen2.5-coder:3b
./dev.ps1 bench-llm                                         # uses OLLAMA_MODEL, default llama3.2:1b
$env:OLLAMA_MODEL = "qwen2.5-coder:3b"; ./dev.ps1 bench-llm
```
The benchmark exits with code 1 when the gate fails; that is expected for both models.
