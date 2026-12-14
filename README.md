# ReviewOps

**A grounded AI code-review service, delivered through a DevSecOps pipeline.**
CSE 816 Software Production Engineering, final project. Domain: **AIOps / DevSecOps**.

ReviewOps takes a unified diff, plus optional scanner findings, and returns a verdict (`pass` / `warn` / `block`) with comments tied to file and line.
Each review combines a **hosted LLM (Groq, `openai/gpt-oss-120b`)** with a **deterministic rule engine** that always runs and takes over when the LLM is rate-limited or down.
The verdict policy lives in code: a high or critical finding always blocks. The LLM can add blockers the rules don't know about, but it can never approve one (see [The AI reviewer](#the-ai-reviewer)).
Around it sits the full pipeline the course asks for, **GitHub → Jenkins → Docker Hub → Ansible → Kubernetes → ELK**, with Vault for secrets.
On every merge to `main`, the new version is tested, scanned, deployed as a canary, **evaluated on a benchmark while live**, and only then promoted, with zero downtime.

```mermaid
flowchart LR
  dev[Developer] -->|PR merged to main| gh[GitHub]
  gh -->|webhook via ngrok| jk[Jenkins]
  subgraph CI [Jenkins pipeline]
    t[Unit tests] --> eg[Eval gate<br/>21-case benchmark] --> cr[Self code review<br/>Semgrep + ReviewOps] --> b[Build image] --> tv[Trivy scan] --> p[Push]
  end
  jk --> t
  vault[(Vault)] -.->|Docker Hub creds| p
  vault -.->|Groq API key| cn
  p --> hub[(Docker Hub<br/>aishdocked/reviewops)]
  p --> cs[Ansible: cluster setup] --> cn[Ansible: deploy canary] --> ce[Canary eval<br/>benchmark vs live pod] --> pr[Ansible: promote<br/>rolling update]
  hub -.-> k8s
  pr --> k8s[Kubernetes<br/>Deployment + HPA 2..5]
  k8s <-->|review: LLM + rules| groq[(Groq API<br/>gpt-oss-120b)]
  k8s -->|JSON logs| fb[Filebeat] --> ls[Logstash] --> es[(Elasticsearch)] --> kb[Kibana dashboard]
```

## How it meets the course requirements
| Requirement | How |
|---|---|
| Version control | Git + GitHub: feature branch `ci-pipeline-setup` → pull request → `main` |
| CI/CD | Jenkins declarative pipeline (`Jenkinsfile`), **GitHub hook trigger** (webhook through an ngrok tunnel) |
| Automated tests | `pytest` unit and API tests, plus the **eval gate**: recall ≥ 0.8 and false-positive rate ≤ 0.2 on 21 seeded-bug and clean diffs |
| Containerization | Multi-stage `app/Dockerfile` (`unit-test`, `eval-gate`, `runtime`); Docker Compose runs Jenkins, Vault and the app |
| Push to Docker Hub | `aishdocked/reviewops:<build>` and `:latest`. Credentials come from **Vault**, never stored in Jenkins. |
| Configuration management | Ansible playbooks and **roles**: `app_deploy` (namespace, Deployment, Service, HPA, canary/promote/discard), `k8s_cluster` (metrics-server), `elk` (ELK stack + dashboard import), plus platform roles `docker`, `jenkins`, `vault` (below) |
| Orchestration and scaling | Kubernetes (Docker Desktop), **HPA** with 2–5 replicas at a 60% CPU target |
| Live patching | Rolling update with `maxUnavailable: 0` plus readiness probes: **0 failed requests** during a rollout |
| Monitoring and logging | App emits structured JSON logs → Filebeat → Logstash → Elasticsearch → **Kibana dashboard** (stored as code) |
| Security (DevSecOps) | Vault (read-only scoped token), Trivy image scan (fails on fixable CRITICAL CVEs), Semgrep, the service reviewing its own changes, non-root container, no secrets in git |

