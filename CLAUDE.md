# SentinelFlow

Headless recon/automation for Warcraft III custom maps (target: the **Dark**
survival map). No human in the loop. One idea, one loop:

> **launch wine on a headless display → screenshot → detect game phase → send
> input (click/key) → repeat.**

Lightweight and orchestrator-free: a screenshot-and-drive layer, not a
game-state server.

## Status: launch + control working (both display modes)

`launch.sh` brings WC3 up and supervises it; `control.sh` screenshots and sends
clicks that land. Proven end to end in **both** modes — menu navigation
confirmed (main ⇄ Options).

- `MODE=xvfb` (default): software GL on Xvfb + twm; input via xdotool.
- `MODE=gpu`: hardware GL via a headless **sway** on the GPU render node; input
  via a persistent virtual pointer (`lib/tools/vptr`); capture via **grim**.

Plan, in order:

1. ✅ **Wine env** — headless WC3 up + clean teardown (`launch.sh`).
2. ✅ **Control** — clicks land + drive menus (`control.sh`).
3. **Automate** (in progress) — ✅ phase detection (anchors @640, every phase
   ≥0.99), ✅ action enumeration (`sf actions`), ✅ a phase-driven behaviour
   driver (`sf drive` reaches `in_game` by hosting a single instance), ✅ the
   2-instance **join** path (`sf recon`: host + join → both `in_game`, verified
   end to end). Next: in-game behaviours + the autonomous recon loop.

Input on gpu mode: clicks via `lib/tools/vptr`, keys via `lib/tools/vkbd` (both
persistent; `control.sh click`/`key`). xvfb uses xdotool for both.

**Detection is anchor-based** (`lib/detect.py`, `sf phase`), not whole-screen
classification. `lib/assets/anchors/<name>.png` are small static crops of UI
elements (titles/button labels — never the animated background). detect.py
searches each over the frame (resized to a canonical `CANON` = the standard
render res; res-independent, coords scaled back to native) and reports which are
present *and where* — so the
driver gets a live click target, never a hardcoded coord (`lib/detect.py FRAME
--anchor NAME` → `cx cy`). The **phase is derived** from which anchors are
present (`PHASE_RULES`, ordered — specific screens first since buttons like
`btn_create_game`/`btn_cancel` recur). Covered: `main_menu`, `lan`,
`map_select`, `lobby`, `dialog` (error/confirm popup — check first, dismiss via
`btn_ok`), `in_game` (the `hud_menubar` Quests/Menu/Allies/Chat strip —
map-independent). **Render res is 640×480** (`CANON=(640,480)`) and all anchors
are now captured at 640×480 — every phase detects ≥0.99 (`btn_ok` is a tight
crop of the "OK" glyphs only; a looser crop matched any blue button and made
every screen read `dialog`). Transition frames (mid-animation) read `unknown` → driver
retries. `loading` stays `unknown` on purpose (brief + map-specific art; waiting
is the right behaviour). `defeat` not yet captured. A plain 1-human game can't
start ("must have an opponent") — reach `in_game` via two instances (host+join,
below) or an AI slot.

## Layout

One exposed entrypoint at the repo root; all implementation hidden in `lib/`.

- `sf` — the only entrypoint. Dispatches: `bootstrap`, `up/down/destroy/list`
  (instance mgmt), `shot/move/click/key/phase/actions/drive/view/ls <name>`
  (drive an instance), `launch` (low-level single). `sf help` lists them.
  - `sf actions <name> [--watch]` prints the live page's move-set (the present
    `btn_*`/`hud_*` anchors as click targets, score ≥ `ACTION_THRESHOLD`;
    `title_*` excluded — they signal phase, aren't decisions).
  - `sf drive <name> [goal]` auto-navigates to a goal screen (default `in_game`):
    each loop reads the live phase and clicks the advancing anchor off the frame
    (`ADVANCE` rules), dismisses `dialog` via `btn_ok`, waits out
    loading/unknown, bails if stuck. The page-driven driver, no hardcoded coords.
  - `sf recon [host ho join jo]` (default `sf1 11 sf2 12`) orchestrates a
    2-instance LAN session: ups both, drives the host to its lobby, navigates the
    joiner into the host's game (row-select + Join), the host Starts, both load
    to `in_game`. Sequential so the joiner is in before Start (no race). The
    joiner lobby has no Start button → detect reads `unknown`, so "joined" is
    detected as "left the `lan` screen" and the joiner needs zero further input.
