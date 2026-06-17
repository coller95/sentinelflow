#!/usr/bin/env bash
# recon.sh — 2-instance LAN recon: one instance HOSTS a game, a second JOINS it,
# the host starts, and both land in_game on the same map. The orchestration that
# turns the single-instance driver (lib/drive.py, `sf drive`) into a multi-bot
# session over the netns bridge (see CLAUDE.md "Multi-instance").
#
#   sf recon [host hoct join joct]      defaults: sf1 11 sf2 12
#
# Flow (sequential, so the joiner is in before the host starts — no race):
#   1. up both instances
#   2. drive host -> lobby (sits hosting, doesn't start)
#   3. drive joiner -> lan, then select the host's game row + Join Game
#   4. host clicks Start; both load -> in_game
#
# Why the join is done here and not as a `sf drive` goal: the joiner's lobby has
# no Start button, so no anchor fires and detect reports `unknown` (recon-
# confirmed). The joiner needs ZERO input after Join — the host's Start drives it
# to in_game on its own — so "joined" is detected as "left the lan screen", and
# success is just polling the joiner to in_game.
set -euo pipefail

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # lib/scripts
SF="$(dirname "$(dirname "$LIB")")/sf"                 # repo-root entrypoint

HOST="${1:-sf1}"; HOCT="${2:-11}"
JOIN="${3:-sf2}"; JOCT="${4:-12}"

# The host's game sits in the first row of the joiner's LAN list. The list is a
# plain list box with no per-row anchor, so this one coordinate is intentionally
# fixed (override with JOIN_ROW="x y"); everything else comes off the live frame.
JOIN_ROW="${JOIN_ROW:-160 147}"
SELECT_SETTLE="${SELECT_SETTLE:-1.0}"   # let the row register as selected before Join
POLL="${POLL:-3}"                       # seconds between phase polls
BOOT_TIMEOUT="${BOOT_TIMEOUT:-45}"      # `sf up` is detached; WC3 boots in ~18s
JOIN_TIMEOUT="${JOIN_TIMEOUT:-20}"      # joiner should leave `lan` within this
LOAD_TIMEOUT="${LOAD_TIMEOUT:-60}"      # map load -> in_game window after Start

phase_of() { "$SF" phase "$1" 2>/dev/null | awk '{print $1}'; }

# Poll until <name>'s phase equals <want> (or, if <want> is "!lan", until it is
# anything other than lan/dialog). Returns 0 on match, 1 on timeout.
wait_phase() {
  local name="$1" want="$2" timeout="$3" t=0 p
  while [ "$t" -lt "$timeout" ]; do
    p="$(phase_of "$name")"
    if [ "$want" = '!lan' ]; then
      [ "$p" != lan ] && [ "$p" != dialog ] && [ -n "$p" ] && { echo "$p"; return 0; }
    elif [ "$p" = "$want" ]; then
      return 0
    fi
    sleep "$POLL"; t=$((t + POLL))
  done
  return 1
}

click_anchor() {  # click <name> <anchor> — resolve live coords, click, fail if absent
  local name="$1" anchor="$2" coord
  coord="$("$SF" phase "$name" --anchor "$anchor" 2>/dev/null)" \
    || { echo "!! $name: anchor $anchor not present" >&2; return 1; }
  # coord is "x y" — two args to click, intentional split
  # shellcheck disable=SC2086
  "$SF" click "$name" $coord
}

echo ">> recon: $HOST (host, @$HOCT) + $JOIN (join, @$JOCT)"
"$SF" up "$HOST" "$HOCT"
"$SF" up "$JOIN" "$JOCT"

# `sf up` launches WC3 detached; capturing/driving before it has rendered the
# main menu crashes the driver (its shot races a not-yet-ready game). Gate on
# the menu being up before driving either instance.
for n in "$HOST" "$JOIN"; do
  echo ">> $n: waiting for main menu (boot ~18s)"
  wait_phase "$n" main_menu "$BOOT_TIMEOUT" || { echo "!! $n never reached main_menu" >&2; exit 1; }
done

echo ">> $HOST: driving to lobby (host, waiting)"
"$SF" drive "$HOST" lobby
[ "$(phase_of "$HOST")" = lobby ] || { echo "!! $HOST not at lobby" >&2; exit 1; }

echo ">> $JOIN: driving to LAN"
"$SF" drive "$JOIN" lan

echo ">> $JOIN: selecting host game row + Join"
# Select the row, then Join. A Join without a selected row pops the "must specify
# a game" dialog — dismiss and retry once (covers a row click that didn't land).
for attempt in 1 2; do
  # JOIN_ROW is "x y" — two args to click, intentional split
  # shellcheck disable=SC2086
  "$SF" click "$JOIN" $JOIN_ROW
  sleep "$SELECT_SETTLE"
  click_anchor "$JOIN" btn_join_game || true
  sleep "$SELECT_SETTLE"
  if [ "$(phase_of "$JOIN")" = dialog ]; then
    echo "   (attempt $attempt: 'must specify a game' — dismiss + retry)"
    click_anchor "$JOIN" btn_ok || true
    sleep "$SELECT_SETTLE"
    continue
  fi
  break
done

if ! joined="$(wait_phase "$JOIN" '!lan' "$JOIN_TIMEOUT")"; then
  echo "!! $JOIN never left the LAN screen — join failed" >&2; exit 1
fi
echo ">> $JOIN: joined (now '$joined', awaiting host start)"

echo ">> $HOST: starting the game"
click_anchor "$HOST" btn_start_game

echo ">> waiting for both to reach in_game (load ~25s)..."
ok=0
# echo never fails here; && / || is deliberate if-then-else on the wait result
# shellcheck disable=SC2015
wait_phase "$HOST" in_game "$LOAD_TIMEOUT" && echo "   $HOST: in_game" || { echo "   !! $HOST not in_game"; ok=1; }
# shellcheck disable=SC2015
wait_phase "$JOIN" in_game "$LOAD_TIMEOUT" && echo "   $JOIN: in_game" || { echo "   !! $JOIN not in_game"; ok=1; }

if [ "$ok" = 0 ]; then
  echo ">> recon up: $HOST + $JOIN both in_game. Drive them with: $SF phase <name>"
else
  echo "!! recon incomplete — check $SF phase $HOST / $JOIN" >&2
fi
exit "$ok"
