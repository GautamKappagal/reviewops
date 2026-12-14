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

## Running it (Windows + Docker Desktop)
Prerequisites: Docker Desktop with **Kubernetes enabled**, Git, Python 3.11+ (for local tests), ngrok (for the webhook).

```powershell
# 1. Local checks (optional)
./dev.ps1 venv; ./dev.ps1 test; ./dev.ps1 bench          # tests + "EVAL GATE: PASSED"

# 2. Platform: Jenkins, Vault (+ auto-unseal), reviewer
copy .env.example .env      # set DOCKERHUB_USER, JENKINS_PORT (e.g. 8090), VAULT_JENKINS_TOKEN (random string)
docker compose up -d --build

# 3. Docker Hub access token (Read & Write) and the Groq API key into Vault: hidden prompts, nothing in shell history
docker compose exec vault sh /scripts/set-dockerhub.sh
docker compose exec vault sh /scripts/set-groq.sh        # key from https://console.groq.com/keys

# 4. ELK + Kibana dashboard on the cluster (from the Jenkins container, which has Ansible)
#    see "Running Ansible by hand" below:  ansible-playbook site.yml --tags elk

# 5. Webhook tunnel (keep it running), then add <url>/github-webhook/ as a GitHub push webhook
ngrok http 8090
```

One-time Jenkins setup:
- **Credentials:**
  - `vault-jenkins-token`: type *Vault Token Credential*, value = `VAULT_JENKINS_TOKEN`
  - `kubeconfig`: type *Secret file*, the `docker-desktop` kubeconfig with `server: https://desktop-control-plane:6443`
- **Job `reviewops`:** *Pipeline from SCM*, branch `*/main`, script path `Jenkinsfile`.

| What | URL |
|---|---|
| ReviewOps (Kubernetes, LoadBalancer) | http://localhost:30080 (status page with version and serving pod) |
| Kibana dashboard "ReviewOps - review activity" | http://localhost:5601 |
| Jenkins | http://localhost:8090 |
| Vault | http://localhost:8200 |
| ReviewOps (Compose, dev) | http://localhost:8000 |

Try a review:
```bash
curl -s localhost:30080/review -H 'Content-Type: application/json' \
  -d '{"repo":"demo/app","pr_number":1,"diff":"@@ -1,1 +1,2 @@\n x = 1\n+API_KEY = \"abcd1234\"\n"}'
```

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
| Webhook → full pipeline | `git push` → Jenkins build started **27 s later** ("Started by GitHub push"), all stages green in about 3 min, new version live on refresh |
| Eval gate | 21 cases (rule engine, build time): recall **1.00**, false-positive rate **0.00**. The gate *failed* (recall 0.67) when new bug cases were added before their rules existed. |
| Canary eval | the benchmark against the live canary pod (Groq + rules, paced at ~5 calls/min) passes before every promotion |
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