- `lib/` — `bootstrap.sh`, `launch.sh`, `control.sh`, `net.sh`, `prefix.sh`,
  `instance.sh`, `lib/detect.py`, `lib/drive.py`, `lib/recon.sh`,
  `lib/assets/anchors/`, `tools/{vptr,vkbd}`. Scripts resolve siblings via `LIB`
  (own dir) and the repo root via `ROOT` (for `.venv`, `war3-prefix.tar.zst`).
- Root also holds `war3-prefix.tar.zst` (golden snapshot) and `.venv` (cv2).
- `.claude/` — `agents/sf-driver.md` (sonnet worker that does the repetitive,
  screenshot-heavy instance work and returns terse summaries) and
  `skills/sf-task/` (entry that delegates a drive/test task to it). **Delegate
  instance-driving / anchor-recapture / driver-testing loops to `sf-driver`** so
  the screenshot/crop/phase-walk churn stays out of the (expensive) main
  context; the main model designs + writes code, the subagent drives + verifies.

Call sub-scripts directly (`lib/net.sh …`) only for debugging; normal use is `sf`.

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
  **GPU-backed compositor's Xwayland**. **Headless + GPU is solved with a
  headless `sway`** (see `launch.sh` `MODE=gpu`) — the working recipe, each part
  hard-won:

  - **sway, not weston.** `weston --backend=headless` renders hardware GL fine
    but loads **zero input devices** → its seat has no pointer → any
    XTEST/cursor event *crashes Xwayland*. Dead end for input. `sway` (wlroots)
    headless works: `WLR_BACKENDS=headless WLR_RENDERER=gles2
    WLR_RENDER_DRM_DEVICE=/dev/dri/renderD128 WLR_LIBINPUT_NO_DEVICES=1`. Gives
    guests hardware Intel GL via its Xwayland; no DRM-master conflict with GNOME.
  - **Input needs a *persistent* virtual pointer, created BEFORE wine.** This is
    the whole fight. With no pointer on the seat, Xwayland never makes a
    `wl_pointer`, the cursor reads as **over root**, and clicks hit the void
    (same symptom as the Xvfb no-WM case, different cause). Transient injectors
    all fail: `wlrctl` makes a fresh pointer per call (position doesn't persist),
    `swaymsg seat … cursor` needs a pointer that isn't there. Fix: hold one
    `zwlr_virtual_pointer` open for the whole session (`lib/tools/vptr`, fed via a
    FIFO) → seat caps gain pointer → cursor registers over the war3 window →
    clicks land. Keyboard is the same pattern: `lib/tools/vkbd` holds a persistent
    `zwp_virtual_keyboard`, but it must **upload an xkb keymap once** before any
    key event (built via libxkbcommon); `key()` takes Linux **evdev** keycodes,
    not X. Hotkeys then land (seat caps become pointer+keyboard).
  - **Click = position, settle, THEN press.** The engine drops a button that
    arrives in the same batch as the motion; it only fires on an *already
    hovered* widget. `control.sh` sends `abs`, sleeps `CLICK_SETTLE` (~0.2s),
    then `btn`.
  - **Capture with `grim -o HEADLESS-1`** (native wlroots, composited GPU frame,
    no X roundtrip / GL-blit race) — not `xwd`/`scrot`.
  - **Don't click Battle.net headless** — it crashes war3 (no network/CD path).
  - sway must be a child of the supervisor (plain `&`, not `setsid` — setsid
    double-forks and hides the real PID); it ignores `$WAYLAND_DISPLAY` for its
    socket name (auto-picks `wayland-N`), so resolve the name by asking a
    `swaymsg exec` child to echo its `$WAYLAND_DISPLAY`.

  **Attended mode (`MODE=desktop`)** renders WC3 in a windowed wine virtual
  desktop on the host's live GNOME `:0` (reachable from the detached agent shell:
  `wayland-0` is a filesystem socket, Xwayland `:0` answers). A human drives it
  with the real mouse/keyboard — for hosting/setup while headless bots join.
  **GNOME-Wayland blocks headless capture/inject**, so it's visual-only: grim is
  wlroots-only (mutter has no `wlr-screencopy`), root `XGetImage` returns black
  (compositing), per-window `xwd` BadMatches (redirected), and GNOME Shell DBus
  `ScreenshotArea` is `AccessDenied`. For programmatic capture+drive use
  `MODE=gpu` (sway). Clean split: desktop = human host, gpu = bots.

  Earlier dead end kept for the record: **VirtualGL** — its faker rides
  `LD_PRELOAD`, scrubbed by wine's preloader before war3.exe; its headless EGL
  backend doesn't blit wine windows anyway (game runs, audio plays, window stays
  black). Non-headless GPU also works on `:0` (GNOME): WC3 in a wine virtual
  desktop (`wine explorer /desktop=sf,800x600 …`) renders on the Intel GPU,
  clicks land via mutter focus; capture with `xwd -id <wid>`. Software Xvfb stays
  the simple headless default (`MODE=xvfb`); GPU is opt-in.

