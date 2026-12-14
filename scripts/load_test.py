#!/usr/bin/env python3
"""HPA demo load generator (standard library only).

  python scripts/load_test.py <review-url> <seconds> <threads>

Requests use mode "rules" (rule engine only), so the test never calls the LLM (no API cost or quota).

From Windows the LoadBalancer path is the bottleneck (~12 req/s), so for a real scale-up run
it from the Jenkins container, which is on the cluster network:

  docker compose cp scripts/load_test.py jenkins:/tmp/load_test.py
  docker compose exec jenkins sh -c \
    "for p in 1 2 3 4; do python3 /tmp/load_test.py http://desktop-control-plane:30080/review 180 16 & done; wait"
  kubectl -n reviewops get hpa -w      # 2 -> 5 pods within ~30 s (tested 2026-12-13)
"""
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

URL, SECONDS, WORKERS = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
DIFF = "@@ -1,1 +1,80 @@\n x = 1\n" + "".join(
    f"+value_{i} = transform(records[{i}], scale={i}) + offset_{i}\n" for i in range(80))
# mode "rules": the load test exercises the CPU-bound path that the HPA scales on. It must not send
# tens of thousands of requests to the hosted LLM (free tier: 100 requests/day).
BODY = json.dumps({"repo": "demo/load-test", "pr_number": 99, "diff": DIFF, "mode": "rules"}).encode()


def worker(deadline):
    ok = fail = 0
    while time.time() < deadline:
        req = urllib.request.Request(URL, data=BODY, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                r.read()
                ok += 1
        except Exception:
            fail += 1
    return ok, fail


deadline = time.time() + SECONDS
with ThreadPoolExecutor(WORKERS) as pool:
    results = list(pool.map(worker, [deadline] * WORKERS))
ok = sum(r[0] for r in results)
fail = sum(r[1] for r in results)
print(f"requests ok={ok} failed={fail} rate={ok / SECONDS:.0f}/s")
