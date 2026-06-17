#!/usr/bin/env bash
# bootstrap.sh — build wine from source + the project tooling. Cross-distro
# (Debian/Ubuntu apt, Arch pacman) so the same setup ports to Arch Linux.
#
# Wine is built WoW64-style: --enable-archs=i386,x86_64 produces ONE x86_64
# host build whose PE side covers both 32- and 64-bit Windows apps (via mingw),
# so 32-bit WC3 runs with NO i386 host libraries / multiarch. Installs to
# $WINE_INSTALL; launch.sh/control.sh use $WINE_INSTALL/bin/wine via $WINE.
#
# Env (overridable):
#   WINE_VERSION   wine release to build      (default 11.11)
#   WINE_INSTALL   install prefix             (default /opt/wine)
#   BUILD_DIR      scratch build dir          (default /tmp/wine-build)
#   JOBS           parallel make jobs         (default nproc)
#   PREFIX         WC3 WINEPREFIX               (default ~/.wine)
#   WC3_ARCHIVE    prefix snapshot to restore   (default ./war3-prefix.tar.zst)
set -euo pipefail

WINE_VERSION="${WINE_VERSION:-11.11}"
WINE_INSTALL="${WINE_INSTALL:-/opt/wine}"
BUILD_DIR="${BUILD_DIR:-/tmp/wine-build}"
JOBS="${JOBS:-$(nproc)}"
PREFIX="${PREFIX:-$HOME/.wine}"
LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # lib/scripts
LIBROOT="$(dirname "$LIB")"                            # lib (siblings: service/, tools/)
ROOT="$(dirname "$LIBROOT")"                           # repo root
WC3_ARCHIVE="${WC3_ARCHIVE:-$ROOT/war3-prefix.tar.zst}"

# ---- distro / package manager ------------------------------------------------
if   command -v apt-get >/dev/null; then PM=apt
elif command -v pacman  >/dev/null; then PM=pacman
else echo "!! unsupported distro (need apt or pacman)" >&2; exit 1; fi
echo ">> distro package manager: $PM"

echo ">> [1/6] build deps + mingw + runtime tooling"
case "$PM" in
apt)
  sudo apt-get update -qq
  sudo apt-get install -y --no-install-recommends \
    build-essential gcc-mingw-w64 flex bison wget xz-utils \
    libfreetype-dev libx11-dev libxext-dev libxrandr-dev libxi-dev \
    libxcursor-dev libxrender-dev libgl-dev libglu1-mesa-dev \
    libasound2-dev libpulse-dev libgnutls28-dev \
    xvfb twm xdotool scrot imagemagick x11-utils \
    sway grim libwayland-dev libwayland-bin libxkbcommon-dev pkg-config \
    python3 python3-venv python3-pip
  ;;
pacman)
  sudo pacman -Sy --needed --noconfirm \
    base-devel mingw-w64-gcc flex bison wget \
    freetype2 libx11 libxext libxrandr libxi libxcursor libxrender \
    mesa glu alsa-lib libpulse gnutls \
    xorg-server-xvfb xorg-twm xdotool scrot imagemagick xorg-xwininfo \
    sway grim wayland libxkbcommon pkgconf \
    python python-pip
  ;;
esac

# Passwordless networking for multi-instance netns (net.sh / launch.sh --netns).
# Scoped to ip + sysctl only (no blanket sudo, no user-editable script as root).
# Skip with SF_NO_SUDOERS=1.
if [ "${SF_NO_SUDOERS:-0}" != 1 ]; then
  echo ">> sudoers drop-in: NOPASSWD ip + sysctl for $(id -un) (netns)"
  SUDOERS_LINE="$(id -un) ALL=(root) NOPASSWD: /usr/sbin/ip, /usr/bin/ip, /usr/sbin/sysctl, /usr/bin/sysctl"
  printf '%s\n' "$SUDOERS_LINE" | sudo tee /etc/sudoers.d/sentinelflow >/dev/null
  sudo chmod 0440 /etc/sudoers.d/sentinelflow
  sudo visudo -cf /etc/sudoers.d/sentinelflow >/dev/null && echo "   sudoers OK"
  # drop-ins are ignored unless /etc/sudoers @includedir's the dir (older installs)
  sudo grep -Eq '^[#@]includedir[[:space:]]+/etc/sudoers.d' /etc/sudoers || \
    echo '@includedir /etc/sudoers.d' | sudo tee -a /etc/sudoers >/dev/null
