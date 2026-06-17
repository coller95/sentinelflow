#!/usr/bin/env bash
# prefix.sh — per-instance WINEPREFIX provisioning. Each instance needs its own
# prefix: wineserver is per-prefix, so a shared prefix means a shared wineserver
# + registry + config + saves (instances fight, no isolation). This makes an
# isolated full copy of a golden prefix per instance. (See CLAUDE.md.)
#
#   ./prefix.sh up   <name>   copy golden -> per-instance prefix (idempotent)
#   ./prefix.sh down <name>   kill its wineserver + delete the prefix
#   ./prefix.sh path <name>   print the prefix path (for PREFIX=...)
#   ./prefix.sh status        list provisioned prefixes
#
# Compose with launch.sh:
#   ./prefix.sh up sf1
#   PREFIX="$(./prefix.sh path sf1)" SF_NAME=sf1 MODE=gpu ./launch.sh --netns
set -euo pipefail

GOLDEN="${GOLDEN:-$HOME/.wine}"                 # source prefix (built by bootstrap.sh)
ROOT="${SF_PREFIX_DIR:-$HOME/.local/share/sentinelflow/prefixes}"
WC3_REL="drive_c/Program Files (x86)/Warcraft III/Frozen Throne.exe"

WINE="${WINE:-/opt/wine/bin/wine}"; [ -x "$WINE" ] || WINE=wine
WINESERVER="$(dirname "$WINE")/wineserver"; [ -x "$WINESERVER" ] || WINESERVER=wineserver

path() { echo "$ROOT/$1"; }

up() {
  local name="${1:?name}" dst; dst="$(path "$name")"
  if [ -f "$dst/$WC3_REL" ]; then
    echo ">> prefix $name already provisioned: $dst" >&2; echo "$dst"; return
  fi
  [ -f "$GOLDEN/$WC3_REL" ] || { echo "!! golden prefix has no WC3 at $GOLDEN (run bootstrap.sh?)" >&2; exit 1; }
  mkdir -p "$ROOT"
  echo ">> copying golden prefix -> $dst (full copy, ~$(du -sh "$GOLDEN" 2>/dev/null | cut -f1))" >&2
  cp -a "$GOLDEN" "$dst.tmp"
  # Distinct LAN player name per instance, else every instance shows up as the
  # golden prefix's name ("Host") and host/joiners are indistinguishable in the
  # game list. The name is the WC3 registry value userlocal under
  # [...\Warcraft III\String]; set it on the fresh copy (no wineserver yet, so
  # the edit can't race wine rewriting user.reg on exit). PLAYER_NAME overrides.
  local pname="${PLAYER_NAME:-$name}"
  sed -i "s/^\"userlocal\"=\".*\"/\"userlocal\"=\"$pname\"/" "$dst.tmp/user.reg"
  mv "$dst.tmp" "$dst"          # atomic: a half-copy never looks provisioned
  echo ">> player name: $pname" >&2
  echo "$dst"
}

down() {
  local name="${1:?name}" dst; dst="$(path "$name")"
  [ -d "$dst" ] || { echo ">> prefix $name not present" >&2; return; }
  WINEPREFIX="$dst" "$WINESERVER" -k 2>/dev/null || true
  rm -rf "$dst" "$dst.tmp"
  echo ">> prefix $name removed"
}

status() {
  echo "prefix root: $ROOT"
  # listing prefix dir names for display; names are instance ids (no globs)
  # shellcheck disable=SC2012
  [ -d "$ROOT" ] && ls -1 "$ROOT" 2>/dev/null | sed 's/^/  /' || echo "  (none)"
}

case "${1:-}" in
  up)     shift; up "$@" ;;
  down)   shift; down "$@" ;;
  path)   shift; path "${1:?name}" ;;
  status) status ;;
  *) echo "usage: $0 {up <name>|down <name>|path <name>|status}" >&2; exit 1 ;;
esac
