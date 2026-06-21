# Simple Fleet Intents — Plan (for a later dynamic Workflow to execute)

## Goal (one line)
A **simple, reliable, dashboard-controlled** bot that runs the SAME small set of
intents on **every instance**: **join → set Human → share units → pick hero → keep
sending money**. Each intent is a **checkbox (on/off)** with **live status**, both
**per-instance** and **fleet-wide**, visible on the `sfd` dashboard.

This is a SEPARATE, stripped-down mode — NOT the full routine. Drop
`upskill`/`cast`/`retreat`/`go_lane` (not wanted here, less reliable). Keep the full
routine intact; this adds a `simple` ruleset beside it.

## The 5 intents

| # | intent      | phase      | kind          | gate (`when`)                          | exists today |
|---|-------------|------------|---------------|----------------------------------------|--------------|
| 1 | `join`      | lan/lobby  | flow (once)   | tag∈{lan} and not yet joined           | behaviour `join` (incl. race-set via JoinGuard) |
| 2 | `set_race`  | lobby      | flow (once)   | joiner lobby, race≠Human               | behaviour `join` does it; `lobby_race_dropdown`→`set_race` intent exists |
| 3 | `share`     | in_game    | flow (once)   | in_game, no hero shared (`hero_present`)| rule `share` ✅ |
| 4 | `pick`      | in_game    | flow (once)   | in_game, no hero (`hero_present`)      | rule `pick` ✅ |
| 5 | `send_money`| in_game    | flow (recurring, cooldown) | in_game, gold≠0 (`gold_zero` False) | rule `send_gold` ✅ (alias to `send_money`) |

`send_money` target = the ally/host row (memory: Host = 3rd teal row in F11 Resource
Trading). Recurring = cooldown-paced like the current `send_gold`.

## Architecture — EXTEND the routine engine + add an IntentBoard

The routine engine, the policy-as-data ruleset, the `name→builder` registry, and
`apply_toggles`/`compile_ruleset` already exist. Build on them; do not replace.

### 1. `IntentBoard` (per-instance, MUTABLE runtime state) — the crux
A small object the service holds and shares with the running routine:
```
IntentBoard:
  enabled: dict[str, bool]   # intent -> on/off   (the DASHBOARD writes this)
  status:  dict[str, str]    # intent -> pending|active|done|disabled|error  (the ROUTINE writes)
  meta:    dict[str, dict]   # intent -> {last_fired_ts, count, detail}
```
- Seeded from `SIMPLE_RULESET` on routine start.
- Lives on the service (per instance). Mutated on the asyncio event loop only → no
  lock needed (single device worker; board ops are pure dict writes on the loop).

### 2. `SIMPLE_RULESET` (data) — the 5 intents
A new ordered `list[RuleSpec]` beside `DEFAULT_RULESET`:
`[join, set_race, share, pick, send_money]`. Reuse the existing `share`/`pick`/
`send_gold` builders (register `send_money` as an alias of `send_gold`). Add two new
rule builders wrapping the existing behaviours: `join` and `set_race`.

### 3. Runtime toggles — the routine reads the board EACH CYCLE
Today the ruleset is compiled ONCE at start (toggles are env-time). Change
`run_routine` (or `select_rule`) to consult `board.enabled[rule.name]` every cycle —
a disabled rule is skipped (status→`disabled`); re-enabling it resumes next cycle.
This is what makes the dashboard checkboxes live. The compiled `list[Rule]` still
holds ALL 5; `enabled` gates dispatch at runtime.

### 4. Status tracking — the routine WRITES the board
On each cycle, for each rule: `disabled` (toggled off) / `pending` (enabled,
`when()` not yet true) / `active` (dispatching now) / `done` (once_key latched) /
`error` (flow returned not-ok). The existing `RoutineMemory` once_keys (`PICKED`,
`SHARED`) feed `done`. Stamp `meta.last_fired_ts`/`count` on each fire.

### 5. Service API (`core/service.py`) — read + toggle
- `GET  /intents?` → `{intents:[{name,enabled,status,last_fired,count,detail}], running:bool}`
- `POST /intents` `{name, enabled}` → flip one intent's `board.enabled` (takes effect next cycle)
- (the running routine is fired as today via `POST /behaviour {name:"simple"}`)

### 6. Fleet fan-out (`controller.py` + `daemon.py`)
- Controller: `intents(name)` (read one), `toggle(name, intent, enabled)` (write one),
  `toggle_all(intent, enabled)` (fan out to every live instance via the FleetClient).
- Daemon routes: `GET /api/intents?name=`, `POST /api/intents?name=&intent=&enabled=`,
  `POST /api/intents/all?intent=&enabled=`, `POST /api/simple?name=` (or `/all`) to
  fire the simple routine.

