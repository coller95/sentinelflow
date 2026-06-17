#!/usr/bin/env bash
# launch.sh — bring Warcraft III up headless, supervise it, tear down clean.
# Two display modes (see CLAUDE.md):
#   MODE=xvfb  (default)  software GL on Xvfb + twm. No GPU; input via xdotool.
#   MODE=gpu              hardware GL via a headless sway (wlroots) on the GPU
#                         render node. Input via a persistent virtual pointer
#                         (tools/vptr); capture via grim. This is the only path
#                         that renders on the real GPU *and* lands clicks.
#   MODE=desktop          attended: render on the host's live session (GNOME :0)
#                         so a human controls it with the real mouse/keyboard
#                         (hosting/setup). No synthetic input.
#
# Writes a session env file ($STATE) the control layer loads to drive the game,
# and (gpu) supervises the per-instance control service (lib/service.py).
#
# Env (overridable):
#   MODE     xvfb | gpu                 (default xvfb)
#   RES      display size = game res    (default 800x600)
#   PREFIX   WINEPREFIX with WC3        (default ~/.wine)
#   SF_NAME  instance name (state key)  (default sf)
#   DISP     X display (xvfb mode)      (default :2)
#   DRM_NODE GPU render node (gpu mode) (default /dev/dri/renderD128)
set -euo pipefail

: "${MODE:=xvfb}"
: "${RES:=640x480}"
: "${PREFIX:=$HOME/.wine}"
: "${SF_NAME:=sf}"
: "${DRM_NODE:=/dev/dri/renderD128}"
: "${XDG_RUNTIME_DIR:=/run/user/$(id -u)}"
export XDG_RUNTIME_DIR

# source-built wine (see bootstrap.sh) installs to /opt/wine; fall back to system.
: "${WINE:=/opt/wine/bin/wine}"
[ -x "$WINE" ] || WINE=wine
WINESERVER="$(dirname "$WINE")/wineserver"; [ -x "$WINESERVER" ] || WINESERVER=wineserver
WC3='C:\Program Files (x86)\Warcraft III\Frozen Throne.exe'
# Renderer is mode-aware: xvfb has no GPU -> software GL via -opengl (the default
# D3D8->DXVK->Vulkan path renders black without hardware Vulkan). gpu/desktop are
# GPU-backed (sway on the render node / mutter), so DXVK->Vulkan works and looks
# like the desktop — no -opengl. `=` (not `:=`) so an explicit empty stays empty;
# override WC3_ARGS to force either way. word-split at the call site.
if [ "$MODE" = xvfb ]; then : "${WC3_ARGS:=-opengl}"; else : "${WC3_ARGS=}"; fi
WIN_TITLE='Warcraft III'
W="${RES%x*}"; H="${RES#*x}"

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # lib/scripts
LIBROOT="$(dirname "$LIB")"                            # lib (siblings: service/, tools/)
ROOT="$(dirname "$LIBROOT")"                           # repo root (.venv, snapshot)
VENV="$ROOT/.venv/bin/python"
STATE_DIR="${SF_STATE_DIR:-$HOME/.local/state/sentinelflow}"
STATE="$STATE_DIR/$SF_NAME.env"
mkdir -p "$STATE_DIR"

# wine renders as a native Wayland client unless forced off winewayland.drv,
# which leaves the window invisible to X11/Xwayland. Disable the wayland driver.
: "${WINEDLLOVERRIDES:=winewayland.drv=d}"
export WINEDLLOVERRIDES WINEPREFIX="$PREFIX"

