# SentinelFlow

Headless recon/automation for Warcraft III custom maps (target: the **Dark**
survival map). No human in the loop. One idea, one loop:

> **launch wine on a headless display → screenshot → detect game phase → send
> input (click/key) → repeat.**

Lightweight and orchestrator-free: a screenshot-and-drive layer, not a
game-state server.

## Status: clean start

Rebuilding from scratch. The earlier `deploy/` (wine launcher) and
`Scripts/replay/` (click driver) are being removed — only the idea and the
hard-won environment facts below carry over.

Plan, in order:

1. **Wine env** — bring headless WC3 up reliably on a per-instance Xvfb, tear
   down clean.
2. **Control examples** — prove input actually lands: a few scripted clicks/keys
   that reliably drive the menus.
3. **Automate** — add phase detection + behaviour scripts, then build out the
   recon loop.

Don't skip ahead. Step 2 (input *landing*) is the part that bites — nail it
before automating anything.

## Environment facts (each cost real debugging — keep)

Host: GNOME-on-Wayland; the agent shell is a detached tty (`DISPLAY` empty).
WC3 1.26a is installed in `~/.wine` and `~/.wineGame{1,2,3,M}`.

- **Wine grabs Wayland → invisible to X11.** With no X11 `DISPLAY`, wine loads
  `winewayland.drv` and renders as a native Wayland client; `xdotool` and
  window-search never see it (looks like a launch timeout; the game is fine,
  just invisible). Force x11/Xwayland with `WINEDLLOVERRIDES='winewayland.drv=d'`.

- **`-window` does NOT render at the desktop resolution.** Wine adds a title-bar
  inset (~`+4,+30`) and shrinks the window: a 640×480 desktop → ~472×326 window,
  a 1024×768 desktop → ~760×542. Keep all three aligned — Xvfb root size = game
  resolution (`War3Preferences.txt` `reswidth`/`resheight`) = on-screen window
  size — or the render scale drifts and every baked coordinate/anchor misses.
  640×480 is WC3's floor (HUD text smallest, hardest to read/match); 1024×768 is
  the safe default.

- **Clicks only land on a focused, full-display window.** When the window is
  small/inset the X server reports the pointer as over root (`window:0`) and
  `xdotool click` goes nowhere. The recipe that works: resize the window to fill
  the Xvfb at `0,0`, `xdotool windowfocus --sync <wid>`, then send a REAL XTEST
  event — `xdotool mousemove --window <wid> X Y` to position, then a plain
  `xdotool click 1` to fire. Wine drops `--window` event *delivery* (XSendEvent),
  so position-then-real-click; never deliver the event to the window.

- **Root screenshots race the GL blit.** `import -window root` intermittently
  returns a stale/empty frame; retry with `scrot`.

## Game facts (WC3 / Dark map)

- **Lobby dropdowns auto-close ~1s after opening.** Open-and-select must be one
  uninterrupted action — no process/tool-call boundary between the two clicks, or
  the popup closes and the second click hits nothing.
- **Dark is a survival map — state is time-bounded.** Idle in-game and your side
  gets wiped within ~1 min, dropping back through lobby to the menu. Act fast and
  re-confirm the phase before each in-game action.

## Conventions

- `set -euo pipefail` in every shell script. Make coordinates env-overridable
  (`: "${VAR:=default}"`) and re-derive dynamic positions from the live frame —
  never hardcode a position that can move.
- Commits go through PRs (squash-merged to `main`).
