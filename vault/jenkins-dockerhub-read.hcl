# Jenkins may only read the secrets the pipeline needs, nothing else.
# (The policy keeps its original name so the existing Jenkins token stays valid.)
path "secret/data/dockerhub" {
  capabilities = ["read"]
}

# API key of the deployed LLM backend, OpenRouter (read in the deploy stages, passed to a Kubernetes Secret).
path "secret/data/openrouter" {
  capabilities = ["read"]
}

# Groq API key: the earlier free-tier backend, kept so it can be switched back on.
path "secret/data/groq" {
  capabilities = ["read"]
}
