#!/usr/bin/env bash
# Disposable runner; neither namespace has Internet access. Uses the real application/helper/kernel.
set -euo pipefail
umask 077
root="$(pwd)"
temp="$(mktemp -d)"
server="vpn-gw-server-$$"; client="vpn-gw-client-$$"
app_pid=""; echo_pid=""
cleanup(){
  [[ -z "$app_pid" ]] || kill "$app_pid" 2>/dev/null || true
  [[ -z "$echo_pid" ]] || kill "$echo_pid" 2>/dev/null || true
  for ns in "$server" "$client"; do
    for pid in $(ip netns pids "$ns" 2>/dev/null); do kill "$pid" 2>/dev/null || true; done
    ip netns del "$ns" 2>/dev/null || true
  done
  rm -f /etc/wireguard/wg-accept.conf /usr/local/sbin/vpn-accept-agent
  rm -f /run/vpn-agent/wg-accept.heartbeat /run/vpn-agent/wg-accept.checkpoint /run/vpn-agent/wg-accept.lock
  rm -rf "$temp"
}
[[ ! -e /etc/wireguard/wg-accept.conf && ! -e /usr/local/sbin/vpn-accept-agent ]]
trap cleanup EXIT
ip netns add "$server"; ip netns add "$client"
ip link add gw-veth-a type veth peer name gw-veth-b
ip link set gw-veth-a netns "$server"; ip link set gw-veth-b netns "$client"
ip -n "$server" addr add 192.0.2.1/30 dev gw-veth-a; ip -n "$client" addr add 192.0.2.2/30 dev gw-veth-b
for ns in "$server" "$client"; do ip -n "$ns" link set lo up; done
ip -n "$server" link set gw-veth-a up; ip -n "$client" link set gw-veth-b up
install -d -m 0700 /etc/wireguard /run/vpn-agent
wg genkey > "$temp/server.key"
printf '[Interface]\nAddress = 10.66.0.1/24\nListenPort = 51820\nPrivateKey = %s\n' "$(cat "$temp/server.key")" > /etc/wireguard/wg-accept.conf
chmod 0600 /etc/wireguard/wg-accept.conf
ip netns exec "$server" wg-quick up /etc/wireguard/wg-accept.conf
printf '#!/bin/sh\nexec /usr/bin/python3 -I %q --acceptance\n' "$root/deploy/peer_agent.py" > /usr/local/sbin/vpn-accept-agent
chmod 0755 /usr/local/sbin/vpn-accept-agent
export VPN_ADMIN_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export VPN_LAB_NONCE="$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
export VPN_GATEWAY_ENABLED=1 VPN_GATEWAY_HELPER=/usr/local/sbin/vpn-accept-agent
export VPN_LAB_DB="$temp/db.sqlite3" VPN_LAB_CLIENT_NS="$client" VPN_LAB_WORK="$temp"
export VPN_LAB_SERVER_KEY="$(ip netns exec "$server" wg show wg-accept public-key)"
ip netns exec "$server" env PATH="$PATH" VPN_ADMIN_TOKEN="$VPN_ADMIN_TOKEN" VPN_GATEWAY_ENABLED=1 VPN_GATEWAY_HELPER="$VPN_GATEWAY_HELPER" python3 -m control.server --db "$VPN_LAB_DB" --port 8791 > "$temp/server.log" 2>&1 &
app_pid=$!
ip netns exec "$server" env VPN_LAB_NONCE="$VPN_LAB_NONCE" python3 tests/network_echo.py > "$temp/echo.log" 2>&1 &
echo_pid=$!
ip netns exec "$server" env PATH="$PATH" VPN_ADMIN_TOKEN="$VPN_ADMIN_TOKEN" VPN_LAB_NONCE="$VPN_LAB_NONCE" VPN_LAB_DB="$VPN_LAB_DB" VPN_LAB_CLIENT_NS="$client" VPN_LAB_WORK="$temp" VPN_LAB_SERVER_KEY="$VPN_LAB_SERVER_KEY" VPN_LAB_APP_PID="$app_pid" node tests/gateway_browser.cjs || { cat "$temp/server.log"; [[ ! -f "$temp/restart.log" ]] || cat "$temp/restart.log"; exit 1; }
chmod 0644 "$root/test-results/gateway-lab.json"
