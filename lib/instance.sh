#!/usr/bin/env bash
# instance.sh — create / run / destroy a single headless WC3 instance as a unit.
# Each instance is independent: its own prefix copy, netns (own udp/6112 on the
# shared br-sf bridge), sway/vptr/vkbd, state file. Composes prefix.sh + net.sh
# + launch.sh --netns so one command bootstraps a fresh instance. (See CLAUDE.md.)
#
#   ./instance.sh up      <name> <octet>   provision (prefix + netns) + launch
#   ./instance.sh down    <name>           stop the running stack + remove its netns
#   ./instance.sh destroy <name>           down + delete its prefix copy
#   ./instance.sh list                     show instances (prefix / netns / running)
#
# Then drive it: SF_NAME=<name> ./control.sh phase|click|key|view
# Env: MODE (default gpu), plus launch.sh's (RES, DRM_NODE, ...).
set -euo pipefail

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_DIR="${SF_STATE_DIR:-$HOME/.local/state/sentinelflow}"
PREFIX_ROOT="${SF_PREFIX_DIR:-$HOME/.local/share/sentinelflow/prefixes}"
: "${MODE:=gpu}"
SUDO="${SUDO-sudo}"

up() {
  local name="${1:?name}" octet="${2:?octet}" prefix
  local ns="ns-$name"
  # Already running? Relaunching a live instance starts a second stack over the
  # same netns and orphans the input pipes (vptr/vkbd FIFOs) — capture still
  # works but clicks/keys land nowhere. Make `up` idempotent: no-op if live.
  if ip netns list 2>/dev/null | grep -qw "$ns" && [ -n "$($SUDO ip netns pids "$ns" 2>/dev/null)" ]; then
    echo ">> $name already running — leaving it (use 'down $name' first to restart)" >&2
    return 0
  fi
  mkdir -p "$STATE_DIR"
  prefix="$("$LIB/prefix.sh" up "$name")"      # idempotent full copy of golden
  "$LIB/net.sh" up "$name" "$octet"            # idempotent netns + bridge
  echo ">> launching $name (mode=$MODE)"
  # Detached supervisor: nohup survives this shell; --netns re-execs into ns-<name>
  # (passwordless ip). Children are cleaned by launch.sh's trap on teardown.
  PREFIX="$prefix" SF_NAME="$name" MODE="$MODE" \
    nohup "$LIB/launch.sh" --netns >"$STATE_DIR/$name.launch.log" 2>&1 &
  disown
  echo ">> $name up — log: $STATE_DIR/$name.launch.log"
  echo "   drive: SF_NAME=$name ./control.sh phase"
}

down() {
  local name="${1:?name}"; local ns="ns-$name" p
  # Kill everything in the namespace (launcher, sway, vptr, vkbd, wine) by pid —
  # robust vs the netns/sudo re-exec chain that masks process patterns.
  if ip netns list 2>/dev/null | grep -qw "$ns"; then
    for p in $($SUDO ip netns pids "$ns" 2>/dev/null); do kill "$p" 2>/dev/null || true; done
    sleep 1
    for p in $($SUDO ip netns pids "$ns" 2>/dev/null); do kill -9 "$p" 2>/dev/null || true; done
  fi
  WINEPREFIX="$("$LIB/prefix.sh" path "$name")" wineserver -k 2>/dev/null || true
  "$LIB/net.sh" down "$name"
  rm -f "$STATE_DIR/$name.env" "$STATE_DIR/$name.launch.log"
  echo ">> $name down"
}

destroy() {
  local name="${1:?name}"
  down "$name"
  "$LIB/prefix.sh" down "$name"
  echo ">> $name destroyed"
}

list() {
  printf '%-12s %-8s %-8s %-8s\n' NAME PREFIX NETNS RUNNING
  local d name running
  for d in "$PREFIX_ROOT"/*/; do
    [ -d "$d" ] || continue
    name="$(basename "$d")"
    running=no
    ip netns list 2>/dev/null | grep -qw "ns-$name" && \
      [ -n "$($SUDO ip netns pids "ns-$name" 2>/dev/null)" ] && running=yes
    printf '%-12s %-8s %-8s %-8s\n' "$name" yes \
      "$(ip netns list 2>/dev/null | grep -qw "ns-$name" && echo up || echo -)" "$running"
  done
}

case "${1:-}" in
  up)      shift; up "$@" ;;
  down)    shift; down "$@" ;;
  destroy) shift; destroy "$@" ;;
  list)    list ;;
  *) echo "usage: $0 {up <name> <octet>|down <name>|destroy <name>|list}" >&2; exit 1 ;;
esac
