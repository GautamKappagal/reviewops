#!/bin/sh
# Store Docker Hub credentials in Vault without them appearing in shell history:
#   docker compose exec vault sh /scripts/set-dockerhub.sh
# Use a Docker Hub *access token* (Account settings -> Personal access tokens), not your password.
set -eu
export VAULT_ADDR=http://127.0.0.1:8200
VAULT_TOKEN="$(tr -d '\n ' < /keys/init.json | sed -n 's/.*"root_token":"\([^"]*\)".*/\1/p')"
export VAULT_TOKEN

printf "Docker Hub username: "; read -r DH_USER
printf "Docker Hub access token (hidden): "; stty -echo; read -r DH_TOKEN; stty echo; echo
[ -n "$DH_USER" ] && [ -n "$DH_TOKEN" ] || { echo "Both values are required."; exit 1; }

vault kv put secret/dockerhub username="$DH_USER" password="$DH_TOKEN" >/dev/null
echo "Saved secret/dockerhub for user '$DH_USER'."
