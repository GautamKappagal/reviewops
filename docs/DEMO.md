# Demo script (about 12 minutes)

## Before the demo
- [ ] Docker Desktop running with Kubernetes enabled; `kubectl get nodes` shows `desktop-control-plane Ready`
- [ ] `docker compose up -d` (Jenkins :8090, Vault :8200, auto-unsealed by `vault-init`)
- [ ] ngrok tunnel up in WSL: `/snap/bin/ngrok http 8090`; GitHub → Settings → Webhooks shows a green tick
- [ ] App at http://localhost:30080 and Kibana at http://localhost:5601 both load
- [ ] Browser tabs open: GitHub PR page, Jenkins job `reviewops`, Docker Hub `aishdocked/reviewops`, app, Kibana dashboard
- [ ] Send a few reviews so the dashboard isn't empty (see step 6)

## 1. The problem and the app (2 min)
Open http://localhost:30080: the status page shows the version (= Jenkins build number), **"Served by pod ..."** and, per review, the **Engine** that answered.
- Send a diff with a **path traversal** (`open(os.path.join(BASE, request.args["name"]))`). The rules have no rule for it; the **LLM** (`gpt-oss-120b` via OpenRouter) finds it → `block`, with an explanation. The Engine chip says **AI + rules** (`openrouter:openai/gpt-oss-120b + rules`).
- Send a diff with a hardcoded key → `block` from the **rule engine** (deterministic, no LLM needed).
- Explain the policy: the LLM can add blockers but never approve one, its low/medium remarks are advisory, and if the LLM is rate-limited or down the rules answer (`llm_status: fallback`). Show the numbers in `docs/LLM_EVAL.md` (held-out bugs: rules 0/6, Groq + rules 4/6).

## 2. A code change → automatic deploy (4 min) — *mandatory requirement*
1. On a branch, make a visible change (e.g. a line of text in `app/reviewops/ui.py`), push, open a PR and merge it into `main`.
2. Jenkins starts on its own: "Started by GitHub push". Walk through the **stage view**:
   tests → eval gate → self code review (Semgrep + ReviewOps) → build → Trivy → push → cluster setup → canary → **canary eval** → promote.
3. Docker Hub shows the new tag `aishdocked/reviewops:<build>`.
4. Refresh http://localhost:30080: the new version number and the new text are there.

## 3. Live patching with zero downtime (1 min)
While the promote stage runs, keep a probe loop going and show it never fails:
```powershell
while ($true) { try { (Invoke-WebRequest http://localhost:30080/health -UseBasicParsing).StatusCode } catch { "FAIL" }; Start-Sleep -Milliseconds 300 }
```
```bash
kubectl -n reviewops rollout status deploy/reviewops
```
Refreshing the page shows different pod names (load balancing across replicas).

## 4. Quality gates that block bad changes (2 min) — *innovation*
- **Eval gate:** show `benchmark/cases` + `labels.json` (21 labelled diffs), and the gate log line `recall 1.00, FP rate 0.00`. A model or prompt change that misses bugs fails the build.
- **Canary eval:** the same benchmark is run against the *live* canary pod before promotion. On failure the canary is discarded and stable keeps serving.
- **Self code review:** the pipeline reviews its own diff. It once blocked our change (a risky call named in a comment), which led to a rule fix.
- **Trivy:** the build fails on fixable CRITICAL CVEs.

## 5. Vault (1 min) — *advanced*
Show that Jenkins has no Docker Hub password: only a `vault-jenkins-token` credential, which can read just `secret/dockerhub`.
In the build log: `withVault` → `docker login --password-stdin` with a throwaway config. Vault data survives restarts and is unsealed by `vault-init`.

## 6. HPA autoscaling (2 min) — *advanced*
```bash
kubectl -n reviewops get hpa -w                                    # terminal 1
python scripts/load_test.py http://localhost:30080/review 120 32   # terminal 2
```
Replicas go 2 → 5 within about 30 s, then back to 2 after the cool-down (about 5 min).

## 7. Logs in ELK (1 min) — *mandatory requirement*
Kibana → Dashboards → **ReviewOps - review activity**: reviews over time, verdict split, latency, versions, repos, the latest reviews, and **who answered** (LLM vs rule fallback vs rules on request).
Point out that the reviews from steps 1 and 6 appear, tagged with the app version that served them.

## 8. Ansible roles (30 s) — *advanced*
`ansible/roles/`: `app_deploy` (stable/canary/promote/discard) and `k8s_cluster` (metrics-server) run on every build; `elk` deploys logging + the dashboard; `docker`, `jenkins`, `vault` check and repair the platform (e.g. the Vault role confirms Jenkins' token can read only the Docker Hub secret). Run `site.yml` once to show all roles passing with `changed=0`.

---

## Screenshot checklist for the report
| # | Screenshot | Where |
|---|---|---|
| 1 | Architecture diagram | README (mermaid) |
| 2 | GitHub webhook with a green tick + recent deliveries | GitHub → Settings → Webhooks |
| 3 | Jenkins build "Started by GitHub push" | Jenkins build page |
| 4 | Jenkins stage view, all stages green | Jenkins job page |
| 5 | Eval gate output (recall / FP rate) | Console output, stage "Eval gate" |
| 6 | Self code review verdict + a blocked build (red) | Console output |
| 7 | Trivy summary | Console output, stage "Trivy" |
| 8 | Docker Hub tags | hub.docker.com → aishdocked/reviewops → Tags |
| 9 | Vault UI: `secret/dockerhub` (values hidden) + policy | http://localhost:8200 |
| 10 | Jenkins credentials list (no Docker Hub password) | Manage Jenkins → Credentials |
| 11 | `kubectl -n reviewops get all` | terminal |
| 12 | App page before / after a change (version + pod name) | http://localhost:30080 |
| 13 | Rollout + probe loop with no failures | terminal |
| 14 | HPA scaling 2 → 5 | `kubectl get hpa -w` |
| 15 | Kibana dashboard | http://localhost:5601 |
| 16 | Kibana Discover with a review document | Kibana → Discover → `reviewops` |
