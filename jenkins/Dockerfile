# Jenkins with the tools our pipeline shells out to: docker CLI, ansible, kubectl, python3.
FROM jenkins/jenkins:lts-jdk17
USER root
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-pip ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
# Docker CLI + buildx from the official image (Debian 13's docker.io no longer ships the CLI).
# The daemon is the host's, reached through the mounted /var/run/docker.sock.
COPY --from=docker:27.5.1-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:27.5.1-cli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx
RUN pip3 install --no-cache-dir --break-system-packages ansible kubernetes \
    && ansible-galaxy collection install kubernetes.core -p /usr/share/ansible/collections
RUN curl -fsSL "https://dl.k8s.io/release/$(curl -fsSL https://dl.k8s.io/release/stable.txt)/bin/linux/${TARGETARCH:-amd64}/kubectl" \
      -o /usr/local/bin/kubectl && chmod +x /usr/local/bin/kubectl
COPY plugins.txt /usr/share/jenkins/ref/plugins.txt
RUN jenkins-plugin-cli --plugin-file /usr/share/jenkins/ref/plugins.txt
USER jenkins
