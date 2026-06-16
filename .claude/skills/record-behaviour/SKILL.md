---
name: record-behaviour
description: Record a Warcraft III menu/gameplay behaviour as a replayable Scripts/replay script. Spawns the replay-scribe subagent to drive the live game on the headless display, discover the click/key sequence, verify it, and emit the script. Use for "record this behaviour", "make a replay script for X", "/record-behaviour".
---

# record-behaviour — capture a WC3 behaviour as a replay script

Delegate the noisy discover loop (screenshot → grid → click → re-screenshot,
many rounds) to the `replay-scribe` subagent so it stays OUT of main context.
Main context curates the order; the scribe drives the live game and writes the
script into `Scripts/replay/`.

## Precondition

The game must be up on the target display. If not:
`./Scripts/replay/00-launch.sh &` (defaults to `:2`). Confirm the window exists
before spawning the scribe — a dead display = wasted agent.

## Steps

1. **Write the order** (gather from the user; ask only what you can't observe):
   - BEHAVIOUR — one sentence (e.g. "set my slot race to Human")
   - START STATE — the screen the game is in now (verify by screenshot first)
   - DISPLAY — default `:2`
   - OUTPUT — script basename. Ordered boot-chain step = `NN-name`; independent
     behaviour = `<phase>-name` with no number (e.g. `lobby-pick-team`). See
     Scripts/replay/README.md "Naming". Don't number siblings.
   - END STATE — observable truth that means success
2. **Spawn** `replay-scribe` via the Agent tool (`subagent_type: replay-scribe`)
   with that order as the prompt.
   - **One at a time.** The mouse is shared global state — never spawn two
     scribes against the same DISPLAY in parallel (`run_in_background` + a
     second spawn on the same display will corrupt both). Sequential only.
   - Coordinate reading is finicky. If a recording keeps failing verify, retry
     with `model: opus` on the Agent call.
3. **Check the return**: `run_output` must show the emitted script replaying
   cleanly from the start state, and `status: DONE`. Missing/failed run = treat
   as BLOCKED; re-spawn with a tighter START STATE, don't accept it.
4. The script now lives in `Scripts/replay/<OUTPUT>.sh` — runnable standalone or
   chained (see `Scripts/replay/README.md`).

## Notes

- The scribe is vision-capable (Reads its own screenshots). It only touches
  `Scripts/replay/` and `/tmp`.
- Conventions and the dropdown-auto-close gotcha live in `Scripts/replay/lib.sh`
  and the scribe's own doctrine — don't re-explain them in the order.
