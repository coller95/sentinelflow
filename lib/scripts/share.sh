#!/usr/bin/env bash
# share.sh — in-game: share units with allies via the F11 Alliances panel.
#
#   sf share <name>
#
# The panel's checkboxes do NOT apply on click — you must click **Accept** to
# commit (Cancel/Esc reverts). So: open Allies (F11), tick the Share Units
# column for the ally rows, then Accept. Verified end-to-end on the Dark map.
#
# Coords are the 640 panel layout and overridable (Dark-map alliance grid):
#   SHARE_BOXES  Share Units checkboxes to tick, "x y ..." pairs
#                (default the two ally rows: col x=384, rows y=101 & 144)
#   ACCEPT       the Accept button "x y"   (default "246 376")
#   SHARE_KEY    key that opens Allies     (default F11)
set -euo pipefail

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # lib/scripts
SF="$(dirname "$(dirname "$LIB")")/sf"                 # repo-root entrypoint

NAME="${1:?usage: sf share <name>}"
SHARE_KEY="${SHARE_KEY:-F11}"
SHARE_BOXES="${SHARE_BOXES:-384 101 384 144}"
ACCEPT="${ACCEPT:-246 376}"
SETTLE="${SETTLE:-0.6}"

phase_of() { "$SF" phase "$NAME" 2>/dev/null | awk '{print $1}'; }

[ "$(phase_of)" = in_game ] \
  || { echo "!! $NAME not in_game (share needs the live game) — phase=$(phase_of)" >&2; exit 1; }

echo ">> $NAME: opening Allies ($SHARE_KEY)"
"$SF" key "$NAME" "$SHARE_KEY"; sleep 1.2

echo ">> $NAME: ticking Share Units"
# SHARE_BOXES is "x y ..." pairs — deliberate word-split into click args.
# shellcheck disable=SC2086
set -- $SHARE_BOXES
while [ "$#" -ge 2 ]; do
  "$SF" click "$NAME" "$1" "$2"
  sleep "$SETTLE"
  shift 2
done

echo ">> $NAME: Accept (commit — checkboxes don't apply without it)"
# ACCEPT is "x y" — deliberate two-arg split.
# shellcheck disable=SC2086
"$SF" click "$NAME" $ACCEPT
sleep "$SETTLE"

if [ "$(phase_of)" = in_game ]; then
  echo ">> $NAME: shared units (Accept committed, panel closed)"
else
  echo "!! $NAME: panel may still be open (phase=$(phase_of)) — check coords" >&2
fi
