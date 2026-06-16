# Scripts/replay — driving WC3 by replayable scripts

Replayable scripts that drive the Warcraft III game on a headless Xvfb display
(default `:2`) WITHOUT the CV/orchestrator stack: screenshot → find target →
`xdotool` click. Built to recon/automate the custom map **Dark**. README.md has
run order + coord tables; THIS file is the rules an agent must follow.

## How it's organized

- `lib.sh` — sourced helpers: `shot`, `click`, `pick`, `pick_list_item`,
  `my_row_y`, `need_window`, `$PYBIN` (repo `.venv` python, has cv2).
- `phase.sh` — scripts gate on game-phase via `gate_phase` (positive anchor match + debounce against `anchors/<phase>.png`), replacing blind sleeps/clicks; `PHASE_GATE=0` bypasses.
- `grid.sh` — overlay a labelled coord grid on a live frame to (re)derive clicks.
- `00-/01-/02-*.sh` — ORDERED boot chain (launch → LAN → join); number = order.
- `lobby-*.sh` — independent lobby tweaks (race, team); apply in any order.
- `ingame-*.sh` — in-game behaviours.
- `hud-regions.dark.json` — in-game HUD region map (where state lives on screen).

Naming: ordered step = `NN-name`; independent behaviour = `<phase>-name`
(no number — numbering a sibling lies about a sequence that isn't there).

## Phase detection (trigger points) — `phase.sh`

The trigger-point problem: a *relative* signal (pixel-diff vs a baseline) can't
tell "still loading" from "already there" — a mistimed baseline silently never
fires, and a miss looks identical to success. `phase.sh` uses a POSITIVE
per-phase signal instead:

- `detect_phase [frame]` — multi-scale template-match each `anchors/<phase>.png`
  against the frame (mirrors the repo's resolution-independent matcher); return
  the best phase scoring above `PHASE_THRESH` (0.70) or `unknown`. Argmax across
  anchors, so a co-occurring overlay wins when it scores higher — e.g. the Defeat
  modal beats the in-game chrome behind it (defeat 1.000 vs ingame 0.803).
- `wait_for_phase PHASE [timeout]` — poll until PHASE holds for `PHASE_SETTLE`
  (2) consecutive frames (debounce), else timeout.
- `gate_phase PHASE` — each script calls it after `need_window`; aborts (`die`)
  unless the precondition phase is on screen. `PHASE_GATE=0` bypasses for manual
  runs where you KNOW the phase is right.

Anchors are small distinctive UI-text crops (gold-on-dark = high match contrast):
`menu` (Local Area Network), `lan` (Local Network Games), `lobby` (Forces of
Light), `loading` (LOADING), `ingame` (top-bar tab chrome), `defeat` (Defeat!).
Gate per script: `01-goto-lan→menu`, `02-join-game→lan`, `lobby-*→lobby`,
`ingame-*→ingame`.

Full match loop: `menu → lan → lobby → loading → ingame → defeat/victory →
score → (OK) → lan`.

Lessons (cost real debugging):
- **Anchors must be phase-STABLE, not match-state-dependent.** The first `ingame`
  anchor was "First boss comes in" — that text shows only before wave 1; at wave
  2 it becomes "Boss comes in", the score fell to 0.643 (below threshold) and the
  gate would hang. Use always-present HUD chrome (the top-bar tabs) instead.
- **`unknown` is correct for un-anchored phases.** The post-game SCORE screen and
  VICTORY are not yet anchored (`detect_phase → unknown`); add `score`/`victory`
  crops to close the autonomous loop. The Defeat modal and the score screen
  render in the 800x600 viewport (y>600 is black margin) — grid the real frame,
  don't assume full-1024 coords.
- **cv2 startup (~1s) dominates each poll.** For a tight loop add a bash
  histogram pre-filter (cheap candidate, no python) or a warm python daemon.

## Hard rules (each cost real debugging — do not relearn)

1. **One behaviour = one script = one process.** Lobby dropdowns/popups
   auto-close ~1s after opening. Open and select MUST happen in the same script
   run — a tool-call boundary between them lets the popup close and the click
   does nothing. Never split open+select across two invocations.

2. **Never hardcode my slot row.** My lobby row moves (player count, chosen
   team, host shuffling — seen 118→142→166 in one session). Columns are at a
   FIXED x; only the row's y moves. Use `my_row_y` (detects the single ENABLED
   bright-blue dropdown row — others are grayed because I'm not host) and
   compute everything relative to it.

3. **Dropdown item offset is NOT a constant.** A fixed "+Npx below the cell"
   hits the item at one slot and misses at another (lands in the gap; value
   unchanged). Use `pick_list_item OPEN_X OPEN_Y COL_X INDEX` — it DETECTS the
   popup rows. Fixed orders: race popup Random=0/Human=1/Orc=2…; team popup
   Team1=0 (Team2 is a GOLD non-selectable label, ignored by the white-text
   detector).

4. **Detect-while-open is too slow → measure-then-act.** cv2 python startup
   (~1s) outlives the popup, so screenshot+detect+click in one open clicks after
   it closed. `pick_list_item` opens→shots→closes→detects (slow, safe), then
   reopens and clicks the measured y fast. Keep it that way.

5. **Popup detection has noise.** The cell's own text + the blue highlight bar
   between cell and popup make weak gray bands (~3-7px) just above the real
   items. Scan from ~+24px below the cell and require a strong row (>9px) to
   start a band, or INDEX 1 grabs noise instead of Human.

6. **Find targets by COLOR, not eyeball.** Menu buttons = gold text
   (R≈235,G≈196,B≈20); list/popup items = light-gray/white. Detect those; use
   `grid.sh` to pin coords. Root coords == screen coords (desktop at 0,0).

7. **In-game state is time-bounded.** Dark is a SURVIVAL map — idle in-game and
   Forces of Light get wiped within ~1 min, dropping through lobby to the main
   menu. Record `ingame-*` behaviours FAST; re-confirm you're still in-game
   before each action; if lobby/menu art reappears, STOP — never click on a
   changed screen or fabricate evidence.

8. **Stranded settings.** If the host moves my slot AFTER I set a value, the
   value strands on the vacated slot (grayed "Open: Human" rows) and my new slot
   reverts. Environment, not a bug. Apply slot settings only when `my_row_y` is
   stable, ideally right before the host clicks Start.

9. **No OCR here.** Verify a set value by zooming the cell
   (`convert <shot> -crop WxH+X+Y -resize 300%`) and READING the image, or
   template-match — don't assume a click took.

## Geometry

Menus render in the top-left of the 1024x768 root. In-game renders ~800x600
windowed (region offset x≈4, y≈30, ~760x542) with black margin right/bottom —
that's the coord space for in-game work. `hud-regions.dark.json`: keystone is
`boss_timer` (survival countdown); gold/lumber/menu gridded, bottom HUD approx.

## Recording new behaviours

Use `/record-behaviour` → spawns the `replay-scribe` agent
(`.claude/agents/replay-scribe.md`), which drives the live game, verifies, and
emits a script here. ONE scribe per display (mouse is shared). The scribe is
SLOW (~30 min) — for time-critical `ingame-*` work on this survival map, record
inline/fast instead, or it outlives the match.

## Quarantine

`ingame-share-units.sh` was previously quarantined but is NO LONGER quarantined
— re-verified live 2026-06-16; coords corrected (Allies button click replaces
unverified `xdotool key F11`; dialog committed via Accept, not Escape which
reverts).  Safe to use.

New in-game behaviour scripts (verified 2026-06-16): `ingame-pick-hero-frog.sh`
(pick Murgul Shadowcaster from the High Intelligence Barracks during hero-pick
phase) and `ingame-select-hero.sh` (select my hero via the HUD portrait icon).
