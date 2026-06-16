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
Stack: **wine 11.11 built from source** at `/opt/wine` (WoW64, no i386 — see
`bootstrap.sh`); WC3 1.26a restored into `~/.wine` from a prefix snapshot.

- **Wine grabs Wayland → invisible to X11.** With no X11 `DISPLAY`, wine loads
  `winewayland.drv` and renders as a native Wayland client; `xdotool` and
  window-search never see it (looks like a launch timeout; the game is fine,
  just invisible). Force x11/Xwayland with `WINEDLLOVERRIDES='winewayland.drv=d'`.

- **A headless Xvfb needs a window manager, or clicks miss.** With no WM, wine's
  window never gets input focus — `XQueryPointer` reports the pointer as over
  root (`window:0`) and `xdotool click` goes to the void. Run a minimal **twm**
  (no titlebar/border) on the Xvfb; then the pointer registers over the window
  and clicks land. This is what mutter does for free on a real display `:0`.
  Click recipe: `xdotool windowfocus --sync <wid>` → `mousemove <x> <y>` (root
  coords; the window sits at 0,0) → `click 1`. Verified: navigated the LAN menu.

- **Use `-opengl`, fullscreen (no `-window`).** Headless Xvfb has no GPU, so the
  default D3D8→DXVK→Vulkan path renders **black** (needs real hardware vulkan);
  `-opengl` uses software GL (llvmpipe) and renders fine. `-window` also drags in
  a CD-ROM check and a shrunk/inset render — drop it; fullscreen fills the Xvfb
  at 1024×768 with no black margins. (wine 9.0 also churned/shrank the window;
  11.11 keeps it stable at 0,0 full-size.)

- **Root screenshots race the GL blit.** `import -window root` intermittently
  returns a stale/empty frame; retry with `scrot`.

- **GPU needs a GPU-backed X server — Xvfb/Xephyr are software-only.** Xvfb has
  no GPU; Xephyr `-glamor` accelerates the *server* but still hands guests
  llvmpipe (no DRI3 passthrough). **VirtualGL is a dead end on this wow64 wine**:
  its faker rides `LD_PRELOAD`, which wine's preloader scrubs before war3.exe, and
  its headless EGL backend doesn't blit wine windows anyway (game runs — audio
  plays — but the window stays black). Guests get hardware GL only through a
  **GPU-backed compositor's Xwayland**. Confirmed on `:0` (GNOME): WC3 in a wine
  virtual desktop (`wine explorer /desktop=sf,800x600 …`) renders on the Intel GPU
  and clicks land via mutter focus (no twm) — capture that window directly with
  `xwd -id <wid>` (not root `scrot`). **Headless + GPU** = a headless GPU
  compositor (`weston --backend=headless` / `gamescope --headless`) + its Xwayland
  on the render node (`renderD128`, no DRM-master conflict with the desktop).
  Software Xvfb stays the simple headless default; GPU is opt-in.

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