### 7. Dashboard UI (`daemon.py` `_PAGE`)
- Per-instance card gains an **intents panel**: 5 rows, each `☑ <intent> · <status badge>`
  (green=done, blue=active, grey=pending, dark=disabled, red=error). Polls
  `/api/intents?name=` each tick (like it polls `/state`/`/decide`).
- Toggling a checkbox → `POST /api/intents?...`.
- **Fleet bar** at top: 5 global checkboxes (`POST /api/intents/all`) + a
  **"start simple (all)"** button (`POST /api/simple/all`) that fires the simple
  routine on every instance.

## Key decisions / risks
- **Routine must run PRE-game for join/set_race.** Today the routine STOPS on
  `lan`/`lobby` (STOP_TAGS). The simple routine needs `STOP_TAGS={main_menu, defeat}`
  only, so it persists lan→lobby→in_game. (Pass a custom `stop_tags` to `run_routine`
  for the simple flow.)
- **Twin must expose lobby race state** for `set_race`'s `when` (race≠Human). The
  `lobby_race_dropdown` anchor → `set_race` affordance already exists; surface a
  `race_is_human` twin field (or fire `set_race` once whenever the joiner lobby is
  detected and a `RACE_SET` once_key isn't latched).
- **Joiner lobby reads `unknown`** (a WAIT_TAG → no dispatch). `set_race` must still
  fire there — either detect the joiner lobby via `lobby_race_dropdown` (promote it
  out of `unknown`) or special-case the simple ruleset to dispatch on the lobby.
- **Thread-safety:** board is mutated only on the event loop (asyncio + single device
  worker) → no lock.
- **`join` already bundles race-set** (JoinGuard). Keep `join` as the real worker;
  `set_race` is a thin re-assert/visibility toggle. If the user disables `set_race`
  but enables `join`, document that join still sets race (or split JoinGuard).

## Staging — ship value early, lowest risk first
- **Stage 1 (MVP):** the 3 **in-game** intents (`share`/`pick`/`send_money`)
  toggleable at runtime + status + dashboard checkboxes/badges + fleet-wide toggle +
  "start simple". Reuses existing rules; only adds IntentBoard + API + UI. Highest
  value, lowest risk — the bot already joins via the existing `join`/recon path.
- **Stage 2:** add `join` + `set_race` as pre-game rules (STOP_TAGS change + twin race
  state) so the WHOLE flow is one toggleable engine.
- **Stage 3:** polish — per-intent detail (gold sent, hero name), fleet rollup,
  persist toggle state across `sf reload`.

## Files touched
- `lib/service/core/engine/routine.py` — `IntentBoard`; `run_routine`/`select_rule`
  read `board.enabled` + write `board.status` each cycle; custom `stop_tags`.
- `lib/service/apps/wc3/routine.py` — `SIMPLE_RULESET`; `send_money` alias; new
  `join`/`set_race` rule builders; a `simple_routine_rules()` entry.
- `lib/service/core/service.py` — hold the board; `GET/POST /intents`; fire `simple`.
- `lib/service/core/controller.py` — `intents`/`toggle`/`toggle_all`/`simple_all`.
- `lib/service/core/daemon.py` — `/api/intents[/all]` + `/api/simple[/all]` routes;
  dashboard intents panel + fleet bar.
- `lib/service/apps/wc3/coupler.py` — `race_is_human` twin field (Stage 2).
- tests: `test_intent_board.py` (toggle/status transitions), extend `test_routine.py`
  (disabled-skips, status writes), `test_intents_api.py` (controller fan-out).

## The dynamic Workflow (how to execute later)
A multi-phase Workflow (run with the `ultracode`/Workflow tool):
1. **Understand** — parallel readers map: the routine cycle + memory/once_keys; the
   `apply_toggles`/`compile_ruleset` path; the service GET/POST routing + `/behaviour`
   saga; the daemon `_PAGE` poll loop; the `join`/`set_race`/`lobby_race_dropdown`
   path. → a structured map.
2. **Build** — pipeline per component (engine board → ruleset/builders → service API →
   controller/daemon fan-out → dashboard UI), each stage pyright-clean.
3. **Verify** — pyright `--strict` 0 + unit tests per component; an adversarial review
   pass (toggle race conditions, status correctness, fleet fan-out errors).
4. **Live-verify** (sf-driver) — boot ≥2 instances, fire "start simple (all)", toggle
   `send_money` off/on from the dashboard, confirm each intent's status reflects
   reality (join→done, share→done, pick→done, send_money→active/paused).

## Acceptance
- Dashboard shows the 5 intents per instance with a checkbox + live status, AND a
  fleet-wide toggle row.
- Toggling an intent OFF mid-run skips it next cycle (status→`disabled`); ON resumes.
- Runs the same on ≥2 instances from one "start simple (all)" click.
- pyright `--strict` 0 errors; all tests green; live-verified across instances.