## The pipeline (`Jenkinsfile`)
| # | Stage | Fails the build when |
|---|---|---|
| 1 | Checkout | — |
| 2 | Unit tests (`docker build --target unit-test`) | any test fails |
| 3 | Eval gate (`--target eval-gate`) | recall < 0.8 or false-positive rate > 0.2 on `benchmark/cases` |
| 4 | Code review: Semgrep findings + the diff of the change are fed to ReviewOps itself (`ci/ci_review.py`) | the verdict is `block` |
| 5 | Build runtime image (tag = build number) | — |
| 6 | Trivy scan | a CRITICAL CVE with a fix available (HIGH is reported only) |
| 7 | Push to Docker Hub (credentials from Vault, throwaway `DOCKER_CONFIG`) | push fails |
| 8 | Cluster setup (Ansible `k8s_cluster`, idempotent) | — |
| 9 | Deploy canary (Ansible: 1 pod of the new image behind its own Service) | the pod isn't ready |
| 10 | **Canary eval**: the benchmark runs against the live canary | the canary misses the thresholds → canary discarded |
| 11 | Promote (Ansible: zero-downtime rolling update, canary removed) | — |

`DEPLOY` (default `true`) controls stages 8–11. Any failure after the canary is created removes it again (`post { failure }`).

## Repository layout
```
reviewops/
├── Jenkinsfile                 pipeline above
├── docker-compose.yml          Jenkins (:8090 via JENKINS_PORT), Vault (:8200) + vault-init, reviewer (:8000), optional Ollama
├── dev.ps1  Makefile           dev tasks on Windows (PowerShell) and Linux/macOS (make)
├── app/
│   ├── Dockerfile              stages: base, unit-test, eval-gate, runtime (non-root, healthcheck)
│   ├── reviewops/              FastAPI app: main.py, reviewer.py (policy), llm.py (rules, Groq, Ollama),
│   │                           diffutil.py, ui.py (status page), logging_setup.py (JSON logs), prompts/v1.txt
│   └── tests/                  unit + API tests
├── benchmark/                  run_benchmark.py (eval gate, in-process or --url) + 21 labelled cases; heldout/ (8 cases the rules can't catch)
├── ci/ci_review.py             Semgrep JSON → findings → ReviewOps review of the change
├── vault/                      bootstrap.sh (init/unseal/policy/token), set-dockerhub.sh, set-groq.sh, read-only policy
├── jenkins/                    Jenkins image: docker CLI + buildx, Ansible + kubernetes.core, kubectl, plugins
├── ansible/
│   ├── deploy.yml              -e deploy_mode=stable|canary|promote|discard
│   ├── site.yml                platform roles: docker, k8s_cluster, jenkins, vault (+ elk with --tags elk)
│   └── roles/                  app_deploy, k8s_cluster, elk, docker, jenkins, vault
├── elk/
│   ├── k8s/elk-stack.yaml      Elasticsearch, Logstash, Kibana, Filebeat DaemonSet
│   └── kibana/reviewops-dashboard.ndjson   dashboard as code
└── scripts/load_test.py        HPA load generator
```

## How to run (with Groq)
The deployed reviewer is **Groq `openai/gpt-oss-120b` + the rule engine**. `fake` (rules only) and `ollama` remain as settings for offline tests and experiments.