# --netns[=name]: run the whole stack inside ns-<name> (own udp/6112, shared LAN
# via net.sh's bridge). Re-exec through `ip netns exec` (root) then drop back to
# this user. gpu mode is netns-clean (Wayland sockets live in XDG_RUNTIME_DIR).
NETNS=""
for a in "$@"; do case "$a" in --netns) NETNS="$SF_NAME" ;; --netns=*) NETNS="${a#*=}" ;; esac; done
if [ -n "$NETNS" ] && [ "${SF_IN_NETNS:-0}" != 1 ]; then
  echo ">> re-exec into ns-$NETNS (own network namespace)"
  exec sudo ip netns exec "ns-$NETNS" runuser -u "$(id -un)" -- \
    env SF_IN_NETNS=1 HOME="$HOME" PATH="$PATH" XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" \
        MODE="$MODE" RES="$RES" SF_NAME="$SF_NAME" PREFIX="$PREFIX" DRM_NODE="$DRM_NODE" \
        WINE="$WINE" WINEDLLOVERRIDES="$WINEDLLOVERRIDES" \
        "$LIB/launch.sh"
fi

# ---- per-mode teardown -------------------------------------------------------
XVFB_PID=""; TWM_PID=""; TWMRC=""           # xvfb mode
SWAY_PID=""; VPTR_PID=""; VPTR_FIFO=""; VKBD_PID=""; VKBD_FIFO=""; SWAYCFG=""   # gpu mode
SVC_PID=""                                  # control service (gpu mode)
cleanup() {
  WINEPREFIX="$PREFIX" "$WINESERVER" -k 2>/dev/null || true
  [ -n "$SVC_PID" ] && kill "$SVC_PID" 2>/dev/null || true
  rm -f "$XDG_RUNTIME_DIR/sf-$SF_NAME.url" 2>/dev/null || true
  [ -n "$VKBD_PID" ] && kill "$VKBD_PID" 2>/dev/null || true
  [ -n "$VPTR_PID" ] && kill "$VPTR_PID" 2>/dev/null || true
  [ -n "$SWAY_PID" ] && kill "$SWAY_PID" 2>/dev/null || true
  [ -n "$TWM_PID"  ] && kill "$TWM_PID"  2>/dev/null || true
  [ -n "$XVFB_PID" ] && kill "$XVFB_PID" 2>/dev/null || true
  [ -n "$TWMRC"     ] && rm -f "$TWMRC"     2>/dev/null || true
  [ -n "$SWAYCFG"   ] && rm -f "$SWAYCFG"   2>/dev/null || true
  [ -n "$VPTR_FIFO" ] && rm -f "$VPTR_FIFO" 2>/dev/null || true
  [ -n "$VKBD_FIFO" ] && rm -f "$VKBD_FIFO" 2>/dev/null || true
  rm -f "$STATE" 2>/dev/null || true
}
trap cleanup INT TERM EXIT

# =============================================================================
# xvfb mode — software GL, xdotool input
# =============================================================================
launch_xvfb() {
  : "${DISP:=:2}"
  echo ">> [xvfb] Xvfb $DISP ($RES)"
  Xvfb "$DISP" -screen 0 "${RES}x24" & XVFB_PID=$!
  sleep 1

  # A bare Xvfb has no WM, so wine's window never gets input focus and clicks
  # miss (pointer reads as over-root). A minimal borderless twm focuses it.
  echo ">> [xvfb] twm"
  TWMRC="$(mktemp)"
  printf 'NoGrabServer\nRandomPlacement\nNoTitle\nBorderWidth 0\n' >"$TWMRC"
  DISPLAY="$DISP" twm -f "$TWMRC" & TWM_PID=$!
  sleep 0.5

  echo ">> [xvfb] launching WC3 ($("$WINE" --version 2>/dev/null || echo wine)) args: $WC3_ARGS"
  # shellcheck disable=SC2086
  DISPLAY="$DISP" "$WINE" "$WC3" $WC3_ARGS &

  echo ">> [xvfb] waiting for engine window (<=45s)"
  local WID="" i wpid w wd
  for i in $(seq 1 90); do
    wpid=$(pgrep -f 'war3\.exe' | head -1 || true)
    if [ -n "$wpid" ]; then
      for w in $(DISPLAY="$DISP" xdotool search --pid "$wpid" --name "$WIN_TITLE" 2>/dev/null); do
        wd=$(DISPLAY="$DISP" xdotool getwindowgeometry "$w" 2>/dev/null | grep -oP 'Geometry: \K[0-9]+' | head -1)
        [ -n "$wd" ] && [ "$wd" -gt 100 ] && { WID="$w"; break; }
      done
    fi
    [ -n "$WID" ] && break; sleep 0.5
  done
  [ -n "$WID" ] || { echo "!! engine window never appeared" >&2; exit 1; }

  DISPLAY="$DISP" xdotool windowmove "$WID" 0 0
  DISPLAY="$DISP" xdotool windowsize "$WID" "$W" "$H"

  cat >"$STATE" <<EOF
MODE=xvfb
RES=$RES
PREFIX=$PREFIX
DISPLAY=$DISP
WID=$WID
EOF
  echo ">> [xvfb] up: wid=$WID display=$DISP res=$RES state=$STATE"
}

