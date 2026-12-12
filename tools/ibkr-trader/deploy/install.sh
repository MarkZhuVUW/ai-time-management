#!/usr/bin/env bash
set -euo pipefail
# Run only on a provisioned, authorized private Linux host. Creates no cloud resources.
if [[ $EUID -ne 0 ]]; then
  echo 'Run as root on the authorized private host.' >&2
  exit 1
fi
release="${1:?Pass a unique reviewed release name}"
if [[ ! "$release" =~ ^[a-zA-Z0-9_-]+$ ]]; then exit 1; fi
source_dir="$(cd "$(dirname "$0")/.." && pwd)"
if [[ ! -f /etc/rad-trader.env || ! -f /var/lib/rad-trader/config.json ]]; then
  echo 'Missing private environment or reviewed configuration; service not installed.' >&2
  exit 1
fi
getent passwd rad-trader >/dev/null || useradd --system --home /var/lib/rad-trader --shell /usr/sbin/nologin rad-trader
install -d -m 0755 /opt/rad-trader/releases
install -d -m 0700 -o rad-trader -g rad-trader /var/lib/rad-trader
target="/opt/rad-trader/releases/$release"
mkdir "$target"
cp -R "$source_dir/rad" "$source_dir/site" "$target/"
chown -R root:root "$target"
chmod -R go-w "$target"
chown root:root /etc/rad-trader.env
chmod 0600 /etc/rad-trader.env
chown rad-trader:rad-trader /var/lib/rad-trader/config.json
chmod 0600 /var/lib/rad-trader/config.json
ln -s "$target" /opt/rad-trader/current.next
mv -Tf /opt/rad-trader/current.next /opt/rad-trader/current
install -m 0644 "$source_dir/deploy/rad-trader.service" /etc/systemd/system/rad-trader.service
systemctl daemon-reload
echo 'Installed reviewed release. Service remains stopped until private configuration and broker access are verified.'
