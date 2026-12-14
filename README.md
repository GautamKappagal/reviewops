# ReviewOps

**A grounded AI code-review service, delivered through a DevSecOps pipeline.**
CSE 816 Software Production Engineering, final project. Domain: **AIOps / DevSecOps**.

ReviewOps takes a unified diff, plus optional scanner findings, and returns a verdict (`pass` / `warn` / `block`) with comments tied to file and line.
The model can raise issues, but the verdict policy lives in code: a high or critical finding always blocks.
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
  p --> hub[(Docker Hub<br/>aishdocked/reviewops)]
  p --> cs[Ansible: cluster setup] --> cn[Ansible: deploy canary] --> ce[Canary eval<br/>benchmark vs live pod] --> pr[Ansible: promote<br/>rolling update]
  hub -.-> k8s
  pr --> k8s[Kubernetes<br/>Deployment + HPA 2..5]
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
│   ├── reviewops/              FastAPI app: main.py, reviewer.py (policy), llm.py (FakeLLM rules + Ollama),
│   │                           diffutil.py, ui.py (status page), logging_setup.py (JSON logs), prompts/v1.txt
│   └── tests/                  unit + API tests
├── benchmark/                  run_benchmark.py (eval gate, in-process or --url) + 21 labelled diff cases
├── ci/ci_review.py             Semgrep JSON → findings → ReviewOps review of the change
├── vault/                      bootstrap.sh (init/unseal/policy/token), set-dockerhub.sh, read-only policy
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

# 3. Docker Hub access token (Read & Write) into Vault: hidden prompt, nothing in shell history
docker compose exec vault sh /scripts/set-dockerhub.sh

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
| `vault` | `site.yml` | Through Vault's API: unseals if needed, ensures KV v2 at `secret/`, rewrites the policy if it drifted from `vault/jenkins-dockerhub-read.hcl`, checks Jenkins' token can read `secret/data/dockerhub` **and nothing else**, and checks the secret exists (metadata only). Root-token tasks use `no_log`. |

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

## Reviewer backends: rule engine vs. LLM
The reviewer behind the verdicts is pluggable (`LLM_BACKEND`). The **deployed backend is a deterministic rule engine** (`fake-llm`): it is reproducible in CI, takes under a millisecond, and needs no GPU. The same benchmark was run against local LLMs through Ollama:

| Backend | Recall | False-positive rate | Latency | Eval gate |
|---|---|---|---|---|
| Rule engine (deployed) | 1.00 | 0.00 | < 1 ms | passed |
| `llama3.2:1b` | 1.00 | 1.00 | 4–6 s | failed |
| `qwen2.5-coder:3b` | 0.92 | 0.89 | ~7.5 s | failed |

Both LLMs comment on almost every diff, so the gate would stop either from being deployed. Several benchmark cases were added together with their rules, so the rule engine's perfect score reflects coverage of known bug classes. Details and how to reproduce: [docs/LLM_EVAL.md](docs/LLM_EVAL.md).

## Verified results
| Check | Result |
|---|---|
| Webhook → full pipeline | `git push` → Jenkins build started **27 s later** ("Started by GitHub push"), all stages green in about 3 min, new version live on refresh |
| Eval gate | 21 cases, rule engine: recall **1.00**, false-positive rate **0.00**. The gate *failed* (recall 0.67) when new bug cases were added before their rules existed. |
| Canary eval | the benchmark against the live canary pod passes before every promotion |
| Zero-downtime rollout | 185 health probes during the v10 → v11 rollout, **0 failures** |
| HPA | ~240 req/s load → **2 → 5 pods in ~30 s**, about 43k requests, 0 failures; scales back after the cool-down |
| ELK | every `/review` call is a document in `reviewops-YYYY.MM.DD` with verdict, latency, app/prompt version, repo, PR |
| Self code review | the pipeline blocked its own change twice (a risky call named in a comment; shell variable references read as secrets), and both led to rule fixes plus new benchmark cases |

## Security notes
- **Vault** keeps its data in a volume; `vault-init` unseals it on start and recreates a **read-only** token (policy `jenkins-dockerhub-read`). The unseal key sits in a Docker volume, which is acceptable for a local demo only; use auto-unseal/KMS in production.
- **Docker Hub:** an access token (not the password), read from Vault at push time and used with a per-build `DOCKER_CONFIG` that is deleted afterwards.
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

## Team
- **P1 (`Aishrma`):** app, Docker, Jenkins CI, Vault, Semgrep/Trivy, benchmark, Jenkins ↔ Kubernetes integration, ELK end-to-end fixes and dashboard.
- **P2 (`GautamKappagal`):** Kubernetes deployment and Ansible `app_deploy` role, canary/promote/discard, HPA, ELK manifests and `elk` role.
