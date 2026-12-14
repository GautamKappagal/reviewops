#!/usr/bin/env python3
"""Eval gate: measure how well the reviewer catches seeded bugs.

  python benchmark/run_benchmark.py                          # in-process (CI)
  python benchmark/run_benchmark.py --url http://host:8000   # against a running service (canary)
  python benchmark/run_benchmark.py --delay auto             # pace requests when an LLM backend answers

Each result says which engine answered: the configured LLM, or the rule engine when the LLM was
unavailable (llm_status=fallback). The summary counts both, so a quota problem is visible.

Exit code 1 if recall is too low or the false-positive rate is too high.
Uses only the standard library so Jenkins can run it without installing anything.
"""
import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "app"))  # lets this run from a plain checkout


def review_in_process(diff: str) -> dict:
    from reviewops.config import get_settings
    from reviewops.llm import get_llm
    from reviewops.reviewer import run_review
    settings = get_settings()
    return run_review({"diff": diff, "repo": "benchmark/case"}, get_llm(settings), settings)


def review_over_http(base_url: str, diff: str) -> dict:
    req = urllib.request.Request(
        base_url.rstrip("/") + "/review",
        data=json.dumps({"repo": "benchmark/case", "diff": diff}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read().decode())


def backend_name(base_url):
    """Configured backend: from /version of a running service, or from the environment in-process."""
    if base_url:
        with urllib.request.urlopen(base_url.rstrip("/") + "/version", timeout=30) as resp:
            return json.loads(resp.read().decode()).get("model", "?")
    from reviewops.config import get_settings
    from reviewops.llm import get_llm
    return get_llm(get_settings()).name


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", default=str(HERE / "cases"))
    parser.add_argument("--url", help="score a running service instead of the in-process reviewer")
    parser.add_argument("--min-recall", type=float, default=float(os.getenv("MIN_RECALL", "0.8")))
    parser.add_argument("--max-fp", type=float, default=float(os.getenv("MAX_FALSE_POSITIVE_RATE", "0.2")))
    parser.add_argument("--delay", default="0",
                        help="seconds between cases, or 'auto' (0 for the rule engine, 2 s for OpenRouter, "
                             "13 s for Groq: about 5 calls/minute, inside its free-tier token limit)")
    args = parser.parse_args()

    backend = backend_name(args.url)
    # auto: no pause for the rule engine, 13 s for Groq's free tier (8k tokens/min), 2 s for paid APIs
    auto = 0.0 if backend == "fake-llm" else 13.0 if backend.startswith("groq") else 2.0
    delay = auto if args.delay == "auto" else float(args.delay)
    print(f"backend={backend}  delay between cases={delay:.0f}s")

    cases = Path(args.cases)
    labels = {k: v for k, v in json.loads((cases / "labels.json").read_text()).items()
              if not k.startswith("_")}   # keys such as "_about" are notes
    caught = missed = false_alarms = clean_ok = 0
    latencies, answered_by = [], {}

    for n, (case_id, label) in enumerate(sorted(labels.items())):
        if n and delay:
            time.sleep(delay)
        diff = (cases / f"{case_id}.diff").read_text()
        result = review_over_http(args.url, diff) if args.url else review_in_process(diff)
        flagged = result["verdict"] != "pass"
        latencies.append(result.get("latency_ms", 0))
        engine = result.get("model", "?")
        answered_by[engine] = answered_by.get(engine, 0) + 1
        if label["bug"]:
            caught, missed = (caught + 1, missed) if flagged else (caught, missed + 1)
        else:
            false_alarms, clean_ok = (false_alarms + 1, clean_ok) if flagged else (false_alarms, clean_ok + 1)
        note = f"  [{result.get('llm_status')}: {result.get('llm_error')}]" if result.get("llm_status") == "fallback" else ""
        print(f"  {'OK ' if flagged == label['bug'] else 'BAD'} {case_id}: verdict={result['verdict']}"
              f"  ({engine}, {result.get('latency_ms', 0)} ms){note}")

    bugs, cleans = caught + missed, false_alarms + clean_ok
    recall = caught / bugs if bugs else 1.0
    fp_rate = false_alarms / cleans if cleans else 0.0
    mean_ms = sum(latencies) / len(latencies) if latencies else 0
    print(f"answered by: {', '.join(f'{k}={v}' for k, v in sorted(answered_by.items()))}  "
          f"mean latency={mean_ms:.0f} ms")
    if backend != "fake-llm" and answered_by.get(backend, 0) < bugs + cleans:
        print(f"WARNING: {bugs + cleans - answered_by.get(backend, 0)} case(s) were answered by the rule "
              f"fallback, not {backend} (rate limit or outage); the scores mix both engines.")
    print(f"recall={recall:.2f} (min {args.min_recall})  false_positive_rate={fp_rate:.2f} (max {args.max_fp})")

    if recall < args.min_recall or fp_rate > args.max_fp:
        print("EVAL GATE: FAILED")
        return 1
    print("EVAL GATE: PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
