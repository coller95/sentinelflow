#!/usr/bin/env bash
# join.sh — drive one instance to JOIN a LAN game hosted by someone else (a human
# host on the same bridge, or another instance). Scripts the repetitive flow I'd
# otherwise hand-drive each round (see CLAUDE.md "Multi-instance" / game facts):
#
#   sf join <name>
#
#   1. drive to the LAN screen
#   2. refresh the list (it doesn't live-update — bounce Esc->main, `l`->lan)
#   3. select the first listed game's row + click Join
#   4. on "you must specify a game" (empty/stale list), bounce and retry
#   5. done when the instance leaves `lan` (joiner lobby = `unknown`)
#
# After this the joiner needs no input — when the host starts, it loads to
# in_game on its own.
set -euo pipefail

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # lib/scripts
SF="$(dirname "$(dirname "$LIB")")/sf"                 # repo-root entrypoint

NAME="${1:?usage: sf join <name>}"

JOIN_ROW="${JOIN_ROW:-160 147}"   # first game row in the LAN list (no per-row anchor)
SETTLE="${SETTLE:-1.0}"
POLL="${POLL:-1}"
MAX_TRIES="${MAX_TRIES:-4}"        # refresh-bounce + join attempts

phase_of() { "$SF" phase "$NAME" 2>/dev/null | awk '{print $1}'; }

# Block until <name>'s phase equals <want> (or times out at <secs>).
wait_for() {
  local want="$1" secs="$2" t=0
  while [ "$t" -lt "$secs" ]; do
    [ "$(phase_of)" = "$want" ] && return 0
    sleep "$POLL"; t=$((t + POLL))
  done
  return 1
}

# Re-enter LAN to refresh the (non-live) game list: Esc back to the main menu,
# then `l` to open Local Area Network again. Keys must land on a settled screen,
# so wait for each phase before sending the next.
refresh_lan() {
  "$SF" key "$NAME" Escape >/dev/null 2>&1 || true
  wait_for main_menu 6 || true
  "$SF" key "$NAME" l >/dev/null 2>&1 || true
  wait_for lan 6 || true
}

echo ">> $NAME: driving to LAN"
"$SF" drive "$NAME" lan >/dev/null
wait_for lan 10 || { echo "!! $NAME not at LAN" >&2; exit 1; }

for attempt in $(seq 1 "$MAX_TRIES"); do
  refresh_lan                                   # current list every attempt
  # JOIN_ROW is "x y" — two args to click, intentional split
  # shellcheck disable=SC2086
  "$SF" click "$NAME" $JOIN_ROW >/dev/null 2>&1 # select first game row
  sleep "$SETTLE"
  if coord="$("$SF" phase "$NAME" --anchor btn_join_game 2>/dev/null)"; then
    # coord is "x y" — two args to click, intentional split
    # shellcheck disable=SC2086
    "$SF" click "$NAME" $coord >/dev/null 2>&1   # Join Game
    sleep "$SETTLE"
  fi
  case "$(phase_of)" in
    lan)    echo "   attempt $attempt: no game yet — refresh + retry" ;;
    dialog) echo "   attempt $attempt: 'must specify a game' — dismiss + retry"
            # c is "x y" — two args to click, intentional split
            # shellcheck disable=SC2086
            c="$("$SF" phase "$NAME" --anchor btn_ok 2>/dev/null)" && "$SF" click "$NAME" $c >/dev/null 2>&1
            sleep "$SETTLE" ;;
    *)      echo ">> $NAME: joined (awaiting host start)"; exit 0 ;;
  esac
done

echo "!! $NAME: could not join after $MAX_TRIES tries (is a game being hosted?)" >&2
exit 1
