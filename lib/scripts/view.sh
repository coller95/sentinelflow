#!/usr/bin/env bash
# view.sh — live remote view via wayvnc (wlroots screencopy + virtual input: watch
# AND drive). gpu mode only. A separate flow from the control service: it's a
# long-running viewer over the network (netns + sudo), not a request/reply call.
#
#   sf view <name>
#
# If the instance is in a netns, wayvnc runs inside it bound to all addrs;
# connect over the bridge to the netns IP. VNC_PORT default 5900. Background;
# logs to /tmp/wayvnc-<name>.log.
set -euo pipefail

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
: "${SF_NAME:=sf}"
STATE_DIR="${SF_STATE_DIR:-$HOME/.local/state/sentinelflow}"
STATE="$STATE_DIR/$SF_NAME.env"
[ -f "$STATE" ] || { echo "!! no session state at $STATE (run launch.sh?)" >&2; exit 1; }
# shellcheck disable=SC1090
. "$STATE"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

[ "$MODE" = gpu ] || { echo "!! view needs gpu mode (got $MODE)" >&2; exit 1; }
command -v wayvnc >/dev/null || { echo "!! wayvnc not installed (sudo apt install -y wayvnc)" >&2; exit 1; }

port="${VNC_PORT:-5900}"; ns="ns-$SF_NAME"; runner=""; ip="127.0.0.1"
if ip netns list 2>/dev/null | grep -qw "$ns"; then
  runner="sudo ip netns exec $ns runuser -u $(id -un) --"
  ip=$(sudo ip netns exec "$ns" ip -4 -br addr show eth0 2>/dev/null | grep -oP '\d+(\.\d+){3}' | head -1)
fi
# -S: per-instance control socket. wayvnc's default ctl socket lives in
# XDG_RUNTIME_DIR (shared filesystem, even across netns) so a second instance
# would refuse to start ("Another wayvnc process is already running").
$runner env XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" WAYLAND_DISPLAY="$WAYLAND_DISPLAY" \
  wayvnc -S "$XDG_RUNTIME_DIR/wayvnc-$SF_NAME.ctl" 0.0.0.0 "$port" >"/tmp/wayvnc-$SF_NAME.log" 2>&1 &
sleep 1
echo "wayvnc up on ${ip}:${port}  ->  remote-viewer vnc://${ip}:${port}"
