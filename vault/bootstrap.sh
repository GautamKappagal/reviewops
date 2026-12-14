#!/bin/sh
# Runs on every `docker compose up` (service vault-init). Idempotent:
#   1. first start only: initialise Vault (1 key share) and keep the keys in the vault_keys volume
#   2. every start: unseal
#   3. ensure KV v2 at secret/, the read-only policy, and Jenkins' token (fixed id from .env)
# Local demo setup: the unseal key sits next to the data. Use auto-unseal/KMS in a real deployment.
set -eu
KEYS=/keys/init.json

echo "vault-init: waiting for Vault at $VAULT_ADDR"
until vault status >/dev/null 2>&1 || [ $? -eq 2 ]; do sleep 2; done   # exit 2 = sealed but reachable

json_field() {   # json_field <key>: first string value of <key> in init.json (no jq in this image)
  tr -d '\n ' < "$KEYS" | sed -n "s/.*\"$1\":\[*\"\([^\"]*\)\".*/\1/p"
}

if vault status -format=json | grep -q '"initialized": false'; then
  echo "vault-init: initialising Vault (first start)"
  vault operator init -key-shares=1 -key-threshold=1 -format=json > "$KEYS"
  chmod 600 "$KEYS"
fi

if vault status -format=json | grep -q '"sealed": true'; then
  echo "vault-init: unsealing"
  vault operator unseal "$(json_field unseal_keys_b64)" >/dev/null
fi

export VAULT_TOKEN="$(json_field root_token)"

vault secrets list -format=json | grep -q '"secret/"' || vault secrets enable -path=secret -version=2 kv
vault policy write jenkins-dockerhub-read /scripts/jenkins-dockerhub-read.hcl >/dev/null

if vault token lookup "$VAULT_JENKINS_TOKEN" >/dev/null 2>&1; then
  vault token renew "$VAULT_JENKINS_TOKEN" >/dev/null
else
  vault token create -id="$VAULT_JENKINS_TOKEN" -policy=jenkins-dockerhub-read \
    -period=768h -orphan -display-name=jenkins >/dev/null
fi

if vault kv get secret/dockerhub >/dev/null 2>&1; then
  echo "vault-init: secret/dockerhub present"
else
  echo "vault-init: secret/dockerhub missing -> run: docker compose exec vault sh /scripts/set-dockerhub.sh"
fi
if vault kv get secret/openrouter >/dev/null 2>&1; then
  echo "vault-init: secret/openrouter present"
else
  echo "vault-init: secret/openrouter missing -> run: docker compose exec vault sh /scripts/set-openrouter.sh"
fi
echo "vault-init: ready"
