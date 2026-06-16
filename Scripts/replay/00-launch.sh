#!/usr/bin/env bash
# 00-launch.sh — bring WC3 up headless on its own Xvfb (defaults to :2).
# Supervisor stays in the foreground; run it backgrounded if you want to
# keep driving from the same terminal:  ./00-launch.sh &
#
# This just wraps deploy/launch.sh with the known-good profile. Teardown is
# Ctrl+C (or kill the launch.sh process); that tears down Xvfb + wine.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY="$(cd "$HERE/../../deploy" && pwd)"   # replay in Scripts/, launcher in deploy/

PREFIX="${PREFIX:-/home/arch/.wine}"   # wine prefix holding Warcraft III
APP="${APP:-war3}"                     # deploy/apps/war3.app -> Frozen Throne.exe

exec "$DEPLOY/launch.sh" -p "$PREFIX" --xvfb -a "$APP" -c 1