### Prerequisites
- Windows 11 (or Linux/macOS) with **Docker Desktop**, and **Kubernetes enabled** in its settings (context `docker-desktop`)
- Git, Python 3.11+ (only for local tests), ngrok (for the GitHub webhook)
- Accounts: Docker Hub (an access token with Read & Write) and **Groq** (a free API key from https://console.groq.com/keys)

### 1. Configure
```powershell
git clone https://github.com/GautamKappagal/reviewops.git; cd reviewops
copy .env.example .env
```
Edit `.env`:
- `DOCKERHUB_USER`
- `JENKINS_PORT` (e.g. `8090` if 8080 is taken)
- `VAULT_JENKINS_TOKEN` (any random string)
- `LLM_BACKEND=groq` and `GROQ_API_KEY=<your key>` (used only by the local dev service on :8000; `.env` is gitignored)

### 2. Start the platform (Jenkins, Vault with auto-unseal, dev reviewer)
```powershell
docker compose up -d --build
docker compose logs vault-init          # expect "vault-init: ready"
```

### 3. Store the secrets in Vault (hidden prompts, nothing in shell history)
```powershell
docker compose exec vault sh /scripts/set-dockerhub.sh   # Docker Hub username + access token
docker compose exec vault sh /scripts/set-groq.sh        # Groq API key
docker compose restart vault-init; docker compose logs vault-init   # expect "secret/groq present"
```
Store the Groq key **before** the first deploy: the deploy stages read it from Vault and fail if it's missing.

### 4. One-time Jenkins setup (http://localhost:8090)
- **Credentials:**
  - `vault-jenkins-token`: type *Vault Token Credential*, value = `VAULT_JENKINS_TOKEN`
  - `kubeconfig`: type *Secret file*, the `docker-desktop` kubeconfig with `server: https://desktop-control-plane:6443`
- **Job `reviewops`:** *Pipeline from SCM*, this repo, branch `*/main`, script path `Jenkinsfile`, trigger "GitHub hook trigger for GITScm polling".

### 5. Webhook
Run `ngrok http 8090` (keep it running), then add `<ngrok-url>/github-webhook/` as a push webhook in the GitHub repo settings.

### 6. Deploy
Merge a pull request into `main` (or click **Build Now**). The pipeline tests, builds, scans and pushes the image. It then sets up the cluster (metrics-server), deploys a canary with the Groq key from Vault (Kubernetes Secret `reviewops-llm`), evaluates the live canary and promotes it. That takes about 6–7 minutes, mostly the Groq evaluation paced for the free tier. The first run also needs ELK: `ansible-playbook site.yml --tags elk` (see [Running Ansible by hand](#running-ansible-by-hand)).

### 7. Check that it works
```powershell
curl.exe -s localhost:30080/version
# {"app_version":"<build>","prompt_version":"v1","model":"groq:openai/gpt-oss-120b"}
```
Open http://localhost:30080. The status page shows the **AI engine** (Groq LLM + rule engine), verdict and engine statistics, recent reviews with expandable findings, and a **Try a review** box. Click **Path traversal (AI finds it)**, then **Review**: the verdict is `block`, with a `path-traversal` finding from source `llm` (no rule exists for it).

From a shell:
```powershell
$diff = "diff --git a/app/files.py b/app/files.py`n--- a/app/files.py`n+++ b/app/files.py`n@@ -1,2 +1,4 @@`n import os`n+name = request.args['name']`n+data = open(os.path.join('/srv/uploads', name)).read()`n"
Invoke-RestMethod localhost:30080/review -Method Post -ContentType application/json -Body (@{repo='demo/app'; pr_number=7; diff=$diff} | ConvertTo-Json) |
  Select-Object verdict, model, llm_status, latency_ms
```
Expected: `block`, `groq:openai/gpt-oss-120b`, `ok`, about 1000 ms. If the free-tier quota is used up, `llm_status` is `fallback` and the rules answer.

### Local development
```powershell
./dev.ps1 venv; ./dev.ps1 test      # unit + API tests (offline, rules backend)
./dev.ps1 bench                     # eval gate on the rule engine: "EVAL GATE: PASSED"
./dev.ps1 bench-llm                 # main + held-out benchmark against Groq on :8000 (uses ~29 Groq requests)
```

| What | URL |
|---|---|
| ReviewOps (Kubernetes, LoadBalancer) | http://localhost:30080 |
| Kibana dashboard "ReviewOps - review activity" | http://localhost:5601 |
| Jenkins | http://localhost:8090 |
| Vault | http://localhost:8200 |
| ReviewOps (Compose, dev copy) | http://localhost:8000 |

## Ansible roles
| Role | Playbook | What it does |
|---|---|---|
| `app_deploy` | `deploy.yml` (every build) | Namespace, Deployment, Service, HPA; `deploy_mode` = stable, canary, promote or discard |
| `k8s_cluster` | `site.yml` (every build) | Checks the cluster; installs metrics-server (needed by the HPA) and waits for it |
| `elk` | `site.yml --tags elk` | Applies the ELK stack and imports the Kibana dashboard with a one-shot Job |
| `docker` | `site.yml` | Checks the Docker Engine version and that the networks (`reviewops_default`, `kind`), volumes and platform containers exist |
| `jenkins` | `site.yml` | Checks Jenkins answers, the plugins from `jenkins/plugins.txt` and the credential ids the `Jenkinsfile` uses are present (ids only, never secrets), and the pipeline's tools are installed |
| `vault` | `site.yml` | Through Vault's API: unseals if needed, ensures KV v2 at `secret/`, rewrites the policy if it drifted from `vault/jenkins-dockerhub-read.hcl`, checks Jenkins' token can read `secret/data/dockerhub` and `secret/data/groq` **and nothing else**, and checks both secrets exist (metadata only). Root-token tasks use `no_log`. |

All roles are idempotent: a second run reports `changed=0`.

### Running Ansible by hand
Ansible runs inside the Jenkins container (it has Ansible, the Docker socket and the cluster network).
Ansible ignores `ansible.cfg` on the world-writable Windows mount, so pass the inventory and roles path:
```bash
# kubeconfig with server https://desktop-control-plane:6443 copied to /tmp/kc in the container (needed by k8s_cluster and elk)
docker compose exec -e KUBECONFIG=/tmp/kc -e ANSIBLE_ROLES_PATH=roles -w /workspace/reviewops/ansible jenkins \
  ansible-playbook -i inventory/hosts.ini site.yml                   # docker, k8s_cluster, jenkins, vault
#   ... site.yml --tags vault    one role        ... site.yml --tags elk    ELK + dashboard
```
In Git Bash, prefix `docker compose exec` with `MSYS_NO_PATHCONV=1`.

## The AI reviewer
| Engine | Role |
|---|---|
| **Groq** `openai/gpt-oss-120b` (hosted LLM, `LLM_BACKEND=groq`, deployed) | Finds bugs, including classes the rules have no rule for (path traversal, SSRF, missing authorization, ...), and explains them |
| **Rule engine** `fake-llm` (9 security rules) | Always runs: a deterministic floor, and the fallback when the LLM can't answer |
| Ollama (local LLM, optional) | Supported; measured and found too noisy to gate builds |

**Verdict policy:**
- Any high/critical finding blocks, whoever raised it.
- Rule and scanner findings of lower severity give `warn`.
- Lower-severity LLM remarks are **advisory** (shown, not counted). That's where its false alarms came from.

**Free-tier safety (100 requests/day, 8k tokens/min):**
- retry on short 429s
- a **circuit breaker** after long ones
- a per-pod call budget
- `"mode": "rules"` for load tests

A review never fails because of the LLM. Each result says who answered (`model`, `llm_status`), and so do the status page and the Kibana panel *who answered*.

| Measured (details: [docs/LLM_EVAL.md](docs/LLM_EVAL.md)) | Recall | False-positive rate | Latency |
|---|---|---|---|
| Main set (21 cases), rules only | 1.00 | 0.00 | < 1 ms |
| Main set, Groq alone | 1.00 | 0.22 (fails the gate) | ~1 s |
| **Main set, Groq + rules (deployed)** | **1.00** | **0.00** | ~1 s |
| Held-out set (6 bugs the rules can't catch), rules only | 0.00 | 0.00 | |
| **Held-out set, Groq + rules** | **0.67** | 0.00 | |
| Local `qwen2.5-coder:3b` / `llama3.2:1b` (Ollama, CPU) | 0.92 / 1.00 | 0.89 / 1.00 (fail) | 7.5 s / 4–6 s |

## Verified results
| Check | Result |
|---|---|
| Webhook → full pipeline | `git push` → Jenkins build started **27 s later** ("Started by GitHub push"); build #21 (merge of PR #12) ran all 11 stages green in **6 min 32 s**, including the paced Groq canary evaluation; new version live on refresh |
| Eval gate | 21 cases (rule engine, build time): recall **1.00**, false-positive rate **0.00**. The gate *failed* (recall 0.67) when new bug cases were added before their rules existed. |
| Canary eval | the benchmark against the live canary pod, Groq + rules, paced at ~5 calls/min. Build #21: **21/21 answered by Groq**, recall **1.00**, FP **0.00**, mean latency 969 ms |
| Missing secret stopped | build #20 ran before the Groq key was in Vault: Deploy canary failed, no canary was created, the old version kept serving |
| Broken change stopped | build #18 (a merge that broke the test setup) failed at Unit tests; nothing was published or deployed |
| Zero-downtime rollout | 185 health probes during the v10 → v11 rollout, **0 failures** |
| HPA | ~240 req/s load (rules-only requests, so the LLM quota isn't touched) → **2 → 5 pods in ~30 s**, about 43k requests, 0 failures; scales back after the cool-down |
| ELK | every `/review` call is a document in `reviewops-YYYY.MM.DD` with verdict, latency, app/prompt version, repo, PR |
| Self code review | the pipeline blocked its own change twice (a risky call named in a comment; shell variable references read as secrets), and both led to rule fixes plus new benchmark cases |

## Security notes
- **Vault** keeps its data in a volume; `vault-init` unseals it on start and recreates a **read-only** token (policy `jenkins-dockerhub-read`). The unseal key sits in a Docker volume, which is acceptable for a local demo only; use auto-unseal/KMS in production.
- **Docker Hub:** an access token (not the password), read from Vault at push time and used with a per-build `DOCKER_CONFIG` that is deleted afterwards.
- **Groq API key:** stored in Vault (`secret/groq`). The deploy stages read it, and Ansible writes the Kubernetes Secret `reviewops-llm` (`no_log`). The pods read it from there. It is never in git, the image or the build log (Jenkins masks it). A hash of it on the pod template makes a rotated key roll the pods.
- **Data leaving the cluster:** with the Groq backend, reviewed diffs are sent to Groq's API. Use `LLM_BACKEND=fake` or `ollama` for code that must stay local.
- **Kubernetes:** the kubeconfig is a Jenkins secret-file credential and is never committed.
- **Local-only shortcuts:** Jenkins runs as root with the Docker socket mounted.

## Troubleshooting
| Symptom | Cause / fix |
|---|---|
| Jenkins page shows 404 or another app | Port taken (e.g. a Windows Jenkins on 8080, WSL nginx on 8081). Set `JENKINS_PORT` in `.env`. |
| `docker` not found in Jenkins | The image copies the CLI from `docker:27.5.1-cli` (Debian 13's `docker.io` has no CLI). Rebuild: `docker compose up -d --build jenkins`. |
| Vault sealed after a restart | `docker compose up -d vault-init` |
| App on NodePort not reachable from Windows | Docker Desktop (kind mode) publishes **LoadBalancer** ports on localhost, so the Service uses LoadBalancer:30080 |
| Filebeat ships nothing | `/var/log/containers/*.log` are symlinks: `prospector.scanner.symlinks: true` |
| Logstash / Kibana restarting | Out of memory; heap caps are set (`LS_JAVA_OPTS`, `NODE_OPTIONS`) |
| Elastic image pull `short read: unexpected EOF` | Intermittent registry problem; delete the pod to retry |
| Ansible ignores `ansible.cfg` on the Windows mount | Pass `-i inventory/hosts.ini` and `ANSIBLE_ROLES_PATH=roles` |
| `pydantic-core` build error locally | Use Python 3.12/3.13 wheels: recreate `.venv` |
| Build fails in **Deploy canary**: secret `secret/groq` not found / "GROQ_API_KEY is empty" | Store the key: `docker compose exec vault sh /scripts/set-groq.sh` |
| Reviews show `llm_status: fallback` / "Groq rate limit" | Free-tier quota used up (100 requests/day). Reviews keep working on the rules; Groq is retried after the circuit breaker's pause |

## Team
- **P1 (`Aishrma`):** app, Docker, Jenkins CI, Vault, Semgrep/Trivy, benchmark, Jenkins ↔ Kubernetes integration, ELK end-to-end fixes and dashboard, Groq hardening (fallback, rate limits, Vault → Kubernetes Secret) and the LLM evaluation.
- **P2 (`GautamKappagal`):** Kubernetes deployment and Ansible `app_deploy` role, canary/promote/discard, HPA, ELK manifests and `elk` role, local-LLM testing and the Groq backend.
