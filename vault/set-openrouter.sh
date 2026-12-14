#!/bin/sh
# Store the OpenRouter API key in Vault without it appearing in shell history or on screen:
#   docker compose exec vault sh /scripts/set-openrouter.sh
# Create a key at https://openrouter.ai/settings/keys . The deploy stages read it and create the
# Kubernetes Secret reviewops-llm, so the key is never in git, the image or Jenkins.
set -eu
export VAULT_ADDR=http://127.0.0.1:8200
VAULT_TOKEN="$(tr -d '\n ' < /keys/init.json | sed -n 's/.*"root_token":"\([^"]*\)".*/\1/p')"
export VAULT_TOKEN

printf "OpenRouter API key (hidden): "; stty -echo; read -r LLM_KEY; stty echo; echo
[ -n "$LLM_KEY" ] || { echo "The key is required."; exit 1; }

vault kv put secret/openrouter api_key="$LLM_KEY" >/dev/null
echo "Saved secret/openrouter."
