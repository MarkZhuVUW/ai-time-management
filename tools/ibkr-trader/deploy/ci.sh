#!/usr/bin/env bash
set -euo pipefail
# Run only in the master deploy job; never in pull_request jobs.
: "${RAD_DEPLOY_HOST:?Missing RAD_DEPLOY_HOST}"
: "${RAD_DEPLOY_SSH_KEY:?Missing RAD_DEPLOY_SSH_KEY}"
: "${RAD_DEPLOY_KNOWN_HOSTS:?Missing RAD_DEPLOY_KNOWN_HOSTS}"
artifact="${1:?Pass tested release archive}"
[[ -s "$artifact" ]]
[[ "$RAD_DEPLOY_HOST" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$ ]] || { echo 'Invalid deployment host' >&2; exit 1; }
secret_dir="$(mktemp -d)"
trap 'rm -rf "$secret_dir"' EXIT
chmod 0700 "$secret_dir"
printf '%s\n' "$RAD_DEPLOY_SSH_KEY" > "$secret_dir/key"
printf '%s\n' "$RAD_DEPLOY_KNOWN_HOSTS" > "$secret_dir/known_hosts"
chmod 0600 "$secret_dir/key" "$secret_dir/known_hosts"
proxy_options=()
if [[ -n "${RAD_DEPLOY_JUMP_HOST:-}" ]]; then
  python3 "$(dirname "$0")/ssh_transport.py" "$secret_dir"
  proxy_options=(-F "$secret_dir/ssh-config")
fi
# The server enforces the command; CI cannot request a shell, sudo args or a tunnel.
ssh -T "${proxy_options[@]}" -i "$secret_dir/key" \
  -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes \
  -o "UserKnownHostsFile=$secret_dir/known_hosts" -o ConnectTimeout=20 \
  -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
  -- "rad-deploy@$RAD_DEPLOY_HOST" < "$artifact"

