# Jenkins may only read the Docker Hub credentials, nothing else.
path "secret/data/dockerhub" {
  capabilities = ["read"]
}
