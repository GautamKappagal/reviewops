# Jenkins may only read the secrets the pipeline needs, nothing else.
# (The policy keeps its original name so the existing Jenkins token stays valid.)
path "secret/data/dockerhub" {
  capabilities = ["read"]
}

# Groq API key for the deployed LLM backend (read in the deploy stages, passed to a Kubernetes Secret).
path "secret/data/groq" {
  capabilities = ["read"]
}
