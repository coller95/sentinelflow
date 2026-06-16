# Scripts/replay — recorded WC3 menu behaviours

Replayable scripts that drive the Warcraft III menus on a headless Xvfb
display, without the CV/orchestrator stack. Each behaviour is one script you
(or another agent) can re-run. Built while setting up recon for the **Dark**
custom map (`Dark y0.55b.w3x`).

## Naming

Two kinds of behaviour, named differently on purpose:

- **Ordered boot chain** — `NN-name.sh`. The number IS the replay order; these
  must run in sequence (you can't join before reaching the LAN screen).
- **Independent behaviours** — `<phase>-name.sh` (e.g. `lobby-`, later
  `ingame-`). No number, because order doesn't matter — they're siblings you
  apply as needed once the relevant phase is reached. Numbering them would lie
  about a sequence that isn't there.

## Run order (cold start to in-lobby, Human race)

```bash
DISP=:2                       # the display the game is on (default :2)
./00-launch.sh &              # bring WC3 up headless on its own Xvfb
./01-goto-lan.sh              # main menu -> Local Area Network
./02-join-game.sh             # select first hosted game + Join Game
# --- now in lobby; these are independent, apply in any order ---
./lobby-set-race-human.sh     # my slot race Random -> Human (consistent HUD)
./lobby-pick-team.sh          # my slot team -> Team 1 (Forces of Light)
```

Each script screenshots its result into `$SHOTDIR` (default
`/tmp/wc3-replay/`). Read the PNG to confirm the step landed.

## Why these are scripts, not inline clicks

1. **Dropdown auto-close.** WC3 lobby dropdowns (race/team) close ~1s after
   opening. If "open dropdown" and "click item" run as two separate
   commands, the gap (especially a tool-call boundary for an agent) lets the
   popup close and the click silently does nothing. A script runs both in one
   process — see `pick()` in `lib.sh`. This is the single biggest gotcha.
2. **Repeatability.** Same coords, same result, no re-deriving each time.

## Coordinates

Click points are baked in as overridable env vars at the top of each script,
valid for the **1024x768** Xvfb root (game renders top-left, black margin
right/bottom) on the Dark lobby. If a patch / resolution / map shifts them,
re-derive with `./grid.sh` and override, e.g.:

```bash
LAN_X=700 LAN_Y=280 ./01-goto-lan.sh
ITEM_Y=160 ./03-set-race-human.sh
```

How to read coords off a frame:
- `./grid.sh 50` — full grid overlay -> `$SHOTDIR/grid.png`
- `./grid.sh 12 200 118 290 200` — fine grid + 3x zoom of a region
- Buttons = **gold** text (R≈235,G≈196,B≈20). List items = light-gray.
  Dropdown popups render **below** the cell, ~8px rows.

**My-slot row is dynamic.** My lobby row shifts with player count / chosen team
(seen jump y118 → y230 in one session). Lobby COLUMNS are at fixed x; only the
row y moves. So slot behaviours call `my_row_y` (lib.sh — detects the only
ENABLED bright-blue dropdown row, since I'm not host) and compute item offsets
relative to it. Never hardcode a slot-row y — a stale y clicks a stranger's
slot.

Verified points (Dark lobby). Menu/list points are absolute; slot points are
column-x + a `my_row_y` row + offset:
| behaviour            | target               | coords             |
|----------------------|----------------------|--------------------|
| Local Area Network   | menu button          | 656,265 (absolute) |
| select first game    | list entry           | 130,205 (absolute) |
| Join Game            | button               | 690,497 (absolute) |
| race dropdown (mine) | column x @ my_row_y  | x=240, y=ROW       |
| Human (popup open)   | column x @ ROW+38    | x=235, y=ROW+38    |
| team dropdown (mine) | column x @ my_row_y  | x=322, y=ROW       |
| Team 1 (popup open)  | column x @ ROW+27    | x=315, y=ROW+27    |

## In-game behaviours

Run these once you are in-game.  All coords are absolute root px on a 1024x768
Xvfb root, game rendered 800x600 top-left, Dark y0.55b map, 3-player LAN
(me="acer", Forces of Light; host ally="yoyohong").  Verified live 2026-06-16.

```bash
./ingame-pick-hero-frog.sh   # hero-pick phase: click High Intelligence Barracks
                              # then pick Murgul Shadowcaster (frog) from command card
./ingame-select-hero.sh      # select my hero via the HUD portrait icon (camera-independent)
./ingame-share-units.sh      # open Alliance dialog + tick Share Units for ally rows + Accept
```

| behaviour              | target                                  | coords (absolute root px)                                    |
|------------------------|-----------------------------------------|--------------------------------------------------------------|
| pick-hero-frog         | High Intelligence Barracks altar        | 535,218 (camera-fixed-at-start)                              |
| pick-hero-frog         | Murgul Shadowcaster — cmd card row2 col2| 657,510                                                      |
| select-hero            | hero portrait quick-select (HUD-fixed)  | 26,66                                                        |
| share-units open       | "Allies (F11)" top-bar button           | 222,37                                                       |
| share-units col        | Share Units checkbox column x           | 463                                                          |
| share-units row1       | Light Forces (computer ally)            | y=142                                                        |
| share-units row2       | Dark Forces (ENEMY — skipped)           | y=167                                                        |
| share-units row3       | yoyohong host (ally)                    | y=192                                                        |
| share-units Accept     | Accept button (commits; Escape reverts) | 320,458                                                      |

**pick-hero-frog** coords are CAMERA-FIXED-AT-START — valid only during the
hero-pick phase before the camera has been moved.  After picking, the hero
spawns at base ~1.5 s later and the camera auto-jumps to it.

**select-hero** is HUD-fixed (camera-independent).  A second click or pressing
F1 twice also re-centers the camera on the hero.

**share-units** — the dialog has Accept / Cancel buttons; changes are NOT
applied until Accept is clicked.  Escape (or Cancel) reverts the checkboxes.
The Dark Forces row (y=167) is intentionally skipped (enemy team).

## In-game HUD regions

`hud-regions.dark.json` — recon map of WHERE the state lives on screen in the
Dark map (absolute root px on the headless display; ~800x600 windowed render,
top-left of the 1024x768 root). Keystone = `boss_timer` (survival-wave
countdown). Top-bar regions (gold/lumber/boss_timer/menu) are gridded; bottom
HUD (minimap/portrait/command_card) is approximate until a unit is selected.
Feeds both in-game replay coords and the orchestrator `templateFromLive` ROIs.
Re-derive with `grid.sh` if the windowed resolution changes.

## Phase gating

Every behaviour script refuses to act unless the expected game phase is actually
visible on screen. This is implemented in `phase.sh` via `detect_phase` /
`wait_for_phase` (positive anchor match against a small UI crop in `anchors/`,
multi-scale template match, debounced over `PHASE_SETTLE` consecutive frames)
and the `gate_phase` helper called at the top of each script.

Precondition phases and their anchors:

| script                     | required phase | anchor crop                       |
|----------------------------|----------------|-----------------------------------|
| `01-goto-lan.sh`           | `menu`         | "Local Area Network" button text  |
| `02-join-game.sh`          | `lan`          | LAN game-list screen              |
| `lobby-set-race-human.sh`  | `lobby`        | "Forces of Light" header text     |
| `lobby-pick-team.sh`       | `lobby`        | "Forces of Light" header text     |
| `ingame-pick-hero-frog.sh` | `ingame`       | boss-timer text (hero-pick+play)  |
| `ingame-select-hero.sh`    | `ingame`       | boss-timer text                   |
| `ingame-share-units.sh`    | `ingame`       | boss-timer text                   |

The `anchors/` directory holds one small UI crop per phase
(`menu.png`, `lan.png`, `lobby.png`, `loading.png`, `ingame.png`).

To bypass the gate when you are certain the phase is already correct (e.g.
driving manually step-by-step in a live session):

```bash
PHASE_GATE=0 ./01-goto-lan.sh
PHASE_GATE=0 ./ingame-share-units.sh
```

`PHASE_GATE=0` skips the anchor check entirely and logs a notice.  Omit it
(or set `PHASE_GATE=1`) to enforce the gate (the default).

## Related

- `../../deploy/launch.sh` — the underlying headless launcher (`00-launch.sh` wraps it).
- Memory: `wc3-launch-recipe`, `target-map-dark` (project memory dir).
