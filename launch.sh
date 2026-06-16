#!/usr/bin/env bash
# launch.sh — bring Warcraft III up headless on a per-instance Xvfb, resize its
# window to fill the display, supervise it, and tear everything down on exit.
# (Plan step 1; see CLAUDE.md.)
#
# Env (overridable):
#   DISP    X display to create   (default :2)
#   RES     Xvfb size = game res  (default 1024x768; keep == War3Preferences)
#   PREFIX  WINEPREFIX with WC3    (default ~/.wineGame1)
set -euo pipefail

: "${DISP:=:2}"
: "${RES:=800x600}"
: "${PREFIX:=$HOME/.wine}"
# source-built wine (see bootstrap.sh) installs to /opt/wine; fall back to a
# system `wine` if that's not present.
: "${WINE:=/opt/wine/bin/wine}"
[ -x "$WINE" ] || WINE=wine
WINESERVER="$(dirname "$WINE")/wineserver"; [ -x "$WINESERVER" ] || WINESERVER=wineserver
WC3='C:\Program Files (x86)\Warcraft III\Frozen Throne.exe'
: "${WC3_ARGS:=-opengl}"   # fullscreen fills the display (no black margins);
                           # -opengl is required (D3D8/dxvk path hits a CD gate).
                           # word-split at the call site; override freely.
WIN_TITLE='Warcraft III'

XVFB_PID=""; TWM_PID=""; TWMRC=""
cleanup() {
  WINEPREFIX="$PREFIX" "$WINESERVER" -k 2>/dev/null || true
  [ -n "$TWM_PID" ]  && kill "$TWM_PID"  2>/dev/null || true
  [ -n "$XVFB_PID" ] && kill "$XVFB_PID" 2>/dev/null || true
  [ -n "$TWMRC" ]    && rm -f "$TWMRC"   2>/dev/null || true
}
trap cleanup INT TERM EXIT

# wine renders as a native Wayland client unless we force it off winewayland.drv,
# which leaves the window invisible to X11/xdotool. Disable the wayland driver.
# Overridable: e.g. add d3d8=b,d3d9=b to disable dxvk and route d3d through
# wined3d->GL (so VirtualGL can capture+GPU-accelerate it).
: "${WINEDLLOVERRIDES:=winewayland.drv=d}"
export WINEDLLOVERRIDES
export WINEPREFIX="$PREFIX"

echo ">> Xvfb $DISP ($RES)"
Xvfb "$DISP" -screen 0 "${RES}x24" &
XVFB_PID=$!
sleep 1

# A bare Xvfb has no window manager, so wine's window never gets input focus —
# the X server reports the pointer as over-root and xdotool clicks miss. Run a
# minimal twm (no titlebar/border so it doesn't offset the game) to manage +
# focus the window, the same job mutter does on a real display.
echo ">> twm (window manager)"
TWMRC="$(mktemp)"
cat >"$TWMRC" <<'EOF'
NoGrabServer
RandomPlacement
NoTitle
BorderWidth 0
EOF
DISPLAY="$DISP" twm -f "$TWMRC" &
TWM_PID=$!
sleep 0.5

# GPU acceleration: Xvfb has no GPU (GL falls to llvmpipe/software). VirtualGL
# renders OpenGL offscreen on the real GPU via the EGL render node, then blits to
# the Xvfb window — hardware GL without a GPU X server (coexists with the desktop
# session that owns the card). Falls back to software if vglrun isn't installed.
# NOTE: VirtualGL does not work with this wow64 wine — its faker rides on
# LD_PRELOAD, which wine's preloader scrubs before war3.exe starts, so it never
# reaches the engine (renders black). Default OFF; left opt-in for a non-wow64
# wine or a free-GPU headless Xorg box. Software GL (llvmpipe) is the default.
: "${USE_VGL:=0}"
if [ "$USE_VGL" = 1 ] && command -v vglrun >/dev/null; then
  # vglrun sets LD_PRELOAD only on its direct child; wine re-execs for war3.exe
  # and drops it, so the faker never reaches the engine. EXPORT it instead so the
  # re-exec'd process inherits it. EGL backend -> GPU render node, no GPU X server.
  export VGL_ISACTIVE=1 VGL_DISPLAY=egl VGL_WM=1
  export LD_PRELOAD="libdlfaker.so:libvglfaker.so${LD_PRELOAD:+:$LD_PRELOAD}"
  echo ">> GPU via VirtualGL (exported faker, EGL render node)"
fi

echo ">> launching WC3 ($("$WINE" --version 2>/dev/null || echo wine)) args: $WC3_ARGS"
# shellcheck disable=SC2086 -- intentional word-split of WC3_ARGS
DISPLAY="$DISP" "$WINE" "$WC3" $WC3_ARGS &

# The Frozen Throne.exe launcher makes a transient window then hands off to the
# war3.exe engine, which creates the REAL window. Wait for a war3.exe-owned
# window with real geometry (skip the 1x1 IME/launcher transients), else we
# resize a window that's about to be destroyed.
echo ">> waiting for war3.exe engine window (<=45s)"
WID=""
for i in $(seq 1 90); do
  WPID=$(pgrep -f 'war3\.exe' | head -1 || true)
  if [ -n "$WPID" ]; then
    for w in $(DISPLAY="$DISP" xdotool search --pid "$WPID" --name "$WIN_TITLE" 2>/dev/null); do
      wd=$(DISPLAY="$DISP" xdotool getwindowgeometry "$w" 2>/dev/null | grep -oP 'Geometry: \K[0-9]+' | head -1)
      if [ -n "$wd" ] && [ "$wd" -gt 100 ]; then WID="$w"; break; fi
    done
  fi
  [ -n "$WID" ] && break
  sleep 0.5
done
[ -n "$WID" ] || { echo "!! engine window never appeared" >&2; exit 1; }

# Resize the window to fill the Xvfb at 0,0 so the render matches the display
# (clicks only land on a full-display window — see control.sh / CLAUDE.md).
W="${RES%x*}"; H="${RES#*x}"
DISPLAY="$DISP" xdotool windowmove "$WID" 0 0
DISPLAY="$DISP" xdotool windowsize "$WID" "$W" "$H"

echo ">> up: wid=$WID display=$DISP res=$RES prefix=$PREFIX"
echo ">> supervising — Ctrl+C to tear down."
wait
