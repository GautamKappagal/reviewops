// ReviewOps pipeline: test -> eval gate -> self code review -> build -> scan -> push -> canary -> canary eval -> promote.
pipeline {
  agent any
  options { timestamps(); disableConcurrentBuilds() }
  triggers { githubPush() }   // GitHub webhook -> "GitHub hook trigger for GITScm polling"
  parameters {
    booleanParam(name: 'DEPLOY', defaultValue: true,
                 description: 'Deploy to Kubernetes (canary -> eval -> promote). Untick to stop after the image push.')
  }
  environment {
    DOCKERHUB_USER = 'aishdocked'
    IMAGE_REPO     = "${DOCKERHUB_USER}/reviewops"
    IMAGE_TAG      = "${env.BUILD_NUMBER}"
    VAULT_ADDR     = 'http://vault:8200'                // Vault service on the Compose network
    LLM_VAULT_PATH = 'secret/openrouter'                // API key of the deployed LLM backend
  }
  stages {
    stage('Checkout')   { steps { checkout scm } }

    stage('Unit tests') {
      steps { sh 'docker build --target unit-test -f app/Dockerfile .' }
    }

    stage('Eval gate') {   // fails the build if recall/false-positive thresholds are missed
      steps { sh 'docker build --target eval-gate -f app/Dockerfile .' }
    }

    stage('Code review') {   // ReviewOps reviews its own change; Semgrep findings feed the reviewer
      steps {
        sh '''
          git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main || true
          BASE=$(git merge-base HEAD origin/main 2>/dev/null || true)
          if [ -z "$BASE" ] || [ "$BASE" = "$(git rev-parse HEAD)" ]; then BASE=$(git rev-parse HEAD~1); fi
          # benchmark/ and app/tests/ contain deliberately vulnerable samples, so they are not reviewed
          git diff "$BASE" HEAD -- . ':!benchmark' ':!app/tests' > change.diff
          # Jenkins runs in a container, so stream the committed source into Semgrep instead of mounting it
          git archive HEAD | docker run --rm -i --entrypoint sh semgrep/semgrep:1.100.0 -c \
            "mkdir -p /src && cd /src && tar x && semgrep scan --config p/python --metrics=off --json --quiet \
             --exclude benchmark --exclude app/tests" > semgrep.json
          python3 ci/ci_review.py --diff change.diff --semgrep semgrep.json --out review.json --enforce
        '''
      }
      post { always { archiveArtifacts artifacts: 'change.diff,semgrep.json,review.json', allowEmptyArchive: true } }
    }

    stage('Build image') {
      steps {
        sh """docker build --target runtime --build-arg APP_VERSION=${IMAGE_TAG} \
              -t ${IMAGE_REPO}:${IMAGE_TAG} -t ${IMAGE_REPO}:latest -f app/Dockerfile ."""
      }
    }

    stage('Trivy scan') {   // fail on fixable CRITICAL CVEs; HIGH is reported only
      steps {
        sh """docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache/ \
              aquasec/trivy:latest image --scanners vuln --exit-code 0 --severity HIGH ${IMAGE_REPO}:${IMAGE_TAG}"""
        sh """docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache/ \
              aquasec/trivy:latest image --scanners vuln --exit-code 1 --ignore-unfixed --severity CRITICAL ${IMAGE_REPO}:${IMAGE_TAG}"""
      }
    }

    stage('Push image') {   // Docker Hub credentials come from Vault (KV v2: secret/dockerhub)
      steps {
        withVault(configuration: [vaultUrl: env.VAULT_ADDR, vaultCredentialId: 'vault-jenkins-token',
                                  engineVersion: 2],
                  vaultSecrets: [[path: 'secret/dockerhub', engineVersion: 2, secretValues: [
                      [envVar: 'DH_USER', vaultKey: 'username'],
                      [envVar: 'DH_PASS', vaultKey: 'password']]]]) {
          // Log in with a throwaway DOCKER_CONFIG so the credentials never persist in Jenkins
          // (a stale stored login broke image pulls in later builds). Single quotes: the shell expands vars.
          sh '''
            export DOCKER_CONFIG="$(mktemp -d)"
            trap 'rm -rf "$DOCKER_CONFIG"' EXIT
            echo "$DH_PASS" | docker login -u "$DH_USER" --password-stdin
            docker push "$IMAGE_REPO:$IMAGE_TAG"
            docker push "$IMAGE_REPO:latest"
          '''
        }
      }
    }

    // Deploy stages: KUBECONFIG comes from the Jenkins file credential 'kubeconfig'
    // (API server desktop-control-plane:6443, reached over Docker Desktop's 'kind' network).
    // Ansible runs from ansible/ so ansible.cfg (inventory, roles path) is picked up.
    stage('Cluster setup') {   // Ansible role k8s_cluster: metrics-server for the HPA (idempotent)
      when { expression { params.DEPLOY } }
      steps {
        withCredentials([file(credentialsId: 'kubeconfig', variable: 'KUBECONFIG')]) {
          dir('ansible') { sh 'ansible-playbook -i inventory/hosts.ini site.yml --tags k8s_cluster' }
        }
      }
    }

    // The deploy stages also read the LLM API key from Vault (LLM_VAULT_PATH, i.e. secret/openrouter). Ansible
    // turns it into the Kubernetes Secret reviewops-llm; Jenkins masks the value in the console log.
    stage('Deploy canary') {   // one pod of the new image behind its own Service
      when { expression { params.DEPLOY } }
      steps {
        withVault(configuration: [vaultUrl: env.VAULT_ADDR, vaultCredentialId: 'vault-jenkins-token',
                                  engineVersion: 2],
                  vaultSecrets: [[path: env.LLM_VAULT_PATH, engineVersion: 2, secretValues: [
                      [envVar: 'LLM_API_KEY', vaultKey: 'api_key']]]]) {
          withCredentials([file(credentialsId: 'kubeconfig', variable: 'KUBECONFIG')]) {
            dir('ansible') {
              sh 'ansible-playbook -i inventory/hosts.ini deploy.yml -e deploy_mode=canary -e image_repo="$IMAGE_REPO" -e image_tag="$IMAGE_TAG"'
            }
          }
        }
      }
    }

    stage('Canary eval') {   // the eval gate again, this time against the deployed canary pod
      when { expression { params.DEPLOY } }
      steps {
        withCredentials([file(credentialsId: 'kubeconfig', variable: 'KUBECONFIG')]) {
          sh '''
            kubectl -n reviewops port-forward svc/reviewops-canary 18000:8000 > port-forward.log 2>&1 &
            PF=$!
            trap 'kill $PF 2>/dev/null' EXIT
            for i in $(seq 1 30); do curl -sf http://127.0.0.1:18000/health && break; sleep 1; done
            echo; curl -s http://127.0.0.1:18000/version; echo
            # --delay auto paces the cases (~5/min) when the canary runs an LLM, so the scores measure
            # the model rather than the rate limiter; the summary says how many answers came from it.
            python3 benchmark/run_benchmark.py --url http://127.0.0.1:18000 --delay auto
          '''
        }
      }
    }

    stage('Promote') {   // zero-downtime rolling update of the stable Deployment, then remove the canary
      when { expression { params.DEPLOY } }
      steps {
        withVault(configuration: [vaultUrl: env.VAULT_ADDR, vaultCredentialId: 'vault-jenkins-token',
                                  engineVersion: 2],
                  vaultSecrets: [[path: env.LLM_VAULT_PATH, engineVersion: 2, secretValues: [
                      [envVar: 'LLM_API_KEY', vaultKey: 'api_key']]]]) {
          withCredentials([file(credentialsId: 'kubeconfig', variable: 'KUBECONFIG')]) {
            dir('ansible') {
              sh 'ansible-playbook -i inventory/hosts.ini deploy.yml -e deploy_mode=promote -e image_repo="$IMAGE_REPO" -e image_tag="$IMAGE_TAG"'
            }
          }
        }
        withCredentials([file(credentialsId: 'kubeconfig', variable: 'KUBECONFIG')]) {
          sh 'kubectl -n reviewops get deploy,hpa,svc,pods -o wide'
        }
      }
    }
  }
  post {
    failure {
      script {
        if (params.DEPLOY) {   // never leave a failed canary running
          withCredentials([file(credentialsId: 'kubeconfig', variable: 'KUBECONFIG')]) {
            dir('ansible') { sh 'ansible-playbook -i inventory/hosts.ini deploy.yml -e deploy_mode=discard || true' }
          }
        }
      }
    }
  }
}