fi

# Skip the slow fetch/build entirely if the target version is already installed.
# Set FORCE=1 to rebuild anyway.
if [ "${FORCE:-0}" != 1 ] && [ -x "$WINE_INSTALL/bin/wine" ] && \
   [ "$("$WINE_INSTALL/bin/wine" --version 2>/dev/null)" = "wine-$WINE_VERSION" ]; then
  echo ">> [2-3/6] wine-$WINE_VERSION already at $WINE_INSTALL — skip fetch/build (FORCE=1 to rebuild)"
else
  echo ">> [2/6] fetch wine $WINE_VERSION source"
  mkdir -p "$BUILD_DIR"; cd "$BUILD_DIR"
  SERIES="${WINE_VERSION%%.*}.x"
  TARBALL="wine-$WINE_VERSION.tar.xz"
  [ -f "$TARBALL" ] || wget -O "$TARBALL" "https://dl.winehq.org/wine/source/$SERIES/$TARBALL"
  rm -rf "wine-$WINE_VERSION"
  tar xf "$TARBALL"

  echo ">> [3/6] configure + build wine (WoW64, no i386 host libs) — this is slow"
  rm -rf build && mkdir build && cd build
  "../wine-$WINE_VERSION/configure" --enable-archs=i386,x86_64 --prefix="$WINE_INSTALL"
  make -j"$JOBS"
  sudo make install
fi

echo ">> [5/6] python venv (.venv) with cv2/numpy + i3ipc (control service)"
cd "$ROOT"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
# numpy/opencv: detection; i3ipc: sway window/output; python-xlib: XTEST input
# (pulled in by i3ipc, named for clarity); ruff: lint.
.venv/bin/pip install -q numpy opencv-python-headless i3ipc python-xlib ruff

echo ">> [6/6] restore WC3 prefix into $PREFIX"
# WC3's own installer is interactive (GUI + CD key), so we restore a ready
# prefix snapshot instead. The archive is win64 (matches the WoW64 build);
# wine 11.11 upgrades it via wineboot on first launch. Idempotent: skip if WC3
# is already there; warn if there's no archive (fresh host must supply one).
WC3_EXE="$PREFIX/drive_c/Program Files (x86)/Warcraft III/Frozen Throne.exe"
if [ -f "$WC3_EXE" ]; then
  echo "   WC3 already present — skip restore"
elif [ -f "$WC3_ARCHIVE" ]; then
  echo "   extracting $(basename "$WC3_ARCHIVE") (large, ~1 min)"
  mkdir -p "$PREFIX"
  tar --zstd -xf "$WC3_ARCHIVE" -C "$PREFIX"
else
  echo "   WARN: no WC3 and no archive at $WC3_ARCHIVE"
  echo "         supply war3-prefix.tar.zst or install WC3 into $PREFIX manually"
fi

echo
echo ">> done."
echo "   wine : $("$WINE_INSTALL/bin/wine" --version)  ($WINE_INSTALL)"
echo "   cv2  : $(.venv/bin/python -c 'import cv2,numpy;print(cv2.__version__,"/ numpy",numpy.__version__)')"
if [ -f "$WC3_EXE" ]; then
  echo "   wc3  : ok ($PREFIX)"
else
  echo "   wc3  : WARN — no Frozen Throne.exe under $PREFIX"
  echo "          create the prefix + install WC3 (set PREFIX=<dir> to relocate)"
fi