# =============================================================================
# gpu mode — headless sway on the render node, persistent virtual pointer
# =============================================================================
launch_gpu() {
  [ -e "$DRM_NODE" ] || { echo "!! no render node $DRM_NODE" >&2; exit 1; }
  local VPTR="$LIBROOT/tools/vptr/vptr" VKBD="$LIBROOT/tools/vkbd/vkbd"
  [ -x "$VPTR" ] || { echo ">> [gpu] building vptr"; make -C "$LIBROOT/tools/vptr" >/dev/null; }
  [ -x "$VKBD" ] || { echo ">> [gpu] building vkbd"; make -C "$LIBROOT/tools/vkbd" >/dev/null; }

  # Headless sway: GL renderer on the GPU render node (no DRM-master conflict
  # with a desktop session), one output sized to the game res, no chrome.
  SWAYCFG="$(mktemp)"
  printf 'output HEADLESS-1 resolution %s position 0,0\ndefault_border none\nfocus_follows_mouse no\n' "$RES" >"$SWAYCFG"
  echo ">> [gpu] sway headless ($RES) on $DRM_NODE"
  # Plain & keeps sway a child of this supervisor so `wait` blocks and cleanup
  # can kill it. (setsid would double-fork, hiding sway's real PID from $!.)
  WLR_BACKENDS=headless WLR_RENDERER=gles2 WLR_RENDER_DRM_DEVICE="$DRM_NODE" \
    WLR_LIBINPUT_NO_DEVICES=1 \
    sway -c "$SWAYCFG" >"$STATE_DIR/$SF_NAME.sway.log" 2>&1 &
  SWAY_PID=$!
  local SWAYSOCK="$XDG_RUNTIME_DIR/sway-ipc.$(id -u).$SWAY_PID.sock"
  local i
  for i in $(seq 1 40); do [ -S "$SWAYSOCK" ] && break; sleep 0.25; done
  [ -S "$SWAYSOCK" ] || { echo "!! sway IPC socket never appeared" >&2; exit 1; }
  export SWAYSOCK

  # sway auto-names its wayland socket (wayland-N, ignoring $WAYLAND_DISPLAY) but
  # sets the right value for its exec children — ask one to report it back.
  local WDFILE="$STATE_DIR/$SF_NAME.wd" WLD=""
  swaymsg exec "sh -c 'printf %s \"\$WAYLAND_DISPLAY\" > $WDFILE'" >/dev/null
  for i in $(seq 1 20); do [ -s "$WDFILE" ] && break; sleep 0.1; done
  WLD="$(cat "$WDFILE" 2>/dev/null || true)"; rm -f "$WDFILE"
  [ -n "$WLD" ] || { echo "!! could not resolve sway WAYLAND_DISPLAY" >&2; exit 1; }
  export WAYLAND_DISPLAY="$WLD"

  # Persistent virtual pointer MUST exist before wine: the seat then advertises
  # a pointer so Xwayland creates a wl_pointer and the game window holds pointer
  # focus. A transient (per-call) pointer leaves the cursor "over root" and
  # clicks hit the void. Held open via a FIFO (RW fd, never EOF).
  VPTR_FIFO="$XDG_RUNTIME_DIR/vptr-$SF_NAME.in"
  rm -f "$VPTR_FIFO"; mkfifo "$VPTR_FIFO"
  # fd 9 holds the FIFO read+write so vptr never sees EOF; exec replaces the
  # bash with vptr so $! is vptr's real PID.
  WAYLAND_DISPLAY="$WLD" bash -c \
    "exec 9<>'$VPTR_FIFO'; exec '$VPTR' $W $H <&9" \
    >"$STATE_DIR/$SF_NAME.vptr.log" 2>&1 &
  VPTR_PID=$!
  sleep 0.5
  grep -q "vptr ready" "$STATE_DIR/$SF_NAME.vptr.log" 2>/dev/null \
    || { echo "!! vptr failed to start:" >&2; cat "$STATE_DIR/$SF_NAME.vptr.log" >&2; exit 1; }

  # Persistent virtual keyboard (same rationale as the pointer): the seat keeps
  # a keyboard and the game window keeps keyboard focus, so hotkeys land.
  VKBD_FIFO="$XDG_RUNTIME_DIR/vkbd-$SF_NAME.in"
  rm -f "$VKBD_FIFO"; mkfifo "$VKBD_FIFO"
  WAYLAND_DISPLAY="$WLD" bash -c \
    "exec 9<>'$VKBD_FIFO'; exec '$VKBD' <&9" \
    >"$STATE_DIR/$SF_NAME.vkbd.log" 2>&1 &
  VKBD_PID=$!
  sleep 0.5
  grep -q "vkbd ready" "$STATE_DIR/$SF_NAME.vkbd.log" 2>/dev/null \
    || { echo "!! vkbd failed to start:" >&2; cat "$STATE_DIR/$SF_NAME.vkbd.log" >&2; exit 1; }

  echo ">> [gpu] launching WC3 ($("$WINE" --version 2>/dev/null || echo wine)) args: $WC3_ARGS"
  # shellcheck disable=SC2086 -- WC3_ARGS word-split is intentional
  swaymsg exec "env WINEPREFIX='$PREFIX' WINEDLLOVERRIDES='$WINEDLLOVERRIDES' '$WINE' '$WC3' $WC3_ARGS > '$STATE_DIR/$SF_NAME.wc3.log' 2>&1" >/dev/null

  echo ">> [gpu] waiting for engine window (<=45s)"
  local ready=""
  for i in $(seq 1 90); do
    # the engine window is a full-size xwayland surface named "Warcraft III"
    if swaymsg -t get_tree | grep -q '"name": "Warcraft III"'; then
      pgrep -f 'war3\.exe' >/dev/null && { ready=1; break; }
    fi
    sleep 0.5
  done
  [ -n "$ready" ] || { echo "!! engine window never appeared" >&2; exit 1; }
  sleep 2   # let the menu finish its first GL blit

  # Xwayland display (best-effort, for debugging; capture/input don't need it).
  # Skip :0 — that's the host desktop's Xwayland, not sway's nested one.
  local XW
  XW=$(pgrep -af 'Xwayland' | grep -oP "Xwayland \K:[0-9]+" | grep -vx ':0' | head -1 || true)

  cat >"$STATE" <<EOF
MODE=gpu
RES=$RES
PREFIX=$PREFIX
OUTPUT=HEADLESS-1
SWAYSOCK=$SWAYSOCK
WAYLAND_DISPLAY=$WLD
XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR
VPTR_FIFO=$VPTR_FIFO
VKBD_FIFO=$VKBD_FIFO
DISPLAY=${XW:-}
EOF

  # Control service: attaches to the infra we just brought up (i3ipc + grim +
  # vptr/vkbd) and serves the data-plane (shot/click/key/phase/res) over HTTP.
  # Started here so it's inside the netns (binds eth0, reachable over br-sf) and a
  # child of this supervisor (cleanup kills it). Writes its URL to
  # $XDG_RUNTIME_DIR/sf-$SF_NAME.url for the client (sfctl.py).
  if [ -x "$VENV" ]; then
    echo ">> [gpu] starting control service"
    SF_NAME="$SF_NAME" "$VENV" "$LIBROOT/service/service.py" >"$STATE_DIR/$SF_NAME.svc.log" 2>&1 &
    SVC_PID=$!
    for i in $(seq 1 40); do [ -s "$XDG_RUNTIME_DIR/sf-$SF_NAME.url" ] && break; sleep 0.25; done
    [ -s "$XDG_RUNTIME_DIR/sf-$SF_NAME.url" ] \
      || { echo "!! control service failed to start:" >&2; cat "$STATE_DIR/$SF_NAME.svc.log" >&2; exit 1; }
  else
    echo ">> [gpu] warn: no venv ($VENV) — skipping control service (sf data-plane needs it)" >&2
  fi
  echo ">> [gpu] up: output=HEADLESS-1 res=$RES sway=$SWAY_PID vptr=$VPTR_PID vkbd=$VKBD_PID svc=$SVC_PID state=$STATE"
}

