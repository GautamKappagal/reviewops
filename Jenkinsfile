// ReviewOps pipeline (baseline). Stages marked TODO are filled in during weeks 2-3.
pipeline {
  agent any
  options { timestamps(); disableConcurrentBuilds() }
  triggers { githubPush() }   // GitHub webhook -> "GitHub hook trigger for GITScm polling"
  parameters {
    booleanParam(name: 'DEPLOY', defaultValue: false,
                 description: 'Deploy to Kubernetes (enable once the cluster is reachable from Jenkins)')
  }
  environment {
    DOCKERHUB_USER = 'aishdocked'
    IMAGE_REPO     = "${DOCKERHUB_USER}/reviewops"
    IMAGE_TAG      = "${env.BUILD_NUMBER}"
    VAULT_ADDR     = 'http://vault:8200'                // Vault service on the Compose network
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

    stage('Deploy canary') {
      when { expression { params.DEPLOY } }
      steps {
        sh "ansible-playbook ansible/deploy.yml -e deploy_mode=canary -e image_repo=${IMAGE_REPO} -e image_tag=${IMAGE_TAG}"
      }
    }

    stage('Canary eval') {   // TODO (week 3): reach the canary service (port-forward/NodePort) and run:
      when { expression { params.DEPLOY } }   //   python3 benchmark/run_benchmark.py --url <canary-url>
      steps { echo 'TODO: run benchmark against the canary' }
    }

    stage('Promote') {
      when { expression { params.DEPLOY } }
      steps {
        sh "ansible-playbook ansible/deploy.yml -e deploy_mode=promote -e image_repo=${IMAGE_REPO} -e image_tag=${IMAGE_TAG}"
      }
    }
  }
  post {
    failure {
      script {
        if (params.DEPLOY) {   // never leave a failed canary running
          sh 'ansible-playbook ansible/deploy.yml -e deploy_mode=discard || true'
        }
      }
    }
  }
}
