# SentinelFlow

Headless automation/recon for Warcraft III custom maps (current target: the
**Dark** survival map). The stack drives the game with no human in the loop:
launch a wine instance on a headless display, screenshot it, detect the game
phase, and replay click sequences.

## The headless WC3 stack (three layers)

1. **`deploy/`** — launches & supervises wine app instances (Warcraft III via the
   `war3` app profile). `bootstrap.sh` sets up the wine prefix; `launch.sh -p
   <PREFIX> --xvfb -a war3` brings the game up on a per-instance Xvfb and tears
   everything down on exit. See `deploy/CLAUDE.md`.
2. **`Scripts/replay/`** — drives the live game by screenshot → cv2 detect →
   `xdotool` click, WITHOUT the orchestrator. Ordered boot chain (`00-launch` →
   `01-goto-lan` → `02-join-game`), lobby tweaks (`lobby-*`), in-game behaviours
   (`ingame-*`). See `Scripts/replay/CLAUDE.md`.
3. **`Scripts/replay/phase.sh`** — the trigger-point layer: `wait_for_phase` /
   `gate_phase` detect the game phase by positive anchor template-match
   (`anchors/<phase>.png`) so each script fires only when its precondition phase
   is on screen. Match loop: `menu → lan → lobby → loading → ingame →
   defeat/victory → score → (OK) → lan`.

`Src/` is the Python orchestrator + CV stack (resolution-independent template
matching, HUD ROIs); `Scripts/RunNode.sh` rides a node into a launched instance.
The replay layer is the lighter, orchestrator-free path used for recon.

## Critical: launching wine on a Wayland-only host

This host is GNOME-on-Wayland and the agent shell is a detached tty (`DISPLAY`
empty). With no X11 `DISPLAY`, wine grabs `winewayland.drv`, renders as a native
Wayland client, and `xdotool`/`wait_for_window` never see the window → 30s
timeout → teardown (the game ran fine, just invisible to the X11 search). Disable
the wayland driver so wine falls back to x11/Xwayland:

- Headless (preferred): `WINEDLLOVERRIDES='winewayland.drv=d' ./Scripts/replay/00-launch.sh`
  (Xvfb auto-picks `:2`, matching the replay `DISP=:2` default).
- Visible on the real screen: also export `DISPLAY=:0` and the mutter
  `XAUTHORITY=/run/user/1000/.mutter-Xwaylandauth.*`, or pass
  `-e WINEDLLOVERRIDES='winewayland.drv=d'` to `launch.sh`.

WC3 is installed only in `~/.wine`; `--own-prefix` boots a clean empty prefix
(no game) so isolated runs need a `bootstrap.sh --save ~/.wine` snapshot restored
in. Root screenshots (`import -window root`) race wine's GL blit and intermittently
fail — retry import→scrot (`lib.sh:shot` already does).

## Conventions

- `set -euo pipefail` in every shell script. Replay coord vars are env-overridable
  (`: "${VAR:=default}"`); never hardcode dynamic positions (use `my_row_y`,
  `gate_phase`, `grid.sh` to re-derive).
- Scoped docs own the detail: `deploy/CLAUDE.md`, `Scripts/replay/CLAUDE.md`.
  Commits go through PRs (squash-merged to `main`).
