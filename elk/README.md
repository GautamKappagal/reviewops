# ELK: logging and the Kibana dashboard

```
reviewops pods ──stdout JSON──▶ Filebeat (DaemonSet) ──▶ Logstash :5044 ──▶ Elasticsearch ──▶ Kibana :5601
```

| File | Purpose |
|---|---|
| `k8s/elk-stack.yaml` | Namespace `logging`: Elasticsearch, Logstash (heap capped at 256m), Kibana (LoadBalancer :5601, Node heap capped), Filebeat DaemonSet + RBAC |
| `filebeat.yml` | Reads `/var/log/containers/*.log` (symlinks followed) and decodes JSON lines |
| `logstash.conf` | Drops everything except `event=review_completed`, writes the app fields (`verdict`, `latency_ms`, `app_version`, `repo`, ...) to index `reviewops-YYYY.MM.DD` |
| `kibana/reviewops-dashboard.ndjson` | Dashboard as code: data view `reviewops`, 6 visualizations, a saved search, and the dashboard **"ReviewOps - review activity"** |

The app logs one JSON object per review (`event=review_completed`) from `app/reviewops/logging_setup.py`.

## Deploy
The Ansible `elk` role applies `k8s/elk-stack.yaml`, then runs a one-shot Job (`kibana-dashboard-import`) that waits for Kibana and imports the dashboard with `overwrite=true`, so re-running it is safe:

```bash
ansible-playbook -i inventory/hosts.ini site.yml --tags elk     # from ansible/
```

## Check it
```bash
kubectl -n logging get pods
kubectl -n logging exec deploy/elasticsearch -- curl -s 'localhost:9200/reviewops-*/_count'
```
Then open http://localhost:5601 → Dashboards → *ReviewOps - review activity* (time range: last 24 hours).
