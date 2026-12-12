#!/usr/bin/env bash
# Disposable runner only. Network namespaces have no default route or external egress.
set -euo pipefail
umask 077
tmp="$(mktemp -d)"
a="vpnlab-a-$$"; b="vpnlab-b-$$"
cleanup(){ ip netns del "$a" 2>/dev/null || true; ip netns del "$b" 2>/dev/null || true; rm -rf "$tmp"; }
trap cleanup EXIT
ip netns add "$a"; ip netns add "$b"
ip link add veth-a type veth peer name veth-b
ip link set veth-a netns "$a"; ip link set veth-b netns "$b"
ip -n "$a" addr add 192.0.2.1/30 dev veth-a; ip -n "$b" addr add 192.0.2.2/30 dev veth-b
ip -n "$a" link set lo up; ip -n "$b" link set lo up
ip -n "$a" link set veth-a up; ip -n "$b" link set veth-b up
wg genkey > "$tmp/a.key"; wg genkey > "$tmp/b.key"
pub_a="$(wg pubkey < "$tmp/a.key")"; pub_b="$(wg pubkey < "$tmp/b.key")"
ip -n "$a" link add wg0 type wireguard; ip -n "$b" link add wg0 type wireguard
ip netns exec "$a" wg set wg0 private-key "$tmp/a.key" listen-port 51820 peer "$pub_b" allowed-ips 10.66.0.2/32 endpoint 192.0.2.2:51821
ip netns exec "$b" wg set wg0 private-key "$tmp/b.key" listen-port 51821 peer "$pub_a" allowed-ips 10.66.0.1/32 endpoint 192.0.2.1:51820
ip -n "$a" addr add 10.66.0.1/24 dev wg0; ip -n "$b" addr add 10.66.0.2/24 dev wg0
ip -n "$a" link set wg0 up; ip -n "$b" link set wg0 up
test -z "$(ip -n "$a" route show default)"; test -z "$(ip -n "$b" route show default)"
ip netns exec "$b" ping -c 2 -W 3 10.66.0.1
for ns in "$a" "$b"; do
  ip netns exec "$ns" wg show wg0 latest-handshakes | awk 'NF==2 && $2>0 {ok=1} END {exit !ok}'
  ip netns exec "$ns" wg show wg0 transfer | awk 'NF==3 && $2>0 && $3>0 {ok=1} END {exit !ok}'
done
ip netns exec "$a" wg set wg0 peer "$pub_b" remove
if ip netns exec "$b" ping -c 1 -W 1 10.66.0.1; then echo "Revocation failed"; exit 1; fi
echo "WireGuard lab: kernel handshake, encrypted traffic counters and peer revocation passed"
