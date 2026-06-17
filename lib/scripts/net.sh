#!/usr/bin/env bash
# net.sh — one L2 bridge + per-instance network namespaces so multiple headless
# WC3 instances each get their OWN udp/6112 (no host-wide bind collision) yet
# still share a single LAN broadcast domain, so they discover each other's
# games. Bridged frames are L2: 255.255.255.255 broadcast floods to every netns
# on the bridge. (See CLAUDE.md.)
#
#   ./net.sh up   <name> <octet>   create/attach ns-<name> at 10.0.0.<octet>
#   ./net.sh down <name>           tear it down (bridge left intact)
#   ./net.sh status                show bridge + namespaces
#
# Privileged ops go through $SUDO (default "sudo"); only `ip` and `sysctl` need
# root, so a scoped NOPASSWD rule avoids password prompts (see CLAUDE.md):
#   ubuntu ALL=(root) NOPASSWD: /usr/sbin/ip, /usr/sbin/sysctl
# Already root? run with SUDO= ./net.sh ...
#
# Then run the instance stack inside it (gpu mode is netns-clean):
#   SF_NAME=<name> MODE=gpu ./launch.sh --netns
set -euo pipefail

BR="${BR:-br-sf}"
SUBNET="${SUBNET:-10.0.0}"          # a /24
BRIP="${BRIP:-$SUBNET.1}"
SUDO="${SUDO-sudo}"                  # privileged-op prefix; SUDO= to run as root

ensure_bridge() {
  if ! ip link show "$BR" >/dev/null 2>&1; then
    $SUDO ip link add "$BR" type bridge
    $SUDO ip addr add "$BRIP/24" dev "$BR"
    $SUDO ip link set "$BR" up
  fi
  # Let bridged (L2) frames bypass iptables so broadcast discovery isn't filtered
  # by a host FORWARD policy. Best-effort (module may be absent).
  $SUDO sysctl -wq net.bridge.bridge-nf-call-iptables=0 2>/dev/null || true
}

up() {
  local name="${1:?name}" octet="${2:?octet}"
  local ns="ns-$name" vh="vh-$name" vp="vp-$name"
  [ "${#vh}" -le 15 ] || { echo "!! name too long (ifname '$vh' > 15 chars)" >&2; exit 1; }
  ensure_bridge
  ip netns list | grep -qw "$ns" || $SUDO ip netns add "$ns"
  $SUDO ip netns exec "$ns" ip link set lo up
  if ! ip link show "$vh" >/dev/null 2>&1; then
    $SUDO ip link add "$vh" type veth peer name "$vp"
    $SUDO ip link set "$vh" master "$BR"; $SUDO ip link set "$vh" up
    $SUDO ip link set "$vp" netns "$ns"
    $SUDO ip netns exec "$ns" ip link set "$vp" name eth0
  fi
  $SUDO ip netns exec "$ns" ip addr flush dev eth0 2>/dev/null || true
  $SUDO ip netns exec "$ns" ip addr add "$SUBNET.$octet/24" broadcast "$SUBNET.255" dev eth0
  $SUDO ip netns exec "$ns" ip link set eth0 up
  # WC3 LAN discovery sends to the LIMITED broadcast 255.255.255.255, which has
  # no route in a fresh netns (only the /24) — without this the announce/search
  # packets never egress eth0 and instances can't see each other's games.
  $SUDO ip netns exec "$ns" ip route replace 255.255.255.255 dev eth0
  echo ">> $ns up: eth0 $SUBNET.$octet/24 broadcast $SUBNET.255 on $BR"
}

down() {
  local name="${1:?name}"
  local ns="ns-$name" vh="vh-$name"
  # delete only if present; || true swallows any failure (idempotent teardown)
  # shellcheck disable=SC2015
  ip netns list | grep -qw "$ns" && $SUDO ip netns del "$ns" || true   # also drops its veth peer
  # shellcheck disable=SC2015
  ip link show "$vh" >/dev/null 2>&1 && $SUDO ip link del "$vh" || true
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
