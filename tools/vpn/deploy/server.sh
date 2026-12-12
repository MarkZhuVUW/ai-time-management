#!/usr/bin/env bash
set -euo pipefail
umask 077
peer="${1:?WireGuard peer public key required}"
[[ "$peer" == UNENROLLED || "$peer" =~ ^[A-Za-z0-9+/]{43}=$ ]] || exit 2
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y --no-install-recommends wireguard-tools iptables
install -d -m 0700 /etc/wireguard
iface="$(ip -4 route show default | awk 'NR==1 {print $5}')"
[[ "$iface" =~ ^[a-zA-Z0-9_.-]+$ ]] || exit 2
if [[ ! -s /etc/wireguard/server.key ]]; then
  wg genkey > /etc/wireguard/server.key
fi
chmod 0600 /etc/wireguard/server.key
printf 'net.ipv4.ip_forward=1\n' > /etc/sysctl.d/90-vpn-forward.conf
sysctl -p /etc/sysctl.d/90-vpn-forward.conf
# Stop previous unit before replacing config so its old PostDown executes.
if systemctl is-active --quiet wg-quick@wg0; then systemctl stop wg-quick@wg0; fi
cat > /etc/wireguard/wg0.conf <<EOF
[Interface]
Address = 10.66.0.1/24
ListenPort = 51820
PrivateKey = $(cat /etc/wireguard/server.key)
PostUp = iptables -N VPN-WG-OUT; iptables -A VPN-WG-OUT -d 10.0.0.0/8 -j REJECT; iptables -A VPN-WG-OUT -d 172.16.0.0/12 -j REJECT; iptables -A VPN-WG-OUT -d 192.168.0.0/16 -j REJECT; iptables -A VPN-WG-OUT -d 169.254.0.0/16 -j REJECT; iptables -A VPN-WG-OUT -d 100.64.0.0/10 -j REJECT; iptables -A VPN-WG-OUT -d 127.0.0.0/8 -j REJECT; iptables -A VPN-WG-OUT -o $iface -j ACCEPT; iptables -A VPN-WG-OUT -j REJECT; iptables -I FORWARD 1 -i %i -j VPN-WG-OUT; iptables -I FORWARD 1 -o %i -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT; iptables -t nat -A POSTROUTING -s 10.66.0.0/24 -o $iface -j MASQUERADE; iptables -I INPUT 1 -i %i -j DROP; iptables -I INPUT 1 -i %i -s 10.66.0.2/32 -p tcp --dport 22 -j ACCEPT; iptables -I INPUT 1 -p udp --dport 51820 -j ACCEPT
PostDown = iptables -D INPUT -p udp --dport 51820 -j ACCEPT; iptables -D INPUT -i %i -s 10.66.0.2/32 -p tcp --dport 22 -j ACCEPT; iptables -D INPUT -i %i -j DROP; iptables -t nat -D POSTROUTING -s 10.66.0.0/24 -o $iface -j MASQUERADE; iptables -D FORWARD -o %i -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT; iptables -D FORWARD -i %i -j VPN-WG-OUT; iptables -F VPN-WG-OUT; iptables -X VPN-WG-OUT

EOF
if [[ "$peer" != UNENROLLED ]]; then
cat >> /etc/wireguard/wg0.conf <<EOF
[Peer]
PublicKey = $peer
AllowedIPs = 10.66.0.2/32
EOF
fi
chmod 0600 /etc/wireguard/wg0.conf
systemctl enable --now wg-quick@wg0
systemctl is-active --quiet wg-quick@wg0
[[ "$(wg show wg0 listen-port)" == 51820 ]]
if [[ "$peer" == UNENROLLED ]]; then
  [[ -z "$(wg show wg0 peers)" ]]
else
  [[ "$(wg show wg0 peers)" == "$peer" ]]
fi
# Only public material on serial console; authenticated OCI capture is the trust source.
printf 'VPN_READY_PEER_KEY=%s\n' "$peer" > /dev/console
printf 'VPN_READY_PUBLIC_KEY=%s\n' "$(wg show wg0 public-key)" > /dev/console
