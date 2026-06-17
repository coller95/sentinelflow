#!/usr/bin/env bash
# control.sh — screenshot the headless game and send input that actually lands.
# Reads the session env written by launch.sh ($STATE) and drives the right
# backend for the active MODE (see CLAUDE.md):
#   gpu     : capture = grim (composited GPU frame); click = persistent vptr
#             (absolute motion + button over the sway output). No X roundtrip.
#   xvfb    : capture = scrot; click = xdotool windowfocus+mousemove+click (a
#             REAL XTEST event — raw XSendEvent is dropped by wine and misses).
#   desktop : attended (human drives on the real monitor). Visual-only — GNOME
#             blocks headless capture/inject; shot/move/click/key are no-ops.
#
# Coordinates are output/root pixels (the window fills the display at 0,0).
# Re-derive dynamic positions from the live frame — never hardcode a position
# that can move (lobby/menus shift; survival state is time-bounded).
#
# Usage:
#   ./control.sh shot  [out.png]      capture a frame (default /tmp/<name>.png)
#   ./control.sh move  X Y            position the pointer
#   ./control.sh click X Y            move + left-click
#   ./control.sh key   K              type a key (single char; xvfb also: names)
#   ./control.sh phase                capture a frame and print the detected phase
#   ./control.sh view                 live remote view via wayvnc (gpu; netns-aware)
#   ./control.sh ls                   print the resolved session env
set -euo pipefail

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$LIB")"
: "${SF_NAME:=sf}"
STATE_DIR="${SF_STATE_DIR:-$HOME/.local/state/sentinelflow}"
STATE="$STATE_DIR/$SF_NAME.env"
[ -f "$STATE" ] || { echo "!! no session state at $STATE (run launch.sh?)" >&2; exit 1; }
# shellcheck disable=SC1090
. "$STATE"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

shot() {
  local out="${1:-/tmp/$SF_NAME.png}"
  case "$MODE" in
    gpu)
      WAYLAND_DISPLAY="$WAYLAND_DISPLAY" grim -o "$OUTPUT" "$out"
      ;;
    xvfb)
      # `import -window root` races the GL blit and can return a stale frame; scrot is reliable.
      DISPLAY="$DISPLAY" scrot -o "$out"
      ;;
    desktop)
      # GNOME-Wayland blocks headless capture: grim is wlroots-only, root
      # XGetImage returns black (compositor), GNOME Shell DBus is AccessDenied.
      # Attended mode is visual-only — watch it on the monitor; use MODE=gpu for
      # programmatic capture.
      echo "!! desktop is attended/visual-only — GNOME blocks headless capture (use MODE=gpu)" >&2
      return 1
      ;;
    *) echo "!! unknown MODE=$MODE" >&2; return 1 ;;
  esac
  echo "$out"
}

move() {
  local x="$1" y="$2"
  case "$MODE" in
    gpu)     printf 'abs %d %d\n' "$x" "$y" > "$VPTR_FIFO" ;;
    xvfb)    DISPLAY="$DISPLAY" xdotool mousemove "$x" "$y" ;;
    desktop) echo "!! desktop is attended — use the real mouse" >&2; return 1 ;;
    *) echo "!! unknown MODE=$MODE" >&2; return 1 ;;
  esac
}

click() {
  local x="$1" y="$2"
  case "$MODE" in
    gpu)
      # WC3 is picky about clicks: it registers one only if the button lands on
      # an ALREADY hovered widget, and a zero-duration press (instant
      # press+release) can be dropped — especially in-game. So make it human-like:
      # move, let a render frame process the hover (CLICK_SETTLE), press, HOLD
      # (CLICK_HOLD), then release. All timings overridable.
      printf 'abs %d %d\n' "$x" "$y" > "$VPTR_FIFO"
      sleep "${CLICK_SETTLE:-0.2}"
      printf 'down\n' > "$VPTR_FIFO"
      sleep "${CLICK_HOLD:-0.09}"
      printf 'up\n' > "$VPTR_FIFO"
      ;;
    xvfb)
      # The engine window id changes across menu transitions, so the WID from
      # launch goes stale — re-derive the live "Warcraft III" window each click.
      local wid
      wid=$(DISPLAY="$DISPLAY" xdotool search --name "Warcraft III" 2>/dev/null | tail -1)
      [ -n "$wid" ] || { echo "!! no Warcraft III window on $DISPLAY" >&2; return 1; }
      DISPLAY="$DISPLAY" xdotool windowfocus --sync "$wid"
      DISPLAY="$DISPLAY" xdotool mousemove "$x" "$y"
      sleep "${CLICK_SETTLE:-0.2}"   # let a frame register the hover before the press
      DISPLAY="$DISPLAY" xdotool click 1
      ;;
    desktop) echo "!! desktop is attended — use the real mouse" >&2; return 1 ;;
    *) echo "!! unknown MODE=$MODE" >&2; return 1 ;;
  esac
}