## Game facts (WC3 / Dark map)

- **Menu buttons have keyboard hotkeys** (the underlined letter) — often more
  robust than a pixel click. Confirmed: `l` opens Local Area Network, `a`
  triggers Cancel. Prefer hotkeys where one exists (`sf key <name> <c>`).
- **`sf key` sends named keys + ASCII.** `control.sh` maps names (F1-F12, Esc,
  Enter, Tab, arrows; case-insensitive) to evdev and sends vkbd's `kc <code>`;
  single chars go the ASCII path. So `sf key sf1 F11` / `Escape` / `Up` work.
  (Earlier vkbd was ASCII-only — fixed.)
- **⚠ vptr clicks don't reach in-game UI OVERLAY panels (the open input gap —
  cost a long debug).** Where `vptr` clicks land:
  - **Menus (lan/lobby): ✓** — the whole join + race-set is click-driven.
  - **In-game world + HUD: ✓** — a minimap click jumps the camera (no VNC needed).
  - **In-game overlay panels (F9-F12, e.g. F11 Allies): ✗** — a dead-on click on
    a checkbox (or the big Accept button) = zero change, at any size/speed.
  Keyboard is unaffected everywhere (`F10`→`e`→`q`→`Esc` quits a mission; `F11`
  toggles Allies). The overlay boxes toggled **only** when `wayvnc` was running
  AND a real VNC pointer had **just moved** — i.e. a connected VNC client's input
  reaches the overlay; our virtual pointer doesn't. A relative-motion nudge from
  vptr did NOT replicate it.
  - **Investigation (inconclusive):** wayvnc 0.7 uses the SAME
    `zwlr_virtual_pointer_v1` protocol — but `create_virtual_pointer_with_output`
    (output-bound). Tried binding our vptr to the output the same way → it BROKE
    menu/world clicks (absolute-motion routing changed; LAN button stopped
    responding) → reverted. So the output binding is NOT the difference; the
    overlay-reaching is more likely wayvnc keeping a connected client's pointer
    continuously present/active, which a one-shot vptr event doesn't.
  - **Implication:** drive in-game by **keyboard hotkeys** (clicks only for the
    world/HUD). Overlay actions with no hotkey — **share-unit-control** (F11 →
    Share Units checkbox) — are **unsolved headless**: settable by a real VNC
    client but not our vptr. Possible future paths: a scripted VNC client through
    wayvnc, or figuring out what keeps wayvnc's pointer "real" to the overlay.
- **LAN game list doesn't live-refresh.** A stale/empty list (or a select that
  errors "You must specify a game to join") needs a **bounce: Cancel to main
  menu, then re-enter LAN** (`l`) to repopulate. The join behaviour must do this
  before selecting a host.
- **Per-page action set = the anchors `detect.py --json` reports.** Each present
  anchor is a clickable button with live `cx cy`, so the behaviour layer reads
  the move-set off the live frame and picks — no hardcoded phase→coord table.
- **Lobby dropdowns auto-close ~1s after opening.** Open-and-select must be one
  uninterrupted action — no process/tool-call boundary between the two clicks, or
  the popup closes and the second click hits nothing.
- **Dark is a survival map — state is time-bounded.** Idle in-game and your side
  gets wiped within ~1 min, dropping back through lobby to the menu. Act fast and
  re-confirm the phase before each in-game action.

## Multi-instance (netns)

