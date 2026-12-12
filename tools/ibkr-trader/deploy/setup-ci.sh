#!/usr/bin/env bash
set -euo pipefail
# One-time root setup on the existing Oracle host. No cloud provisioning or ports.
[[ $EUID -eq 0 ]] || { echo 'Run on the authorized host as root.' >&2; exit 1; }
key_file="${1:?Pass the CI SSH public key file}"
[[ -f /etc/rad-trader.env && -f /var/lib/rad-trader/config.json ]]
[[ "$(awk 'NF {n++} END {print n+0}' "$key_file")" -eq 1 ]]
ssh-keygen -lf "$key_file" >/dev/null
read -r key_type key_data _ < "$key_file"
[[ "$key_type" == ssh-ed25519 || "$key_type" == ssh-rsa ]]
[[ "$key_data" =~ ^[A-Za-z0-9+/=]+$ ]]
source_dir="$(cd "$(dirname "$0")" && pwd)"
getent passwd rad-deploy >/dev/null || useradd --system --home /var/lib/rad-deploy --shell /bin/sh rad-deploy
install -d -m 0755 -o root -g root /var/lib/rad-deploy
install -d -m 0755 -o root -g root /var/lib/rad-deploy/.ssh
install -m 0755 -o root -g root "$source_dir/receiver.py" /usr/local/sbin/rad-trader-deploy
rule="$(mktemp)"
trap 'rm -f "$rule"' EXIT
printf '%s\n' 'rad-deploy ALL=(root) NOPASSWD: /usr/local/sbin/rad-trader-deploy ""' > "$rule"
visudo -cf "$rule" >/dev/null
install -m 0440 -o root -g root "$rule" /etc/sudoers.d/rad-trader-deploy
printf 'restrict,command="sudo -n /usr/local/sbin/rad-trader-deploy" %s %s\n' "$key_type" "$key_data" > /var/lib/rad-deploy/.ssh/authorized_keys
chown root:root /var/lib/rad-deploy/.ssh/authorized_keys
chmod 0644 /var/lib/rad-deploy/.ssh/authorized_keys
echo 'Installed forced-command CI receiver. Existing runtime configuration and network rules retained.'

