# SentinelFlow

Headless recon/automation for Warcraft III custom maps (target: the **Dark**
survival map). No human in the loop. One idea, one loop:

> **launch wine on a headless display → screenshot → detect game phase → send
> input (click/key) → repeat.**

SentinelFlow is a **fleet orchestrator**: a daemon (`sfd`) that runs **Plans**
(intentions, expressed as data) over a fleet of instances. Each instance is a
WC3 game fronted by its own per-instance REST service; the daemon's Runner
executes a Plan across one or more of them. (It is no longer "orchestrator-free /
a screenshot-and-drive layer" — the orchestration tier is now first-class.)

## Status: launch + control working

`launch.sh` brings WC3 up and supervises it; the per-instance control service
(`core/service.py`, driven by `sf ctl` / the daemon) screenshots and sends clicks
that land. Proven end to end — menu navigation confirmed (main ⇄ Options).

- `MODE=gpu` (default; the **only headless mode**): hardware GL via a headless
  **sway** on the GPU render node; input via **XTEST** to the instance's nested
  Xwayland (`core/device/xinput.py`); capture via **grim**.
- `MODE=desktop`: attended — render on the host's live GNOME `:0` so a human
  drives with the real mouse/keyboard (hosting/setup while bots join). No
  synthetic input/capture.

Plan, in order:

1. ✅ **Wine env** — headless WC3 up + clean teardown (`launch.sh`).
2. ✅ **Control** — clicks land + drive menus (the `sf` control service).
3. **Automate** (in progress) — ✅ phase detection (anchors @640, every phase
   ≥0.99), ✅ action enumeration (`sf ctl <name> actions`), ✅ a phase-driven
   behaviour driver (the `GAME_PLAN` reaches `in_game` by hosting a single
   instance), ✅ the 2-instance **join** path (`RECON_PLAN`: host + join → both
   `in_game`, verified end to end), ✅ the in-game **routine** (prioritized rule
   engine: share → pick → upskill → send_gold → react), ✅ the autonomous OFFLINE
   loop (the `play` plan: 2-instance self-host → both `in_game` → routine plays —
   LIVE-VERIFIED).

Input on gpu mode: clicks + keys via **XTEST** straight to the instance's nested
Xwayland (`core/device/xinput.py` holds a persistent `Xlib.display.Display`,
`sf ctl <name> click`/`key` via the service). WC3 is forced to run as an X11 client
(`WINEDLLOVERRIDES=winewayland.drv=d`), so Xwayland processes XTEST entirely in
X-land — no wlroots-seat pointer/keyboard needed.

**Detection is anchor-based** (`core/engine/detect.py`, `sf ctl <name> phase`), not
whole-screen classification. `lib/service/assets/anchors/<name>.png` are small static crops of UI
elements (titles/button labels — never the animated background). detect.py
searches each over the frame (resized to a canonical `CANON` = the standard
render res; res-independent, coords NORMALIZED to [0,1] by the frame's own dims)
and reports which are present *and where* — so the
driver gets a live click target, never a hardcoded coord (`sf phase <name>
--anchor NAME` → `nx ny`, normalized floats). The **phase is derived** from which anchors are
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

## Architecture (the noun model)

The system is built from 7 nouns; each maps to a file in the tree:

- **Daemon** (`sfd` → `core/daemon.py`) — the system front door: a thin HTTP
  server + routes + embedded browser UI that hosts the control plane.
- **Fleet** (`core/fleet.py` `FleetClient`) — discovers live instances (the
  `sf-*.url` files) and fans out reads concurrently across them.
- **Instance** — one WC3 game (a netns + sway + wine) plus its per-instance
  **Service**.
- **Service** (`core/service.py`) — the per-instance async REST control surface
  (capture/input/detect/behaviour over HTTP); one per instance.
- **Runner** (`core/runner.py`) — the generic, app-agnostic executor; `run_plan`
  walks a Plan over 1+ instances (it replaced `play.py` + `orchestrate.py`).
- **Plan** — the INTENTION as DATA (`apps/wc3/plans.py`: `GAME_PLAN`,
  `RECON_PLAN`); `apps/wc3/run.py` resolves a named plan + roster and calls the
  Runner.
- **Coupler** (`core/coupler.py` + `apps/wc3/coupler.py`) — binds the **Engines**
  (`core/engine/`: `detect → perceive → affordance → behaviour`) to one game; the
  only `core → apps` import is the lazy `load_coupler`.
- **Metal** (`core/device/`: `control`, `xinput`, `sway`, `worker`) — the device
  layer (capture/input/window/the single device worker).

The daemon also holds a **Controller** (`core/controller.py`) — the brain: a
`FleetClient` plus the control actions (status/shot fan-out, behaviour proxying,
play/recon spawns, up/down lifecycle). `daemon.py` is the thin HTTP/UI shell that
delegates to it.

## Design principles (HOW we build — apply to ALL new work)

Three rules, each learned the hard way; they OVERRIDE convenience:

1. **Perceive/derive, don't hardcode.** Targets come from live DETECTION (anchors),
   the FIXED grid (`heroes.card_cell`), or TOOLTIP-DISCOVERY — never a hand-measured
   page→coord table. IDENTITY (which ability / which lobby row / which cell) is READ
   (tooltip text, blue-dominance, brightness), not inferred from position. An
   unavoidable constant (the fixed 640×480 UI) is env-overridable + tagged
   `MEASURED-LIVE` / `NEEDS-LIVE-VERIFY`. Vision/tooltip reads happen at CALIBRATION
   time and are BAKED as derived data — NOT a runtime VLM (`claude -p` at runtime is
   policy-blocked + fragile; the perceive seam stays a calibration tool).
2. **Intention as DATA, not control flow.** Orchestration Plans, the in-game ROUTINE
   (a rule list), and which rules are on/off (a policy ruleset + `SF_ROUTINE_ENABLE`/
   `SF_ROUTINE_DISABLE`) are DATA the engine executes. Toggling/reordering/tuning is a
   DATA edit, NEVER code surgery + test churn. A rule is DEFINED once (a registry) and
   enabled/disabled by policy — never deleted to disable it.
3. **Digital twin everywhere.** Every decision surface reads structured state into a
   typed MODEL (`core/engine/model.GameState`: lobby slots, the 12-cell command card,
   minimap, hp/mana, `gold`/`stop_idle`, `hero_present`/`skill_point`/`gold_zero`);
   decisions act on the MODEL, never on raw
   pixels or a page→coord table. A NEW surface gets a TWIN — perceived structure +
   the per-element ACT coord — not blind clicks. UNKNOWN is first-class (`None`):
   never fake certainty a cheap frame can't give.

**The STRUCTURED-SIGNAL lesson (the brightness trap — read it).** `region_mean`
BRIGHTNESS fails wherever the background VARIES (game terrain behind a HUD element)
or the element is PERMANENT (an always-lit icon / a fixed red "+" cross) — both
false-positive. **The DECISION RULE for a twin read:** use `detect.region_color_ratio`
(a SATURATED colour) or `detect.match_in_region` (a FIXED-appearance ANCHOR) for any
DECISION surface; use brightness ONLY for "is there content vs an empty dark HUD slot"
where the background is STABLE. Three reads were moved off brightness to structured
signals (all `apps/wc3/coupler.py`), each now a `GameState` field gating one routine
rule:
   - **`hero_present`** — the HP(pure-green)+mana(pure-blue) BAR PAIR under the
     left-edge hero-list icon (`region_color_ratio`, terrain-proof; the empty slot
     shows terrain that brightness false-positived). Gates BOTH pick and share: if a
     hero is already owned, both SKIP + latch → **resume-safe** (no re-pick/re-share
     after an `sf reload` mid-game).
   - **`skill_point`** — the learn-button WHITE point-count DIGIT
     (`region_color_ratio`; no-point ≈0.0, a point ≈0.03, floor 0.015). Gates upskill
     so the learn panel opens ONLY when a point waits (the red "+" learn cross is
     PERMANENT, so brightness could not separate the states).
   - **`gold_zero`** — a CV-COMPARE: `match_in_region` of an anchor of the gold-number
     field at 0 (`assets/anchors/gold_zero.png`), score > 0.9 ⇒ gold is exactly 0.
     Gates send_gold so it drains ONLY when gold ≠ 0 (never opens F11 on an empty
     treasury).
   The other brightness reads were AUDITED this session and KEPT (card cell
   occupied/ready, ability cooldown, `_stop_idle`, `lan_game`, lobby `name_band`):
   each reads variable content (an icon / a game+player name) over a STABLE dark
   slot/panel — brightness is the correct generic tool there.

**The in-game ROUTINE** (the play brain) layers ABOVE behaviour (walks one flow) +
actor (reactive each cycle): a prioritized RULE ENGINE over the twin
(`core/engine/routine.py` app-agnostic + `apps/wc3/routine.py` the WC3 rules).
`Rule{when(twin,memory), kind: flow|react, once_key}`; `select_rule` picks the FIRST
fireable each cycle; `run_routine` dispatches (kind `flow` → run a sub-behaviour to
completion + mark `once_key`; kind `react` → one `policy.decide(twin,hero)`+enact).
The ruleset is POLICY-AS-DATA (a `name→builder` registry + `DEFAULT_RULESET` +
`apply_toggles`/`compile_ruleset` + the env toggles). `DEFAULT_RULESET` order
(live-proven, the WC3 opening): **share → pick → upskill → send_gold → react**
(go_lane default-OFF: needs live lane calibration). Each gates on a structured
twin field (see the STRUCTURED-SIGNAL lesson above): share + pick on `hero_present`
(skip + latch when a hero is owned → resume-safe across `sf reload`), upskill on
`skill_point`, send_gold on `gold_zero`. **send_gold sits ABOVE react** — react
fires every cycle (cast-anytime, below), so a lower-priority send_gold would starve.
**upskill** front-loads the 2nd skill (`w`) then follows the stated order, fires on a
cooldown, and ALWAYS closes the learn panel with **TWO Escs** (one Esc did NOT back
out of the nested learn panel → hero stranded). The engine cooldown primitive is
`core/engine/routine.Rule.cooldown_secs` (time-based, paces upskill/send_gold;
injectable clock). Run: `sf ctl <name> behaviour routine <hero> [lane]`. Hero
abilities are DERIVED (an `AbilitySpec` carries only the card `cell`;
activate/cooldown/ready come from the grid + the generic `cell.ready`;
cell/hotkey/targeted are read via `discover-card`).

**CAST-ANYTIME** (`apps/wc3/policy.py`): `decide()` emits a cast EVERY react cycle —
it is NOT gated on the card-slot ready read. The GAME enforces the real cooldown
(arming a cooling ability is a no-op; a self/hero-targeted aim just re-selects the
hero), so emitting unconditionally maximises buff-spam and react no longer "yields
when idle". `SF_CAST_REQUIRE_READY=1` restores the off-cooldown gate.

## Layout

Two exposed entrypoints at the repo root — `sfd` (the control DAEMON / system front
door: run it to host the dashboard + REST and drive everything) and `sf` (the
lifecycle/debug CLI it calls underneath). All implementation hidden in `lib/`, split
by role: `lib/scripts/` (shell: infra + instance LIFECYCLE), `lib/service/` (python:
the control plane — split into `core/` app-agnostic and `apps/wc3/` the WC3 coupler).
`lib/tools/` is gone (the C virtual-input tools were deleted when input moved to XTEST).

**Control is a per-instance HTTP service** (`core/service.py`), not
per-call CLIs. `launch.sh` brings up the infra (sway + wine) then supervises the
service, which attaches and holds the expensive state open: one persistent
**i3ipc** connection (window/output/res), the cv2 anchor templates preloaded, and
a persistent `Xlib.display.Display` to the instance's nested Xwayland (held in
`core/device/xinput.py`'s module cache, in-process — XTEST input). It runs inside
the netns, binds `0.0.0.0:8080` (advertising its eth0 IP `10.0.0.<octet>:8080` in
the URL file), and writes its URL to `$XDG_RUNTIME_DIR/sf-<name>.url`. This service
IS the per-instance control REST API (the control surface). The `sf ctl <name> …`
debug client (`shot/move/click/key/phase/actions/res/health/record/replay/behaviour/…`)
is a thin HTTP wrapper (`core/sfctl.py`) reaching it over the `br-sf` bridge
— fast (no per-call cv2/i3ipc cold start) and one stable owner of capture/input.
Captures write to a tmpfs scratch dir (`control.SCRATCH` = `/dev/shm/sentinelflow`,
RAM), never the disk.
**`SF_AUTOPLAY` — self-drive on boot** (`lib/scripts/launch.sh` + `instance.sh`):
env-gated; once the service is healthy, launch spawns `apps/wc3/run.py <plan>` so an
instance starts driving itself the moment it comes up. Empty = off (no autopilot).
**Async + single device worker** (`core/service.py` on asyncio,
`core/device/worker.py`): the event loop pipelines concurrent HTTP/1.1 clients,
but EVERY device op (Xlib/i3ipc/cv2/grim + the macro file) runs on ONE
`ThreadPoolExecutor(max_workers=1)` worker via `run_device()`. python-xlib's
Display and i3ipc's Connection are thread-affine + not thread-safe, so funnelling
all device I/O onto that single thread serializes it (no races on the shared X
display) while the loop stays responsive — replacing the old single-threaded
http.server that head-of-line-stalled concurrent requests. The whole control
plane is `pyright --strict` clean (`pyrightconfig.json`; only the missing-stub
reports relaxed for cv2/i3ipc/Xlib).

- **Responsibility split (post-refactor): `sf` = INSTANCE LIFECYCLE + control-plane
  launcher; the CONTROL SURFACE is REST (the per-instance service + the dashboard).**
  `sf` dispatches only lifecycle/infra: `bootstrap`, `up/down/destroy/list`, `launch`,
  `reload`, `view`, and `dash` (launch the fleet dashboard). **`sf reload <name>`
  restarts ONLY the control service (the game stays up) — a HOT-LOAD of the
  service-side python (routine/coupler/policy/engine) without dropping a live game
  (a WC3 player CANNOT rejoin an in-progress game, so a full restart would lose it);
  re-fire the routine after a reload** (`lib/scripts/reload.sh`). **Game-driving (drive/
  join/share/pick-hero/cast) and orchestration (recon, play) are CONTROL — they are
  NO LONGER top-level `sf` verbs.** Drive games via the daemon `sfd` (dashboard) UI/REST,
  or per-instance via the debug client **`sf ctl <name> <verb> …`** (a thin wrapper
  over one instance's REST: `shot/grid/hover/discover/move/click/key/phase/situation/
  options/see/actions/res/health/ls/record/replay/behaviour/cast/pick-hero/send-gold/
  send-lumber`). So every `sf <verb> <name>` example below now reads `sf ctl <name>
  <verb>` (e.g. `sf ctl sf1 phase`, `sf ctl sf1 cast frog stack_buff forever`); the
  underlying REST endpoints + engine behaviour are unchanged. `sf help` lists the
  lifecycle verbs.
  - **Control daemon / front door** (`sfd [port]`, default `:9000`, `core/daemon.py`
    HTTP/UI + `core/controller.py` brain): run `sfd` to host the system — the fleet
    REST API + browser UI above the per-instance services. Orchestration is the
    generic `core/runner.py` driving Plans-as-data (`apps/wc3/plans.py`) via the WC3
    CLI entry `apps/wc3/run.py` (the controller spawns it by path). The relationship
    is NOT dockerd/docker (a client of a self-sufficient daemon): `sfd` spawns
    orchestration directly but shells out to `sf` for privileged lifecycle
    (up/down) — the daemon depends on the CLI, not the reverse — and `sf ctl`
    talks straight to a per-instance REST service, never through `sfd`. `sf` works
    standalone with or without `sfd` running. `core/fleet.py` `FleetClient` discovers live instances
    (the `sf-*.url` files) and fans out reads CONCURRENTLY. Routes: `GET /api/fleet`
    (status), `GET /api/shot?name=` (frame), `POST /api/play|behaviour|recon|offline|up|down`.
    App-agnostic (reads generic endpoints; orchestration spawns `apps/wc3/run.py` by
    path, lifecycle shells `sf`; the daemon never imports `apps/`).
  - `sf ctl <name> click NX NY` takes NORMALIZED coords (floats 0..1; nx=px/W,
    ny=py/H against the live screen) and lands in-game too — clicks work at any
    output res because the single denorm seam (`_job_click`/`_job_move` in
    `core/service.py`) multiplies by the live `control.screen()` to recover pixels
    for xinput; no special in-game click path. `sf ctl <name> res WxH` sets the
    output mode (utility; don't use it to "match" the in-game res — desyncs the swapchain).
  - `sf ctl <name> actions [--watch]` prints the live page's move-set (the present
    `btn_*`/`hud_*` anchors as click targets, score ≥ `ACTION_THRESHOLD`;
    `title_*` excluded — they signal phase, aren't decisions).
  - **Driving a single instance to a goal** (default `in_game`) runs the in-service
    **behaviour engine** (`POST /behaviour`, `core/engine/behaviour.py`): each loop
    reads the live **affordances** (`core/engine/affordance.read_situation`) and
    acts on the highest-priority goal intent actually present this frame — **not**
    a `phase→coord` table (`GoalPlanner` is affordance-keyed; `tag` only
    terminates/guards). Dismisses `dialog`, waits out loading/unknown, bails if
    stuck. `join`/`share`/`cast`/etc. all `POST /behaviour` (per-instance, e.g.
    `sf ctl <name> behaviour …` or the daemon's `POST /api/behaviour`).
    `sf ctl <name> situation` prints the live affordance move-set.
  - **Recon (a 2-instance LAN session)** is a Plan (`RECON_PLAN` in
    `apps/wc3/plans.py`), run by the generic `core/runner.py` via `apps/wc3/run.py
    recon [host ho join jo]` (default `sf1 11 sf2 12`) — triggered through the
    daemon (`POST /api/recon`) or by invoking `run.py` directly. It ups both, drives
    the host to its lobby, navigates the joiner into the host's game (row-select +
    Join), the host Starts, both load to `in_game`. Sequential so the joiner is in
    before Start (no race). The joiner lobby has no Start button → detect reads
    `unknown`, so "joined" is detected as "left the `lan` screen" and the joiner
    needs zero further input. (The single-instance autopilot is the sibling Plan,
    `GAME_PLAN`, via `run.py game <name>` / `POST /api/play`.) **Infinite join**
    (`apps/wc3/flows.JoinGuard`): the joiner bounces (Cancel → re-enter LAN) UNBOUNDED
    by default to wait out a slow human host (`SF_JOIN_BOUNCES` caps it). The runner
    has a **graceful behaviour timeout** (`core/runner.run_behaviour` catches socket
    `TimeoutError`/`URLError`/`OSError`) so a long or never-returning behaviour no
    longer crashes `run_plan`. **`PHASE_RULES` fix** (`apps/wc3/rules.py`): the
    `map_select` rule (`title_create_settings`) is ordered BEFORE the loose `lobby`
    rule, so the Create-Game-Settings screen no longer false-reads `lobby` and the
    host actually clicks Create Game.
  - **OFFLINE / AUTONOMOUS play = the 2-instance SELF-HOST.** A single instance
    CANNOT start a game (WC3 refuses: "must have an opponent"), so fully autonomous
    offline play is recon (one hosts, one joins → both `in_game`) followed by the
    in-game routine on each. The **`play` plan** is the entrypoint:
    `apps/wc3/run.py play [host ho join jo]` (default `sf1 11 sf2 12`) — self-host the
    recon session, then run the routine. **LIVE-VERIFIED end to end this session**
    (self-hosted recon → both `in_game` → routine plays).
  - `sf ctl <name> record {start <file>|stop}` / `sf ctl <name> replay <file> [--sync]` —
    macros. Recording is a **server-side input tap**: the service appends every
    input it executes (whatever the source — `sf ctl click`, a behaviour, a Plan)
    to a JSONL macro, one line per action `{dt, phase, cmd, nx, ny | k}` — coords
    are NORMALIZED [0,1] (the whole control plane is; the tap stores the nx/ny it
    received STRAIGHT, no divide-by-screen at record), `phase` the screen it was
    performed on, `dt` the inter-step delay. Replay is a **client-side reader**
    (`core/sfctl.py`): it passes the stored nx/ny STRAIGHT to `/move|/click|/key` (no
    client-side denorm) — the service's single denorm seam recovers pixels against
    the live screen, so a macro recorded at one output res replays at another.
    `--sync` waits for each step's recorded `phase` (poll `/phase`) before sending,
    instead of raw `dt` timing (robust to load times); a `null`/`unknown` recorded
    phase isn't waited on. `/click` takes normalized floats; the ONLY pixel
    conversion in the system is the `_job_click`/`_job_move` denorm seam.
- `lib/scripts/` (shell — infra/lifecycle, no *in-game* control logic) —
  `bootstrap.sh`, `launch.sh`, `net.sh`, `prefix.sh`, `instance.sh`, `view.sh`.
  All control, phase detection, behaviour, and multi-instance orchestration live
  in `lib/service/`. The boot layer itself is **not yet app-agnostic**: `launch.sh`
  hardcodes the WC3 exe path + launch line (currently around lines 36, 124-125,
  200) and `prefix.sh` is WINEPREFIX-only — both are wine/WC3-coupled today. That's
  deliberate, not an oversight: extracting an app-boot seam is deferred until a
  concrete app #2 exists to design it against, same as the `core`/`apps` split was
  cut only once WC3 specifics needed separating out.
- `lib/service/core/` (python control plane, **app-agnostic** — never statically
  imports `apps/`; the one allowed seam is the lazy `load_coupler` in
  `core/coupler.py`):
  - `service.py` — the async HTTP per-instance service + the `/behaviour` saga.
  - `sfctl.py` — the HTTP client (`sf ctl` data-plane + `InstanceClient`).
  - `fleet.py` — `FleetClient` (discover instances, fan out reads).
  - `runner.py` — the generic Plan executor `run_plan` (replaced
    `play.py` + `orchestrate.py`).
  - `controller.py` — the daemon brain (fleet + control actions, no HTTP).
  - `daemon.py` — the thin HTTP server + routes + embedded UI (`sfd`; was
    `dashboard.py`).
  - `coupler.py` — binds the engines to a game (the lazy `apps/` seam).
  - `core/device/` (**the Metal**) — `control.py` (grim capture), `xinput.py`
    (XTEST input via a persistent `Xlib.display.Display`: move/click/key), `sway.py`
    (i3ipc: window/output/res + `load_state` — a thin window/output layer, **not**
    input), `worker.py` (the single device worker).
  - `core/engine/` (the perception/decision pipeline) — `detect.py` (anchor
    detection), `perceive.py`, `affordance.py` (pure `read_situation`: frame → the
    move-set of decision options, page-decoupled), `behaviour.py` (the
    intent-sequence engine + drive/host/join/share flows + the `Planner`
    in-game-policy seam).
- `lib/service/apps/wc3/` (the WC3 **coupler** — game-specific) — `coupler.py`
  (the twin reads, incl. the structured-signal `hero_present`/`skill_point`/`gold_zero`),
  `intents.py`, `rules.py` (incl. `PHASE_RULES`), `heroes.py`, `flows.py` (blind
  targets, normalized on read; `JoinGuard`), `policy.py` (the cast-anytime `decide`),
  `routine.py` (the WC3 rule list + `DEFAULT_RULESET`), `plans.py` (`GAME_PLAN` +
  `RECON_PLAN` + `PLAY_PLAN` — orchestration as DATA), `run.py` (CLI entry: resolve a
  named plan + roster, call `core/runner.py`; verbs `game`/`recon`/`play`),
  `assets/anchors/` (incl. `gold_zero.png`).
- Scripts in `lib/scripts/` resolve siblings via `LIB` (own dir), `lib/` via
  `LIBROOT` (for `service/`), and the repo root via `ROOT` (`.venv`,
  `war3-prefix.tar.zst`). `i3ipc` + `python-xlib` are venv deps (added by
  `bootstrap.sh`; `python-xlib` arrives via `i3ipc`).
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

- **Run war3.exe RAW — no flags (no `-window`, no `-opengl`).** Both were
  rejected: `-window` dragged in a CD-ROM check + a shrunk/inset render, and
  `-opengl` was the retired software-GL path (only needed on the old software
  Xvfb). gpu/desktop are GPU-backed so the default D3D8→DXVK→Vulkan path renders
  fine fullscreen with no black margins. (wine 9.0 churned/shrank the window;
  11.11 keeps it stable at 0,0 full-size.)

- **GPU needs a GPU-backed X server — software X servers (Xvfb/Xephyr) can't.**
  Xvfb has no GPU; Xephyr `-glamor` accelerates the *server* but still hands
  guests llvmpipe (no DRI3 passthrough) — which is why the old software-Xvfb mode
  was dropped. **VirtualGL is a dead end on this wow64 wine**:
  its faker rides `LD_PRELOAD`, which wine's preloader scrubs before war3.exe, and
  its headless EGL backend doesn't blit wine windows anyway (game runs — audio
  plays — but the window stays black). Guests get hardware GL only through a
  **GPU-backed compositor's Xwayland**. **Headless + GPU is solved with a
  headless `sway`** (see `launch.sh` `MODE=gpu`) — the working recipe, each part
  hard-won:

  - **sway, not weston.** `weston --backend=headless` renders hardware GL fine
    but loads **zero input devices** → its seat has no pointer. `sway` (wlroots)
    headless works: `WLR_BACKENDS=headless WLR_RENDERER=gles2
    WLR_RENDER_DRM_DEVICE=/dev/dri/renderD128 WLR_LIBINPUT_NO_DEVICES=1`. Gives
    guests hardware Intel GL via its Xwayland; no DRM-master conflict with GNOME.
  - **Input is XTEST to the nested Xwayland — no wlroots-seat pointer needed.**
    WC3 runs as an X11 client (`WINEDLLOVERRIDES=winewayland.drv=d`), so the whole
    input path stays in X-land: `core/device/xinput.py` opens a persistent
    `Xlib.display.Display(":N")` on the instance's Xwayland and does
    `warp_pointer` (absolute X screen coords — no extent, no reference) + `XTEST
    fake_input` for buttons and keys. Verified end to end (menu AND in-game,
    clicks AND keys) **even with the wlroots seat reporting zero input
    capabilities** — Xwayland synthesises the events itself, so the old fight to
    give the seat a persistent pointer/keyboard is moot. Each instance's Xwayland
    has its own `:N` and `/tmp/.X11-unix/XN` socket (sf1=:2, sf2=:3); sway sets
    `DISPLAY` for its own children, so the per-netns display resolves there. Keys
    take X **keysyms** (`XK_*`), looked up to keycodes via the X server — no evdev
    table, no keymap upload.
  - **Click = position, settle, THEN press.** The engine drops a button that
    arrives in the same batch as the motion; it only fires on an *already
    hovered* widget. `xinput.py`'s `click()` warps the pointer, sleeps
    `CLICK_SETTLE` (~0.2s), then `fake_input` press/release.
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
  desktop (`wine explorer /desktop=sf,640x480 …`) renders on the Intel GPU,
  clicks land via mutter focus; capture with `xwd -id <wid>`. The headless
  default is `MODE=gpu` (sway); the retired software-Xvfb mode is gone.

## Game facts (WC3 / Dark map)

- **Menu buttons have keyboard hotkeys** (the underlined letter) — often more
  robust than a pixel click. Confirmed: `l` opens Local Area Network, `a`
  triggers Cancel. Prefer hotkeys where one exists (`sf key <name> <c>`).
- **`sf ctl <name> key` sends named keys + ASCII.** `core/device/xinput.py` maps names (F1-F12, Esc,
  Enter, Tab, arrows; case-insensitive) and single chars to X keysyms (`XK_*`),
  which the X server resolves to keycodes for `XTEST fake_input`. So `sf key sf1
  F11` / `Escape` / `Up` work.
- **⚠ In-game renders at 640 NATIVE — do NOT bump the output res (the "cursor
  scale" saga was self-inflicted, now corrected).** WC3 renders the in-game frame
  at the registry res (640×480), same as the menu — its D3D9 backbuffer is
  *requested* at 640 (confirmed in the wc3 DXVK log: `Requested Presentation
  Parameters … Width: 640`). A plain `sf click` (NORMALIZED coords — the denorm
  seam multiplies by the live screen) lands in-game on overlay panels (verified:
  clicking the top-bar **Quests** button toggled the panel; headless, no VNC).
  **There is no in-game cursor scaling and no special in-game click path.**
  - **What actually caused the old "2× / top-left-quarter" symptom: bumping the
    output res ourselves.** Setting `swaymsg output … mode 1280x960` makes DXVK's
    Vulkan *present* swapchain follow the surface to 1280×960 and **stick there**
    even after reverting to 640 — so the 640 output then shows a magnified
    top-left quarter of the 1280 buffer, and the cursor appears to reach only a
    quarter. The earlier "in-game renders 2×, bump to fix" was a misdiagnosis
    created by the bump during investigation. A clean never-bumped in_game has a
    640×480 swapchain and a full, correctly-framed scene.
  - **So: never bump the output for clicking.** `sf res` exists as a deliberate
    utility (e.g. VNC quality), but changing res mid-session risks the same
    swapchain desync — prefer restarting the instance if you must change res.
  - Detection (`sf phase`, canonical-resize) is res-independent. Keyboard hotkeys
    (`F10`→`e`→`q`→`Esc`, `F11`) work in-game too.
- **LAN game list doesn't live-refresh.** A stale/empty list (or a select that
  errors "You must specify a game to join") needs a **bounce: Cancel to main
  menu, then re-enter LAN** (`l`) to repopulate. The join behaviour must do this
  before selecting a host.
- **Per-page action set = the anchors `sf phase --json` reports.** Each present
  anchor is a clickable button with live NORMALIZED `nx ny`, so the behaviour layer
  reads the move-set off the live frame and picks — no hardcoded phase→coord table.
- **Lobby dropdowns auto-close ~1s after opening.** Open-and-select must be one
  uninterrupted action — no process/tool-call boundary between the two clicks, or
  the popup closes and the second click hits nothing.
- **Dark is a survival map — state is time-bounded.** Idle in-game and your side
  gets wiped within ~1 min, dropping back through lobby to the menu. Act fast and
  re-confirm the phase before each in-game action.
- **Share units = F11 → tick Share Units → Accept.** The in-game Alliances panel
  (F11) checkboxes do NOT apply on click — you must click **Accept** to commit
  (Cancel/Esc reverts). Ticking the box alone looks done (checkmark shows) but
  shares nothing. `sf share <name>` does the whole flow. Verified end to end
  (headless, XTEST). The panel is a fixed grid at 640: Share Units is the 3rd
  column (x≈384), ally rows at y≈101/144, Accept ≈(246,376) — all overridable
  (`SHARE_BOXES`, `ACCEPT`; the blind defaults + env overrides are authored as
  native 640×480 px and normalized on read in `apps/wc3/flows.py`, so the engine
  only ever sees [0,1]). While the panel is open, `sf phase` reads `unknown`
  (it covers `hud_menubar`); after Accept it's back to `in_game`.

## Multi-instance (netns)

`sf` (root entrypoint) → `lib/scripts/instance.sh` bootstraps one instance as a unit
(prefix copy + netns + launch):
```
./sf up sf1 11          # provision + launch (gpu, netns); drive: ./sf phase sf1
./sf down sf1           # stop stack + remove netns (keeps prefix)
./sf destroy sf1        # down + delete prefix
./sf list
```
Teardown kills by `ip netns pids ns-<name>` — robust vs the sudo/netns re-exec
chain that masks process patterns (plain pkill leaves straggler sways). The
underlying pieces (`lib/scripts/prefix.sh`, `lib/scripts/net.sh`,
`lib/scripts/launch.sh --netns`) compose below.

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

**gpu mode** (the only headless mode) is netns-clean — its Wayland sockets live
in `XDG_RUNTIME_DIR` (filesystem, netns-agnostic). (X11 **abstract** sockets
would be per-netns and break — one reason the software-Xvfb path was dropped.)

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
- **ALL coords above the metal are NORMALIZED [0,1]** (nx=px/W, ny=py/H against
  the live screen = `control.screen()` = the captured frame's dims). detect
  (`nx/ny/nw/nh`), affordance/situation (`nx/ny`), behaviour steps + blind
  targets, the `/phase`/`/situation`/`/click`/`/move` payloads, `sf click`/`move`,
  and the record/replay macro format are ALL normalized. There is exactly ONE
  denorm seam — `_job_click`/`_job_move` in `core/service.py` (`px = round(nx*W)`)
  — and `xinput.py` is THE METAL (pixel in, the proven XTEST path), unchanged.
  Blind defaults/env overrides authored as native 640×480 px are normalized on
  read (`apps/wc3/flows.py`), so users' env px strings still work.
- **Standard render res is 640×480.** WC3's video res lives in the *registry*
  (`user.reg`: `"reswidth"=dword:00000280` 640, `"resheight"=dword:000001e0`
  480), not a War3Preferences.txt. The sway output `RES` must match it or WC3
  renders smaller than the output (black margins) / stretched. Anchors are
  captured at 640×480 (`core/engine/detect.py` `CANON`); change res → recapture
  anchors (or rely on the canonical resize, but small-text titles degrade across
  a scale).
- **Type checking = `pyright --strict` (`pyrightconfig.json`); a PostToolUse hook
  gates every `.py` edit.** *There is no "Pylance" to install/run here:* Pylance is
  closed-source, VSCode-only, and its license forbids headless use — but its type
  engine **is** pyright, so `pyright` (already installed) gives identical "Pylance
  strict" results. Don't go looking for a Pylance CLI; it doesn't exist. The strict
  run is **0 errors** across the control plane. Two reports are deliberately relaxed
  (`reportMissingModuleSource`/`reportMissingTypeStubs=false`) only because `i3ipc`
  ships no type stubs (none on PyPI either — cv2/Xlib now resolve clean); forcing
  them to `error` surfaces exactly that one unavoidable `i3ipc` stub gap and nothing
  in our code. Want *stricter than* pyright? `basedpyright` (open fork) is the only
  installable lever — optional, not needed.
- Commits go through PRs (squash-merged to `main`).
