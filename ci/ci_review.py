#!/usr/bin/env python3
"""ReviewOps reviews its own changes in CI.

  python3 ci/ci_review.py --diff change.diff [--semgrep semgrep.json] [--out review.json] [--enforce]

Semgrep findings on the changed files are passed to the reviewer as scanner
findings, so they show up next to the model's comments and count toward the
verdict. With --enforce, a 'block' verdict exits 1 (fails the build).
Standard library only, so Jenkins can run it without installing anything.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

SEMGREP_SEVERITY = {"ERROR": "high", "WARNING": "medium", "INFO": "low"}


def semgrep_findings(report: dict, changed_files: set) -> list:
    findings = []
    for r in report.get("results", []):
        path = r.get("path", "").removeprefix("./")
        if changed_files and path not in changed_files:
            continue  # only comment on files this change touches
        extra = r.get("extra", {})
        findings.append({
            "tool": "semgrep",
            "rule": r.get("check_id", "semgrep").rsplit(".", 1)[-1],
            "severity": SEMGREP_SEVERITY.get(str(extra.get("severity", "")).upper(), "medium"),
            "message": " ".join(str(extra.get("message", "")).split())[:300],
            "file": path,
            "line": r.get("start", {}).get("line"),
        })
    return findings


def changed_files_in(diff: str) -> set:
    return {line[6:].strip() for line in diff.splitlines() if line.startswith("+++ b/")}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--diff", required=True)
    parser.add_argument("--semgrep")
    parser.add_argument("--out", default="review.json")
    parser.add_argument("--repo", default="reviewops")
    parser.add_argument("--enforce", action="store_true", help="exit 1 when the verdict is 'block'")
    args = parser.parse_args()

    from reviewops.config import get_settings
    from reviewops.llm import get_llm
    from reviewops.reviewer import run_review

    diff = Path(args.diff).read_text(encoding="utf-8", errors="replace")
    if not diff.strip():
        print("No changes to review (empty diff). Verdict: pass")
        Path(args.out).write_text(json.dumps({"verdict": "pass", "comments": []}, indent=2))
        return 0

    findings = []
    if args.semgrep and Path(args.semgrep).exists():
        findings = semgrep_findings(json.loads(Path(args.semgrep).read_text()), changed_files_in(diff))

    settings = get_settings()
    result = run_review({"diff": diff, "repo": args.repo, "findings": findings}, get_llm(settings), settings)
    Path(args.out).write_text(json.dumps(result, indent=2))

    print(f"Verdict: {result['verdict']}  ({len(result['comments'])} comment(s), "
          f"{len(findings)} from Semgrep)  model={result['model']} prompt={result['prompt_version']}")
    for c in result["comments"]:
        print(f"  [{c['severity']:8}] {c['source']:16} {c['file'] or '-'}:{c['line'] or '-'}  {c['rule']}: {c['message']}")

    if args.enforce and result["verdict"] == "block":
        print("CODE REVIEW: BLOCKED (fix the high/critical issues above)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