# =============================================================================
# desktop mode — attended: render on the host's live session (GNOME :0) so a
# human controls it with the real mouse/keyboard. Use for hosting/setup while
# headless bots join. No Xvfb/sway/synthetic input.
# =============================================================================
launch_desktop() {
  : "${DISP:=:0}"                 # the host's live Xwayland
  ls "$XDG_RUNTIME_DIR/wayland-0" >/dev/null 2>&1 || echo ">> [desktop] warn: no host wayland-0 — is a desktop session running?" >&2
  echo ">> [desktop] WC3 on $DISP (windowed $RES) — ATTENDED, you drive with the real mouse/keyboard"
  # winewayland off -> a normal X window mutter manages (focus + clicks for free).
  # A virtual desktop keeps it windowed (not grabbing the whole monitor).
  # shellcheck disable=SC2086
  DISPLAY="$DISP" "$WINE" explorer "/desktop=sf-$SF_NAME,$RES" "$WC3" $WC3_ARGS &

  echo ">> [desktop] waiting for engine window (<=60s)"
  local WID="" i wpid w wd
  for i in $(seq 1 120); do
    wpid=$(pgrep -f 'war3\.exe' | head -1 || true)
    if [ -n "$wpid" ]; then
      # the virtual-desktop window carries the render; take the biggest pid window.
      for w in $(DISPLAY="$DISP" xdotool search --pid "$wpid" 2>/dev/null); do
        wd=$(DISPLAY="$DISP" xdotool getwindowgeometry "$w" 2>/dev/null | grep -oP 'Geometry: \K[0-9]+' | head -1)
        [ -n "$wd" ] && [ "$wd" -gt 100 ] && { WID="$w"; break; }
      done
    fi
    [ -n "$WID" ] && break; sleep 0.5
  done
  [ -n "$WID" ] || { echo "!! engine window never appeared" >&2; exit 1; }

  cat >"$STATE" <<EOF
MODE=desktop
RES=$RES
PREFIX=$PREFIX
DISPLAY=$DISP
WID=$WID
EOF
  echo ">> [desktop] up: wid=$WID display=$DISP res=$RES — window is on your monitor"
}

# ---- dispatch ----------------------------------------------------------------
case "$MODE" in
  xvfb)    launch_xvfb ;;
  gpu)     launch_gpu ;;
  desktop) launch_desktop ;;
  *) echo "!! unknown MODE=$MODE (want xvfb|gpu|desktop)" >&2; exit 1 ;;
esac

echo ">> supervising — Ctrl+C to tear down."
wait
