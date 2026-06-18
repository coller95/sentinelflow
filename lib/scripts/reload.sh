#!/usr/bin/env bash
# reload.sh — restart ONLY the control service for a running instance, leaving
# sway + wine (the live game) untouched. After editing the python control plane
# (lib/service/*), pick up the change WITHOUT exiting the game: the service holds
# no game state — it reattaches (i3ipc/grim/XTEST all reconnect) and the bot keeps
# its place (lobby / in_game).
#
#   sf reload <name>
#
# Why this works: launch.sh ends in a no-arg `wait` (blocks until ALL its children
# exit) with a teardown trap on EXIT. Killing the service alone does NOT release
# that wait (sway is still a child), so the supervisor keeps running and nothing
# tears down. We kill the service pid (PIDs are global — netns is not a PID ns) and
# relaunch service.py inside the netns with the same env (the service reads the
# authoritative state file via load_state, so SF_NAME is all it needs).
set -euo pipefail

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # lib/scripts
LIBROOT="$(dirname "$LIB")"                            # lib
ROOT="$(dirname "$LIBROOT")"                           # repo root
VENV="$ROOT/.venv/bin/python"
STATE_DIR="${SF_STATE_DIR:-$HOME/.local/state/sentinelflow}"
SUDO="${SUDO-sudo}"
SVC="$LIBROOT/service/core/service.py"

name="${1:?usage: sf reload <name>}"
ns="ns-$name"
STATE="$STATE_DIR/$name.env"
[ -f "$STATE" ] || { echo "!! no session state at $STATE — is $name up?" >&2; exit 1; }
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# Locate the running service pid. PIDs are global; scope to the instance's netns
# (if any) and match the service.py cmdline so we never hit another instance's.
in_netns=0
ip netns list 2>/dev/null | grep -qw "$ns" && in_netns=1
pids=""
if [ "$in_netns" = 1 ]; then
  pids="$($SUDO ip netns pids "$ns" 2>/dev/null || true)"
else
  pids="$(pgrep -f "$SVC" || true)"
fi
svc=""
for p in $pids; do
  tr '\0' ' ' <"/proc/$p/cmdline" 2>/dev/null | grep -q "$SVC" && svc="$p"
done

if [ -n "$svc" ]; then
  echo ">> [reload] stopping service pid $svc (game stays up)"
  kill "$svc" 2>/dev/null || true
  for _ in $(seq 1 20); do kill -0 "$svc" 2>/dev/null || break; sleep 0.2; done
else
  echo ">> [reload] no running service found — starting fresh"
fi
rm -f "$XDG_RUNTIME_DIR/sf-$name.url"

# Relaunch the service. Inside the netns when the instance is namespaced (so it
# binds eth0 / br-sf like launch.sh did); plain background otherwise. Detached
# (nohup+disown) so it survives this shell; the supervisor's no-arg `wait` still
# blocks on sway, so the stack is intact.
echo ">> [reload] starting service ($name)"
runner=""
[ "$in_netns" = 1 ] && runner="$SUDO ip netns exec $ns runuser -u $(id -un) --"
$runner env SF_NAME="$name" SF_APP="${SF_APP:-wc3}" XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" \
  HOME="$HOME" PATH="$PATH" \
  nohup "$VENV" "$SVC" >>"$STATE_DIR/$name.svc.log" 2>&1 &
disown

for _ in $(seq 1 40); do [ -s "$XDG_RUNTIME_DIR/sf-$name.url" ] && break; sleep 0.25; done
if [ -s "$XDG_RUNTIME_DIR/sf-$name.url" ]; then
  echo ">> [reload] $name service up: $(cat "$XDG_RUNTIME_DIR/sf-$name.url")"
else
  echo "!! [reload] service did not come up — tail $STATE_DIR/$name.svc.log:" >&2
  tail -5 "$STATE_DIR/$name.svc.log" >&2 || true
  exit 1
fi