`sf` (root entrypoint) → `lib/instance.sh` bootstraps one instance as a unit
(prefix copy + netns + launch):
```
./sf up sf1 11          # provision + launch (gpu, netns); drive: ./sf phase sf1
./sf down sf1           # stop stack + remove netns (keeps prefix)
./sf destroy sf1        # down + delete prefix
./sf list
```
Teardown kills by `ip netns pids ns-<name>` — robust vs the sudo/netns re-exec
chain that masks process patterns (plain pkill leaves straggler sways). The
underlying pieces (`lib/prefix.sh`, `lib/net.sh`, `lib/launch.sh --netns`)
compose below.

Many headless instances on one host: compute already isolates by `SF_NAME`
(own sway, `wayland-N`, Xwayland `:N`, state file; GPU render node is shared
fine). Two more things must be isolated per instance:

**Prefix** — `wineserver` is per-`WINEPREFIX`, so a shared prefix means a shared
wineserver + registry + config + saves (instances fight). `prefix.sh` gives each
instance a full copy of the golden prefix (`~/.local/share/sentinelflow/
prefixes/<name>`; ext4 has no reflink, so it's a plain copy — ~3G each, no root):

```
./prefix.sh up sf1
PREFIX="$(./prefix.sh path sf1)" SF_NAME=sf1 MODE=gpu ./launch.sh --netns
```

On provision `prefix.sh` also sets a **distinct LAN player name** per instance —
the registry value `userlocal` under `[…\Warcraft III\String]` in `user.reg`
(the golden prefix's is `"Host"`), rewritten to the instance name (override with
`PLAYER_NAME`). Without this every instance shows up as `Host` and host/joiners
are indistinguishable in the game list. Set on the fresh copy only (no
wineserver yet, so it can't race wine rewriting `user.reg` on exit); renaming an
existing prefix means reprovisioning or editing `user.reg` while it's down.

**Network** — WC3 LAN binds **udp/6112**, so a second instance can't host on the
same host network.

`net.sh` fixes it: a Linux **bridge** (`br-sf`, 10.0.0.0/24) plus one **netns
per instance** (veth into the bridge). Each netns has its own 6112, but the
bridge is one L2 domain so `255.255.255.255` LAN-discovery broadcast floods to
all → instances see each other's games (one hosts, rest join).

```
./net.sh up sf1 11             # ns-sf1 @ 10.0.0.11
./net.sh up sf2 12             # ns-sf2 @ 10.0.0.12
SF_NAME=sf1 MODE=gpu ./launch.sh --netns   # runs the whole stack inside ns-sf1
```

`net.sh` runs as a normal user and elevates each privileged op via `$SUDO`
(default `sudo`; `SUDO= ./net.sh` if already root). `--netns` re-execs launch.sh
through `sudo ip netns exec` then drops back to the user. Only `ip` + `sysctl`
need root — a scoped drop-in makes it passwordless (so the agent can drive it):
`/etc/sudoers.d/sentinelflow`:
`ubuntu ALL=(root) NOPASSWD: /usr/sbin/ip, /usr/bin/ip, /usr/sbin/sysctl, /usr/bin/sysctl`

**gpu mode only** for netns — Wayland sockets live in `XDG_RUNTIME_DIR`
(filesystem, netns-agnostic); xvfb's X11 **abstract** sockets are per-netns and
would break.

**LAN discovery needs a limited-broadcast route.** WC3 announces/searches to
`255.255.255.255:6112`, which has **no route** in a fresh netns (only the /24) →
packets never egress and instances can't see each other. `net.sh` adds
`ip route replace 255.255.255.255 dev eth0` per namespace. (Verified: two netns
instances, sf1 hosts → sf2 sees "Local Game" in the list → joins → host Starts →
both load → both `in_game` on the Dark map.) If discovery still fails, a host
FORWARD policy may be filtering bridged frames — `net.sh` sets
`bridge-nf-call-iptables=0` best-effort.

## Conventions

- `set -euo pipefail` in every shell script. Make coordinates env-overridable
  (`: "${VAR:=default}"`) and re-derive dynamic positions from the live frame —
  never hardcode a position that can move.
- **Standard render res is 640×480.** WC3's video res lives in the *registry*
  (`user.reg`: `"reswidth"=dword:00000280` 640, `"resheight"=dword:000001e0`
  480), not a War3Preferences.txt. The sway output `RES` must match it or WC3
  renders smaller than the output (black margins) / stretched. Anchors are
  captured at 800×600 (`lib/detect.py` `CANON`); change res → recapture anchors (or
  rely on the canonical resize, but small-text titles degrade across a scale).
- Commits go through PRs (squash-merged to `main`).