# Map a named key to its Linux evdev keycode (case-insensitive); echo nothing
# for anything that isn't a recognised name, so a single char falls through to
# the ASCII path. WC3 leans on these (F9-F12 menus, Esc, arrows) and vkbd's
# ASCII map can't reach them — `sf key F11` would otherwise send the chars F,1,1.
evdev_name() {
  case "$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" in
    f1) echo 59;; f2) echo 60;; f3) echo 61;; f4) echo 62;;
    f5) echo 63;; f6) echo 64;; f7) echo 65;; f8) echo 66;;
    f9) echo 67;; f10) echo 68;; f11) echo 87;; f12) echo 88;;
    esc|escape) echo 1;; enter|return) echo 28;; tab) echo 15;;
    space) echo 57;; backspace|bksp) echo 14;; delete|del) echo 111;;
    up) echo 103;; down) echo 108;; left) echo 105;; right) echo 106;;
    *) echo "";;
  esac
}

key() {
  local k="$1"   # a single char (l, a) OR a key name (F11, Esc, Up). xvfb also takes xdotool names.
  local code; code="$(evdev_name "$k")"
  case "$MODE" in
    gpu)
      # Named key -> raw evdev (vkbd 'kc'); otherwise the single ASCII char.
      if [ -n "$code" ]; then printf 'kc %s\n' "$code" > "$VKBD_FIFO"
      else printf 'key %s\n' "${k:0:1}" > "$VKBD_FIFO"; fi
      ;;
    xvfb)
      local wid
      wid=$(DISPLAY="$DISPLAY" xdotool search --name "Warcraft III" 2>/dev/null | tail -1)
      [ -n "$wid" ] || { echo "!! no Warcraft III window on $DISPLAY" >&2; return 1; }
      DISPLAY="$DISPLAY" xdotool windowfocus --sync "$wid"
      DISPLAY="$DISPLAY" xdotool key "$k"
      ;;
    desktop) echo "!! desktop is attended — use the real keyboard" >&2; return 1 ;;
    *) echo "!! unknown MODE=$MODE" >&2; return 1 ;;
  esac
}

phase() {
  # always capture to a temp frame; pass any flags (--json, --anchor NAME) through.
  local f="/tmp/$SF_NAME-phase.png"
  shot "$f" >/dev/null
  "$ROOT/.venv/bin/python" "$LIB/detect.py" "$f" "$@"
}

# Live remote view via wayvnc (wlroots screencopy + virtual input — watch AND
# drive). gpu mode only. If the instance is in a netns, wayvnc runs inside it
# bound to all addrs; connect over the bridge to the netns IP. VNC_PORT default
# 5900. Runs in the background; logs to /tmp/wayvnc-<name>.log.
view() {
  [ "$MODE" = gpu ] || { echo "!! view needs gpu mode (got $MODE)" >&2; return 1; }
  command -v wayvnc >/dev/null || { echo "!! wayvnc not installed (sudo apt install -y wayvnc)" >&2; return 1; }
  local port="${VNC_PORT:-5900}" ns="ns-$SF_NAME" runner="" ip="127.0.0.1"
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
}

# Scan the live page and list every available decision: the present anchors are
# the clickable buttons (with live coords), so this is the move-set on this
# screen. `actions --watch` re-scans every ACTIONS_INTERVAL (default 2s),
# clearing between scans so you watch the options change — Ctrl-C to stop.
actions() {
  if [ "${1:-}" = "--watch" ]; then
    while true; do
      printf '\033[H\033[2J'
      echo "[$SF_NAME] $(date +%T)"
      phase --actions || true
      sleep "${ACTIONS_INTERVAL:-2}"
    done
  else
    phase --actions
  fi
}

case "${1:-}" in
  shot)    shift; shot "$@" ;;
  move)    shift; move "$@" ;;
  click)   shift; click "$@" ;;
  key)     shift; key "$@" ;;
  phase)   shift; phase "$@" ;;
  actions) shift; actions "$@" ;;
  view)    shift; view "$@" ;;
  ls)      cat "$STATE" ;;
  *) echo "usage: $0 {shot [out.png]|move X Y|click X Y|key K|phase|actions [--watch]|view|ls}" >&2; exit 1 ;;
esac
