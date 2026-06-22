#!/usr/bin/env bash
# entrypoint.sh — one image, two roles. Docker already gives each container its
# OWN network namespace + veth, so net.sh's host bridge/netns is unnecessary
# here: instances sharing one user-defined docker bridge (10.0.0.0/24) form one
# L2 domain, exactly like br-sf, so WC3's 255.255.255.255 LAN-discovery broadcast
# floods between them. (See docker/README.md.)
#
#   SF_ROLE=daemon    -> run sfd (the control daemon + dashboard, :9000)
#   SF_ROLE=instance  -> provision a per-instance prefix + launch the WC3 stack
set -euo pipefail

ROLE="${SF_ROLE:-instance}"
mkdir -p "$XDG_RUNTIME_DIR" "$SF_URL_DIR" "$SF_STATE_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

if [ "$ROLE" = daemon ]; then
  echo ">> [docker] role=daemon — sfd on :${SFD_PORT:-9000}"
  exec /app/sfd "${SFD_PORT:-9000}"
fi

# ---- instance role ----------------------------------------------------------
: "${SF_NAME:?SF_NAME required for an instance container}"
[ -e "$DRM_NODE" ] || { echo "!! no render node $DRM_NODE — pass --device /dev/dri" >&2; exit 1; }
[ -f "$GOLDEN/drive_c/Program Files (x86)/Warcraft III/Frozen Throne.exe" ] || {
  echo "!! no WC3 at \$GOLDEN ($GOLDEN) — bind-mount your golden WINEPREFIX there (see docker/README.md)" >&2
  exit 1; }

# WC3 LAN discovery sends to the LIMITED broadcast 255.255.255.255, which has no
# route in a fresh netns (only the /24) — without this the announce/search
# packets never egress eth0 and instances can't see each other. Needs NET_ADMIN.
if ! ip route replace 255.255.255.255 dev eth0 2>/dev/null; then
  echo ">> [docker] warn: could not add 255.255.255.255 route (grant cap_add: NET_ADMIN) — LAN discovery may fail" >&2
fi

# Per-instance WINEPREFIX: an idempotent full copy of the bind-mounted golden
# (own wineserver/registry/saves; distinct LAN player name). Lands in the
# /prefixes volume so it survives restarts (copied once, ~3G).
echo ">> [docker] provisioning prefix for $SF_NAME (GOLDEN=$GOLDEN -> $SF_PREFIX_DIR)"
prefix="$(/app/lib/scripts/prefix.sh up "$SF_NAME")"
# `cp -a` from the bind-mounted golden preserves the HOST uid (e.g. 1000), but
# wine refuses a prefix "not owned by you" — chown it to whoever we run as.
if [ "$(stat -c %u "$prefix")" != "$(id -u)" ]; then
  echo ">> [docker] chown $prefix -> $(id -u):$(id -g)"
  chown -R "$(id -u):$(id -g)" "$prefix"
fi

# DXVK (D3D8/9 -> Vulkan on the Intel ANV) instead of wined3d (D3D -> OpenGL):
# the prefix already overrides d3d8/d3d9/dxgi=native, so dropping DXVK's x32 dlls
# into syswow64 activates it. DXVK_FRAME_RATE caps the otherwise-uncapped engine
# (the biggest CPU win — headless WC3 spins a core rendering 1000s of fps). Exported
# so they propagate through launch.sh -> sway -> the war3 process. SF_DXVK=0 opts out
# (revert fully by recreating the prefix volume). DXVK auto-prefers a real GPU over
# the llvmpipe (CPU) Vulkan device; if it ever picks wrong, pin it by exporting
# DXVK_FILTER_DEVICE_NAME (e.g. "Iris" on this box, "Arc" on the A770 — so NOT
# defaulted here, since a wrong pin would leave the A770 with no device).
if [ "${SF_DXVK:-1}" != 0 ]; then
  sys32="$prefix/drive_c/windows/syswow64"
  if [ -d /opt/dxvk/x32 ] && [ -d "$sys32" ]; then
    cp -f /opt/dxvk/x32/d3d8.dll /opt/dxvk/x32/d3d9.dll /opt/dxvk/x32/dxgi.dll "$sys32/"
    export DXVK_FRAME_RATE="${DXVK_FRAME_RATE:-30}"
    export DXVK_STATE_CACHE_PATH="$SF_STATE_DIR" DXVK_LOG_PATH="$SF_STATE_DIR"
    [ -n "${DXVK_FILTER_DEVICE_NAME:-}" ] && export DXVK_FILTER_DEVICE_NAME
    echo ">> [docker] DXVK active (x32 -> syswow64), cap=${DXVK_FRAME_RATE}fps"
  else
    echo ">> [docker] warn: SF_DXVK set but /opt/dxvk/x32 or syswow64 missing — staying on wined3d" >&2
  fi
fi

# launch.sh (gpu mode) owns the supervised stack + its own teardown trap (which
# now removes $SF_URL_DIR/sf-$SF_NAME.url). NO --netns: docker is our netns.
echo ">> [docker] launching $SF_NAME (gpu, autoplay='${SF_AUTOPLAY:-}')"
exec env PREFIX="$prefix" MODE=gpu SF_NAME="$SF_NAME" \
  SF_AUTOPLAY="${SF_AUTOPLAY:-}" SF_URL_DIR="$SF_URL_DIR" \
  /app/lib/scripts/launch.sh
