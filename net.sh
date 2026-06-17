#!/usr/bin/env bash
# net.sh — one L2 bridge + per-instance network namespaces so multiple headless
# WC3 instances each get their OWN udp/6112 (no host-wide bind collision) yet
# still share a single LAN broadcast domain, so they discover each other's
# games. Bridged frames are L2: 255.255.255.255 broadcast floods to every netns
# on the bridge. (See CLAUDE.md.) Run the privileged subcommands as root.
#
#   sudo ./net.sh up   <name> <octet>   create/attach ns-<name> at 10.0.0.<octet>
#   sudo ./net.sh down <name>           tear it down (bridge left intact)
#        ./net.sh status                show bridge + namespaces
#
# Then run the whole instance stack inside it (gpu mode is netns-clean):
#   SF_NAME=<name> MODE=gpu ./launch.sh --netns
set -euo pipefail

BR="${BR:-br-sf}"
SUBNET="${SUBNET:-10.0.0}"          # a /24
BRIP="${BRIP:-$SUBNET.1}"

need_root() { [ "$(id -u)" = 0 ] || { echo "!! run as root (sudo)" >&2; exit 1; }; }

ensure_bridge() {
  if ! ip link show "$BR" >/dev/null 2>&1; then
    ip link add "$BR" type bridge
    ip addr add "$BRIP/24" dev "$BR"
    ip link set "$BR" up
  fi
  # Let bridged (L2) frames bypass iptables so broadcast discovery isn't filtered
  # by a host FORWARD policy. Best-effort (module may be absent).
  [ -w /proc/sys/net/bridge/bridge-nf-call-iptables ] && \
    echo 0 > /proc/sys/net/bridge/bridge-nf-call-iptables || true
}

up() {
  local name="${1:?name}" octet="${2:?octet}"; need_root
  local ns="ns-$name" vh="vh-$name" vp="vp-$name"
  [ "${#vh}" -le 15 ] || { echo "!! name too long (ifname '$vh' > 15 chars)" >&2; exit 1; }
  ensure_bridge
  ip netns list | grep -qw "$ns" || ip netns add "$ns"
  ip netns exec "$ns" ip link set lo up
  if ! ip link show "$vh" >/dev/null 2>&1; then
    ip link add "$vh" type veth peer name "$vp"
    ip link set "$vh" master "$BR"; ip link set "$vh" up
    ip link set "$vp" netns "$ns"
    ip netns exec "$ns" ip link set "$vp" name eth0
  fi
  ip netns exec "$ns" ip addr flush dev eth0 2>/dev/null || true
  ip netns exec "$ns" ip addr add "$SUBNET.$octet/24" broadcast "$SUBNET.255" dev eth0
  ip netns exec "$ns" ip link set eth0 up
  echo ">> $ns up: eth0 $SUBNET.$octet/24 broadcast $SUBNET.255 on $BR"
}

down() {
  local name="${1:?name}"; need_root
  local ns="ns-$name" vh="vh-$name"
  ip netns list | grep -qw "$ns" && ip netns del "$ns" || true   # also drops its veth peer
  ip link show "$vh" >/dev/null 2>&1 && ip link del "$vh" || true
  echo ">> $ns down"
}

status() {
  echo "bridge $BR:"; ip -br link show "$BR" 2>/dev/null || echo "  (none)"
  echo "namespaces:"; ip netns list 2>/dev/null | grep '^ns-' || echo "  (none)"
}

case "${1:-}" in
  up)     shift; up "$@" ;;
  down)   shift; down "$@" ;;
  status) status ;;
  *) echo "usage: $0 {up <name> <octet>|down <name>|status}" >&2; exit 1 ;;
esac
