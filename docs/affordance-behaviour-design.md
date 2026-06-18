# SentinelFlow — Affordance + Behaviour layer (design)

> Status: **design, not yet implemented.** Produced by a 3-proposal panel →
> synthesis → adversarial critique. The critique found real page-coupling leaks
> in the first cut; the **Binding resolutions** below override the synthesized
> body wherever they conflict. In-game policy is intentionally **deferred** — only
> its seam is designed.

## Goal

Dissolve page/phase coupling. One capture → **affordances** ("what decisions can
I take now"), like a human reading a screen — never "this is the lan page → these
coords". Move all behaviour off the shell into the typed async service. Shell
keeps only `bootstrap` + `instance` (+ the infra they call).

Three new modules under `lib/service/` (inside the pyright-strict gate):
`affordance.py` (pure perception: frame → Situation), `behaviour.py` (per-instance
intent-sequence engine + the deterministic flows + the policy **seam**),
`orchestrate.py` (the cross-instance `recon` driver — a client, owns no devices).
`detect.derive_phase` is **demoted** to an advisory `tag` used only for
guards/termination, never to look up a coordinate.

## Binding resolutions (from the adversarial critique — these win)

1. **Action selection is affordance-keyed, NOT phase-keyed.** The goal planner
   must pick the highest-priority goal intent that is actually **present in the
   live move-set this frame** (`by_intent(s, intent) is not None`) — never
   `advance.get(s["tag"])`. A goal = a priority-ordered set of intents; it reaches
   the goal from *any* situation that exposes the affordance. `tag` is reserved
   for goal-termination and guards only. (This is the whole point — the first cut
   kept drive.py's `{phase: anchor}` table with intent strings as values; that is
   rejected.)
2. **Blind targets are NOT faked affordances.** Undetected UI (share checkboxes,
   Accept, the LAN game row) does NOT enter `read_situation`'s affordance list as
   a `tag`-keyed coord. The behaviour supplies those coords as **explicit params**
   (the existing `SHARE_BOXES`/`ACCEPT`/`JOIN_ROW` env overrides), labelled DEBT
   in the behaviour's own config — not masquerading as perception. Priority
   backlog: capture `chk_share_units_row1/2`, `btn_accept_allies`, `lan_game_row`
   anchors to turn these into real `kind="anchor"` affordances.
3. **Intent vocab is decisions, not screen names.** Drop the `hud_menubar →
   open_allies` mapping (open_allies = the F11 **key** affordance, gated on the
   `hud_menubar` anchor being present, i.e. perceived in-game evidence — not on
   `tag=="in_game"`). Menu-transition intents (`lan`/`create_game`/`start_game`)
   are an accepted menu-domain leaf, documented as such, and MUST NOT define
   in-game action selection.
4. **`join` completion is verified, not assumed.** The engine honours a step's
   done-condition: after the act, it confirms the joiner actually left `lan`
   (`tag != lan`) before reporting success — `Outcome.ok` reflects the real check,
   not "ran out of steps".
5. **The LAN refresh-bounce is wired in.** The join planner injects `back`→`lan`
   when a join attempt doesn't take (consecutive-`lan` counter / the "must specify
   a game" dialog), porting `join.sh`'s bounce — not left as prose.
6. **Repeated intents are disambiguated.** The two Share-Units rows are distinct
   intents (`share_units_row1/row2`), so `by_intent` stays a pure first-match.
7. **`Escape`-as-confirm is menu-only.** Never sent mid-share (it reverts the
   Alliances panel); `commit` = the Accept click only.
8. **pyright-strict stays literal-0.** The wait sentinel is a `Step.wait: bool`
   field, not `intent="__wait__"`; `IntentId` stays a closed `Literal` (no
   raw-anchor-name fallback into the intent type).
9. **`orchestrate.py` is plain synchronous** (sequences blocking HTTP to the two
   services; owns no event loop, no devices).
10. **`read_situation` is deviceless** — `screen` is injected; it never calls
    `control.screen()` (which would touch Xlib off the worker). Capture + decide
    stay one `run_device` job so the acted affordance comes from the same frame.

## Staged plan

**Phase A — safe-additive (zero breakage; build the abstraction):**
`affordance.py` (pure, unit-tested on literal `Found` fixtures) → `/situation`
route + optional `sf situation` → `behaviour.py` (deviceless core +
Fake Sensor/Effector test suite) → extract `InstanceClient` from `sfctl.py`
(byte-identical CLI). Nothing removed; `drive.py`/`*.sh` still own live flows.

**Phase B — needs approval (swap + delete proven flows, one PR each,
live-verified before the next):** `/behaviour` saga route → swap `sf drive` then
delete `drive.py` → swap `sf share` delete `share.sh` → swap `sf join` delete
`join.sh` → `orchestrate.py` swap `sf recon` delete `recon.sh`.

**Phase C — optional:** intent-tap for layout-portable macros.

---

## Synthesized design (full body — superseded by the resolutions above where they conflict)

# SentinelFlow: Situation → Affordance → Behaviour (SAB) design

## 0. Goal and what this dissolves

Today behaviour is split across the shell (`lib/scripts/{recon,join,share}.sh`) and a host-side Python CLI that shells back into itself (`lib/service/drive.py` — note it calls `sfctl.py` over `subprocess`, it is **not** in-service). Action selection is coupled to the *page label* in two places: `drive.py`'s `ADVANCE: dict[str,str]` (drive.py:41-46, "phase → anchor name") and the bespoke per-script flows.

This design replaces page→coord coupling with **Situation → Affordances**: from one capture the system reports the abstract decision options available now, each with a live target. It moves all behaviour into typed Python in `lib/service/`, leaving the shell as pure infra.

Three new modules, all under `lib/service/` (so they fall inside `pyrightconfig.json`'s `include: ["lib/service"]` strict gate):

1. `affordance.py` — the perception mapper (pure, deviceless).
2. `behaviour.py` — the per-instance behaviour engine + the deterministic flows + the policy seam.
3. `orchestrate.py` — the cross-instance recon orchestrator (a client, owns no devices).

Demotion, not deletion, of `detect.derive_phase`: its label survives as a coarse **advisory tag** used only for guards (dialog/loading/unknown) and for keying blind affordances — never to look up a coordinate. This is the one honest concession (see §9): action-selection coupling is gone; guard/blind-context coupling remains because dialog/loading have no affordances to key off.

---

## 1. Affordance schema (`lib/service/affordance.py`)

Reuse `detect.Anchor` fields (`detect.py:43-50`: `score, cx, cy, w, h`). An Affordance is one decision option with how to act on it, decoupled from any page name.

```python
from __future__ import annotations
from typing import Literal, Optional, TypedDict
from detect import Found  # {name: Anchor}; Anchor has score/cx/cy/w/h

Kind = Literal["anchor", "blind", "key"]

class Affordance(TypedDict):
    intent: str          # closed vocabulary id (see §2); never an anchor name to consumers
    kind: Kind           # how the target is obtained / how confident
    cx: int              # click target, NATIVE px (anchor: off the frame; blind: denormalized)
    cy: int
    key: Optional[str]   # set when a hotkey exists for this option ("l","F11","Escape"); else None
    score: float         # detection confidence; 1.0 for key-only, 0.0 for blind (honest: undetected)
    source: str          # provenance: "anchor:<name>" | "blind:<id>" | "key:<k>"

class Situation(TypedDict):
    tag: str                       # derive_phase() label — ADVISORY hint only (guards/blind-context)
    score: float
    affordances: list[Affordance]  # the move-set, ordered: anchored (by score desc), then key, then blind
    raw: Found                     # the underlying anchor dict — debug / escape hatch
```

`TypedDict` (not `@dataclass`) keeps these JSON-trivial for the `/situation` route and `Found` reuse, and pyright-strict clean with no `Any` leakage (`Optional[str]` not `str|None` mixing). The ordering invariant (anchored→key→blind) is what lets a behaviour transparently prefer a detected target over a blind one.

### The producer — a pure function

```python
def read_situation(found: Found, screen: tuple[int, int], tag: str) -> Situation
```

`found = detect.find_anchors(...)`, `tag = detect.derive_phase(found)[0]`, `screen = control.screen()`. **Pure, no device imports** — so it is unit-testable by handing it a literal `Found` dict; this is the testability win (§7). It runs on whatever thread already holds `found` (i.e. inside the existing `_job_phase` worker job — see §4).

Construction, all data-driven, no page table:

1. **Anchored** — promote the EXACT logic already in `_job_phase`'s `actions` branch (service.py:183-188): every `found` entry not starting with `title_` with `score >= detect.ACTION_THRESHOLD` (detect.py:39, `0.85`) becomes `kind="anchor"`, `cx/cy` off the frame, `score` from the match, `intent = ANCHOR_INTENT.get(name, name)`, `key = INTENT_HOTKEY.get(intent)`, `source = f"anchor:{name}"`. `title_*` stay excluded (phase evidence, not decisions) — identical to today. `hud_menubar` is in-game evidence; it maps to an intent but a behaviour rarely targets it (it is the menubar strip).
2. **Key** — `KEY_AFFORDANCES`: a small table of hotkeys that exist independent of pixels, emitted only when the `tag` says they apply (`l`→lan on `main_menu`/`lan`-adjacent, `F11`→alliances when `in_game`, `Escape`→back). `kind="key"`, `score=1.0`, `cx=cy=0`, `source=f"key:{k}"`. This makes the CLAUDE.md "menu buttons have keyboard hotkeys, prefer them" fact first-class.
3. **Blind** — `BLIND_AFFORDANCES` keyed by coarse `tag` (the only residual use of the page label for emission), normalized coords denormalized against `screen`. `kind="blind"`, `score=0.0`, `source=f"blind:{todo_anchor}"`. See §6.

A consumer asks by intent, never by anchor name or coord:

```python
def by_intent(s: Situation, intent: str) -> Optional[Affordance]:
    return next((a for a in s["affordances"] if a["intent"] == intent), None)
```

Because `affordances` is pre-ordered anchored→key→blind, `by_intent` naturally returns the highest-confidence way to satisfy the intent.

---

## 2. Intent vocabulary (`lib/service/affordance.py`)

A closed, page-free verb vocabulary. The ONLY phase→coord coupling removed is replaced by data tables (anchor→intent, intent→hotkey, tag→blind) — never `{page: {intent: coord}}`.

```python
# closed intent vocabulary (string constants; a Literal alias for typing)
IntentId = Literal[
    "single_player", "lan", "create_game", "start_game", "join_game",
    "select_row", "back", "quit",
    "confirm",                         # btn_ok / dialog clear (a.k.a. dismiss)
    "open_allies", "share_units", "commit",   # in-game share flow (seam-adjacent)
]

# anchor name -> intent. Adding a btn_* anchor is one line; an UNMAPPED anchor
# falls back to intent == its own name (so new anchors are usable with no code change).
ANCHOR_INTENT: dict[str, IntentId] = {
    "btn_single_player":      "single_player",
    "btn_local_area_network": "lan",
    "btn_create_game":        "create_game",
    "btn_start_game":         "start_game",
    "btn_join_game":          "join_game",
    "btn_ok":                 "confirm",
    "btn_cancel":             "back",
    "btn_quit":               "quit",
    "hud_menubar":            "open_allies",   # presence == in_game; not usually a target
}

# intent -> hotkey (CLAUDE.md: l opens LAN, F11 alliances, Escape back/dismiss).
INTENT_HOTKEY: dict[str, str] = {
    "lan": "l", "back": "Escape", "open_allies": "F11", "confirm": "Escape",
}
```

The decoupling the vision asks for falls out: `create_game` is emitted from BOTH the `lan` screen and the `map_select` screen because the `btn_create_game` anchor is present on both (detect.py PHASE_RULES confirms map_select shares buttons with lan). A behaviour says "give me a `create_game` affordance" and whichever screen currently exposes it satisfies the request — no per-screen coordinate. `read_situation` never hardcodes which intents belong to which phase; it emits every intent for which a present affordance (anchor OR applicable key/blind) exists.

---

## 3. Behaviour engine + the deterministic flows (`lib/service/behaviour.py`)

A Behaviour is an **intent sequence with reactive guards**. The engine is one loop; all flow specifics are data. The decision core is deviceless (the policy seam, §8); only I/O is awaited.

### Step / Result / the deviceless ports

```python
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Literal, Optional, Protocol
from affordance import Situation, IntentId

@dataclass
class Step:
    intent: IntentId
    via: Literal["click", "key", "auto"] = "auto"   # auto = hotkey if the affordance carries one, else click
    settle: float = 2.0                             # post-action wait (start_game -> 25.0, per drive.SETTLE)
    optional: bool = False                          # skip if not currently affordable (don't fail)
    done_tag: Optional[str] = None                  # success = tag becomes/!= this (e.g. join: "!lan")

class Outcome(TypedDict):
    ok: bool
    goal: str
    tag: str
    steps_done: int
    reason: str

# The ONLY device touchpoints, injected so the decision core stays deviceless+testable.
class Sensor(Protocol):
    async def situation(self) -> Situation: ...     # one capture+detect+map (one run_device job)

class Effector(Protocol):
    async def click(self, x: int, y: int) -> None: ...   # one run_device job
    async def key(self, k: str) -> None: ...             # one run_device job
    async def wait(self, s: float) -> None: ...          # asyncio.sleep — NOT on the worker
```

### The planner = the policy seam

Factor step-selection out of the loop into a Protocol. The deterministic flows are a trivial planner; the future in-game policy (§8) is another planner over the SAME `Situation`.

```python
class Planner(Protocol):
    def next(self, s: Situation) -> Optional[Step]: ...   # None = done/idle; pure, sync, testable

@dataclass
class ScriptPlanner:                  # the deterministic flows: walk a fixed intent list
    steps: list[Step]
    goal_tag: Optional[str] = None
    _i: int = 0
    def next(self, s: Situation) -> Optional[Step]:
        if self.goal_tag is not None and s["tag"] == self.goal_tag:
            return None
        if self._i >= len(self.steps):
            return None
        return self.steps[self._i]    # the engine advances _i on success (see loop)

@dataclass
class GoalPlanner:                    # reproduces `sf drive` exactly: phase-hint -> next intent
    goal_tag: str
    advance: dict[str, IntentId] = field(default_factory=lambda: ADVANCE_INTENT)
    def next(self, s: Situation) -> Optional[Step]:
        if s["tag"] == self.goal_tag:
            return None
        intent = self.advance.get(s["tag"])
        return Step(intent) if intent else None   # no rule -> engine bails (drive.py "no advance rule")
```

`ADVANCE_INTENT` is `drive.py`'s `ADVANCE` table re-expressed as intents (the only change: values are intents, resolved off the live Situation, not anchor names):

```python
ADVANCE_INTENT: dict[str, IntentId] = {
    "main_menu":  "lan",
    "lan":        "create_game",
    "map_select": "create_game",
    "lobby":      "start_game",
}
```

### The shared guards (lifted from drive.py)

One guard pass runs BEFORE consuming the planner's step, generalizing `drive.py:95-104`'s preamble. This replaces the dialog/loading/unknown/stuck handling duplicated across `drive.py`, `recon.sh`, `join.sh`:

```python
WAIT_TAGS = {"loading", "unknown"}     # drive.py:52 WAIT_PHASES — transient, wait+reread
STUCK_LIMIT = 6                        # drive.py:54
MAX_STEPS = 40                         # drive.py:53

def guard(s: Situation) -> Optional[Step]:
    """A reactive override step, or None to defer to the planner."""
    if s["tag"] == "dialog":                       # drive.py:95 — clear popups over any screen
        return Step("confirm", settle=2.0)
    if s["tag"] in WAIT_TAGS:                       # drive.py:102 — transient, don't count as progress
        return Step("__wait__", settle=2.0)         # sentinel: engine sleeps+rereads, no act
    return None
```

### The engine — one loop, capture/decide/act discipline

```python
async def run_behaviour(planner: Planner, sensor: Sensor, eff: Effector,
                        goal: str = "") -> Outcome:
    last_tag, stuck = None, 0
    for step_n in range(1, MAX_STEPS + 1):
        s = await sensor.situation()               # ONE run_device job: capture+detect+read_situation
        tag = s["tag"]

        if goal and tag == goal:
            return {"ok": True, "goal": goal, "tag": tag, "steps_done": step_n, "reason": "reached"}

        # stuck-detection (drive.py:86-93): an actionable tag that keeps recurring -> bail
        if tag == last_tag and tag not in WAIT_TAGS:
            stuck += 1
            if stuck >= STUCK_LIMIT:
                return {"ok": False, "goal": goal, "tag": tag, "steps_done": step_n, "reason": f"stuck in {tag}"}
        else:
            stuck = 0
        last_tag = tag

        step = guard(s) or planner.next(s)         # guards win; else the planner's decision
        if step is None:
            return {"ok": True, "goal": goal, "tag": tag, "steps_done": step_n, "reason": "planner done"}
        if step.intent == "__wait__":
            await eff.wait(step.settle); continue

        aff = by_intent(s, step.intent)
        if aff is None:                            # intent not affordable on THIS frame
            if step.optional:
                _advance(planner); continue        # ScriptPlanner: pop the step
            await eff.wait(step.settle); continue  # required-but-absent: wait+retry (drive.py:111-113)

        # ACT on the affordance resolved from the SAME capture (no stale target):
        if step.via == "key" or (step.via == "auto" and aff["key"]):
            await eff.key(aff["key"] or "")
        else:
            await eff.click(aff["cx"], aff["cy"])
        _advance(planner)                          # ScriptPlanner: this step satisfied
        await eff.wait(step.settle)
    return {"ok": False, "goal": goal, "tag": last_tag or "", "steps_done": MAX_STEPS, "reason": "exhausted"}
```

**Critical correctness point (a real bug-class the proposals under-specified):** the affordance acted on MUST come from the same `s = await sensor.situation()` that decided the step. `sensor.situation()` does `capture → find_anchors → read_situation` as ONE `run_device` job, so the `cx/cy` are from the frame the decision saw. The engine never re-captures between decide and act, and the act is a separate short job — so no stale-target race and the worker is released between jobs.

`_advance(planner)` is a tiny helper that bumps `ScriptPlanner._i` (a no-op for `GoalPlanner`, which re-derives from the live tag each loop).

### The four deterministic flows (data, ~one line of Step list each)

```python
def behaviour_drive(goal: str) -> tuple[Planner, str]:
    return GoalPlanner(goal), goal                 # = `sf drive`, exactly drive.py's walk

def behaviour_host() -> tuple[Planner, str]:       # drive to lobby (host, no start)
    return GoalPlanner("lobby"), "lobby"

def behaviour_start() -> tuple[Planner, str]:      # one-shot: click Start, reach in_game
    return ScriptPlanner([Step("start_game", settle=25.0)], goal_tag="in_game"), "in_game"

def behaviour_join() -> tuple[Planner, str]:
    # drive to lan, select the (blind) first row, Join; success = left lan (joiner lobby reads unknown).
    # the refresh-bounce (CLAUDE.md: LAN list is not live) is a guard, below.
    return ScriptPlanner([
        Step("select_row"),                        # blind affordance (§6)
        Step("join_game", done_tag="!lan"),
    ], goal_tag=None), ""   # custom success handled by the join guard + done_tag

def behaviour_share() -> tuple[Planner, str]:
    # open Allies (F11), tick Share Units x2 (blind), Accept/commit (blind).
    # CLAUDE.md: checkboxes don't apply on click — Accept commits.
    return ScriptPlanner([
        Step("open_allies", via="key", settle=1.2),
        Step("share_units"),                        # blind row 1
        Step("share_units"),                        # blind row 2 (second emitted blind, §6)
        Step("commit", settle=0.6),                 # blind Accept
    ], goal_tag=None), ""
```

`behaviour_join` carries TWO flow-specific bits that drive.py's generic loop doesn't: the **refresh-bounce** and the **two-row blind** and the **done_tag="!lan"** semantics. These are handled by a small join-specific extension to the guard set (a `JoinGuard` planner-wrapper that, when the tag stays `lan` after a `select_row`+`join_game` cycle, emits `back` then `lan` to repopulate — encoding `join.sh:43-48`'s `refresh_lan` as data, and `done_tag="!lan"` means "any tag other than lan/dialog = joined", matching `recon.sh:43-54`'s `!lan` poll). The `share_units` double-emit is handled by `read_situation` returning BOTH blind rows as separate affordances with the same intent; the `ScriptPlanner` walks them in order, and `_advance` pops one per success — so the first `Step("share_units")` consumes row 1, the second consumes row 2. (See §6 for how two same-intent blinds are ordered.)

---

## 4. Service surface — per-instance behaviours as async routes (`lib/service/service.py`)

Per-instance behaviours move INTO the service as new routes, executed via a `ServiceSensor`/`ServiceEffector` whose every method is a short `run_device` job. The async supervisor pattern keeps `/phase`, `/click`, `/health` answerable mid-behaviour (the orchestrator needs this).

### New routes

```
POST /behaviour {name:"drive"|"host"|"join"|"share"|"start", goal?}
     -> 202 {job:"<id>"}                          (non-blocking; starts a supervisor task)
GET  /behaviour/<id>[?wait=1&since=<cursor>]
     -> {state:"running"|"done"|"failed", outcome?, progress:[...], cursor}
POST /behaviour/<id>/cancel  -> {ok}              (sets a cancel flag the loop checks each step)
GET  /situation              -> {tag, score, affordances, raw}   (the affordance view; /phase stays for back-compat)
```

### Why a saga, and how the single-worker invariant is respected

A behaviour does MANY device ops over tens of seconds. It must NOT be one `run_device` job — that would monopolize the single worker (`worker.py` `max_workers=1`) and head-of-line-block every other client (the exact failure the async refactor fixed). Instead:

- A behaviour runs as an **asyncio supervisor task** (created via `asyncio.create_task` when `POST /behaviour` returns 202). It owns a `Job` record `{id, state, progress: list[Progress], outcome, cancel: bool}` in a module dict.
- The supervisor runs `run_behaviour(planner, ServiceSensor(), ServiceEffector(), goal)`.
- `ServiceSensor.situation()` is `await run_device(lambda: _job_situation())` — ONE short job (capture+detect+read_situation, reusing `_job_phase`'s machinery). `ServiceEffector.click/key` are `await run_device(lambda: _job_click(...))` / `_job_key(...)` (the EXISTING jobs, service.py:205-216 — which already tap the recorder, §10). `ServiceEffector.wait` is `await asyncio.sleep(s)` — on the event loop, NEVER on the worker.
- So the worker is released between every step; `/phase` and `/click` from another client (or the orchestrator) interleave as their own worker jobs. **Every Xlib/i3ipc/cv2/grim touch is still its own `run_device` call** — the invariant is fully preserved.

Concurrency cap: one active behaviour-supervisor per instance (a second `POST /behaviour` returns 409) — two behaviours would fight the same game. Ad-hoc `/click` and `/record`/`replay` still interleave freely (they are just worker jobs). Cancel is checked at the top of each loop iteration (cheap; no mid-job interruption needed since jobs are short).

### New device job

```python
def _job_situation() -> tuple[int, JSON]:        # mirrors _job_phase, returns the Situation view
    f = f"/tmp/{NAME}-sit.png"
    control.shot(f)
    found = detect.find_anchors(f, anchors=_anchors)
    tag = detect.derive_phase(found)[0]
    sit = affordance.read_situation(found, control.screen(), tag)
    return 200, cast(JSON, sit)
```

`read_situation` is pure and called from inside the worker job (it only consumes `found` + the already-captured `screen`), so no new device resource is introduced and the worker discipline is unchanged.

### `sf` dispatch and `sfctl`

`sfctl.py` gains `cmd_behaviour(name, ...)`: `POST /behaviour` then poll `GET /behaviour/<id>?wait=1` printing streamed `progress`, exit code from `outcome["ok"]` — the same success contract `drive.py` prints today (`reached <goal>` / `stuck`). The `sf` dispatcher (sf:50-55) changes:

- `drive)` → `exec env SF_NAME=$name "$PY" "$SERVICE/sfctl.py" behaviour drive "$@"` (was `drive.py`).
- `join)` → `exec env SF_NAME=$name "$PY" "$SERVICE/sfctl.py" behaviour join` (was `join.sh`).
- `share)` → `... behaviour share` (was `share.sh`).
- `recon)` → `exec "$PY" "$SERVICE/orchestrate.py" recon "$@"` (was `recon.sh`, §5).

---

## 5. Cross-instance recon — a thin host-side orchestrator (`lib/service/orchestrate.py`)

Recon is the ONE flow that cannot live in a per-instance service: it coordinates TWO services over the `br-sf` bridge, and the host's Start must come AFTER the joiner is in (recon.sh:108 — ordering spans both instances). A single instance's service binds its own netns eth0 and knows only itself; it has no handle to the peer's URL file and no business owning the peer's worker. The host process is the only place with both URL files (`$XDG_RUNTIME_DIR/sf-<host>.url` and `sf-<join>.url`, both host-readable per CLAUDE.md). So recon is a **client of N services**, owning no devices.

### InstanceClient — factor sfctl's HTTP half

`sfctl.py:49-72` (`base_url/req/get_json/post`) is currently module-global keyed by `SF_NAME`. Refactor it into a class so both `sfctl` and `orchestrate` share one HTTP client, one per instance:

```python
class InstanceClient:                      # in sfctl.py; orchestrate.py imports it
    def __init__(self, name: str) -> None: self.name = name; self._base = _resolve_url(name)
    def get_json(self, path: str, timeout: float = 90) -> JSON: ...
    def post(self, path: str, body: JSON, timeout: float = 90) -> JSON: ...
    # convenience:
    def tag(self) -> str: return self.get_json("/phase")["phase"]
    def wait_tag(self, want: str, timeout: float) -> bool: ...     # replaces recon.sh wait_phase awk-parse
    def behaviour(self, name: str, **p: object) -> Outcome: ...    # POST /behaviour + poll to terminal
```

`sfctl.py`'s existing module functions become thin wrappers over `InstanceClient(NAME)` so the CLI is unchanged. (`_resolve_url` is the current `base_url` body — SVC_URL override, else read `sf-<name>.url`.)

### The orchestrator (recon.sh re-expressed in typed Python)

```python
async def recon(host: str, hoct: int, join: str, joct: int) -> int:
    _sh_up(host, hoct); _sh_up(join, joct)         # `sf up` stays SHELL (instance.sh) — infra
    h, j = InstanceClient(host), InstanceClient(join)
    for c in (h, j):                               # boot gate (recon.sh:72-75)
        if not c.wait_tag("main_menu", BOOT_TIMEOUT): return _fail(f"{c.name} no main_menu")
    if not (await h.behaviour("host"))["ok"]:      # host -> lobby (in-service behaviour)
        return _fail(f"{host} not at lobby")
    await j.behaviour("join")                      # joiner -> joined (left lan); in-service behaviour
    if j.tag() in ("lan", "dialog"):  return _fail(f"{join} never joined")
    await h.behaviour("start")                     # host clicks Start (1-step behaviour)
    ok = all([h.wait_tag("in_game", LOAD_TIMEOUT), j.wait_tag("in_game", LOAD_TIMEOUT)])  # recon.sh:111-117
    return 0 if ok else 1
```

The per-instance pieces (drive-to-lobby, join, start) are real in-service behaviours invoked over HTTP; the orchestrator ONLY sequences them and polls. Each instance's behaviour runs on its OWN worker independently, so the two genuinely progress concurrently where the sequence allows — `recon` just awaits HTTP. This is the load-bearing boundary the constraints demand: **per-instance behaviour runs INSIDE the owning service; recon runs ABOVE, as a client of both.**

`orchestrate.py` runs as a plain host process (`sf recon` → `exec python orchestrate.py recon ...`), NOT on any device worker — it owns no devices, only HTTP. `_sh_up` shells `sf up <name> <octet>` (instance lifecycle stays infra). Provisioning/boot-gate is exactly `recon.sh:66-75`, just typed.

---

## 6. Unanchored affordances — first-class blind targets (`lib/service/affordance.py`)

Blind targets (`share.sh`'s `SHARE_BOXES`/`ACCEPT`, `join.sh`/`recon.sh`'s `JOIN_ROW`) are represented HONESTLY: `kind="blind"`, `score=0.0`, `source="blind:<todo_anchor>"`, NO pretense of detection. There are no `chk_*`, `btn_accept`, or `lan_row` PNGs in `assets/anchors/` (verified — only 11 anchors, all menu/hud), so the debt is real and named.

```python
class BlindSpec(TypedDict):
    intent: IntentId
    nx: float          # normalized 0..1 (verified math vs the 640 layout, below)
    ny: float
    todo_anchor: str   # the anchor PNG we SHOULD capture to PROMOTE this to kind="anchor"

# keyed by coarse tag (the only residual emission-use of derive_phase).
# coords are CLAUDE.md's 640 layout, normalized (res-portable like macros).
# verified: 384,101 -> 0.6000,0.2104 | 384,144 -> 0.6000,0.3000 |
#           246,376 -> 0.3844,0.7833 | 160,147 -> 0.2500,0.3063
BLIND_AFFORDANCES: dict[str, list[BlindSpec]] = {
    # F11 Alliances panel: while open, derive_phase reads "unknown" (it covers
    # hud_menubar — CLAUDE.md). The SHARE behaviour just opened it, so it asserts
    # this context itself; the engine keys blinds off the live tag, which is "unknown".
    "unknown": [
        {"intent": "share_units", "nx": 0.6000, "ny": 0.2104, "todo_anchor": "chk_share_units_row1"},
        {"intent": "share_units", "nx": 0.6000, "ny": 0.3000, "todo_anchor": "chk_share_units_row2"},
        {"intent": "commit",      "nx": 0.3844, "ny": 0.7833, "todo_anchor": "btn_accept_allies"},
    ],
    # LAN game-list first row (join.sh/recon.sh JOIN_ROW — no per-row anchor).
    "lan": [
        {"intent": "select_row", "nx": 0.2500, "ny": 0.3063, "todo_anchor": "lan_game_row"},
    ],
}
```

`read_situation` appends these (for the matching `tag`) AFTER anchored+key affordances, denormalizing `nx*W, ny*H` against `screen`. List ORDER is the emission order, so the two `share_units` blinds come out row1-then-row2 — which is why `behaviour_share`'s two `Step("share_units")` consume them in order (the `ScriptPlanner` walks the step list; each success `_advance`s; `by_intent` returns the first un-consumed match — the engine tracks a per-intent consume-index for repeated intents, a 3-line addition).

**Honesty + promotion path:** because `score=0.0`/`kind="blind"`, the `/situation` (and `/phase?actions`, which floors at `ACTION_THRESHOLD`) DEFAULT view visibly distinguishes "detected (0.97)" from "BLIND (0.00, todo: chk_share_units)". `/phase?actions` still excludes blinds (they are below the floor), so we NEVER silently act on an unverified coord in the generic action list — only a behaviour that explicitly targets `share_units`/`commit`/`select_row` gets the blind coord. When someone captures `chk_share_units_row1.png` / `btn_accept_allies.png` / `lan_game_row.png` into `assets/anchors/`, add the anchor→intent mapping, delete the blind row, and it flows through path-1 automatically as a real anchored affordance with a real score; the prefer-anchored ordering means behaviours pick it up with zero change. The `todo_anchor` field IS the backlog, in code.

All coords stay env-overridable (`SHARE_BOXES`/`ACCEPT`/`JOIN_ROW` semantics preserved as overrides of the normalized defaults, read in `read_situation` or passed via behaviour params).

---

## 7. Testability without a live game

The split is engineered so the LOGIC tests need no instance (the live-game churn currently done by the `sf-driver` subagent is needed only for integration):

- `affordance.read_situation` is **pure** (`Found` + `screen` + `tag` → `Situation`). Unit tests feed a literal `Found` dict (copy a real `/phase?json` capture once into a fixture) and assert the emitted intents/kinds/ordering — including blind emission per tag and the prefer-anchored ordering after a "promoted" anchor appears.
- `behaviour.run_behaviour` is driven through the `Sensor`/`Effector` Protocols. A `FakeSensor` returns a scripted list of `Situation`s; a `FakeEffector` records `("click"|"key", args)`. A test asserts the intent/click sequence + `Outcome` for each flow (drive walk, host-to-lobby, join with a refresh-bounce, share's 4-step blind sequence, stuck-bail at `STUCK_LIMIT`, dialog-guard interleave). No Xlib/i3ipc/cv2/grim, no network.
- `Planner.next` is pure sync — the deterministic planners AND the future policy are testable in isolation.
- `orchestrate.recon` is tested with `InstanceClient` pointed at a stub HTTP server (or a fake `InstanceClient`) asserting the call ORDER (host→lobby before join, join confirmed before start) — the cross-instance sequencing is the only thing it owns.

The cost is maintaining `FakeSensor`/`FakeEffector` + a couple of `Found` fixtures — cheap relative to the screenshot-walk loops they replace, and all strictly typed.

---

## 8. The in-game policy seam (DESIGNED, not the policy)

The deferred autonomous in-game policy plugs onto the EXACT `Situation → choose → Step` boundary the deterministic flows use. The seam is one Protocol:

```python
class Planner(Protocol):
    def next(self, s: Situation) -> Optional[Step]: ...
```

- A deterministic behaviour is a `ScriptPlanner`/`GoalPlanner` whose choice ignores the Situation's richness and walks an intent script.
- The future in-game policy is JUST ANOTHER `Planner` over the SAME move-set: given the in-game affordances (anchored `hud_*` + future detected unit/ability affordances + blind ally/commit targets), it returns the `Step` it wants each tick. It reuses `run_behaviour`'s loop, the shared guards (dialog/loading/unknown/stuck), the device-worker discipline, progress streaming, and the prefer-anchored execution — it only swaps the brain.

What the seam DELIBERATELY leaves open (per "design the seam, not the policy"): (a) any `Observation`/`Memory` the policy accumulates beyond the frame (health/timers/threat) — `Planner.next` takes only `Situation` today; a richer policy adds its own state and is constructed with it (`MyPolicy(memory)`), the engine is unchanged; (b) `next()`'s decision logic (heuristic/RL/scripted); (c) the in-game affordance tables beyond share. The contract the policy WILL rely on is frozen now: `read_situation` is the single perception entrypoint, `IntentId` the single action vocabulary, `Planner.next` the single decision hook, `run_behaviour` the shared execution+guards+streaming. A policy ships as a new `Planner` + new entries in `ANCHOR_INTENT`/`BLIND_AFFORDANCES` for in-game actions + `POST /behaviour {name:"policy"}` constructing `run_behaviour` with that planner — no service plumbing or worker changes.

---

## 9. Demoted `derive_phase` (the one honest concession)

`detect.derive_phase`/`PHASE_RULES` are NOT deleted — the label survives as `Situation.tag`, an advisory used ONLY for:
1. **Guards** — `dialog` → confirm, `loading`/`unknown` → wait (these have no affordances to key off; they are situations to react to, not act in).
2. **Blind context** — keying `BLIND_AFFORDANCES` (the `unknown`=panel-open, `lan`=list cases).
3. **Goal termination** — `GoalPlanner`/`Outcome` ("reached `in_game`").

It is NEVER used to look up a coordinate. So: coupling for ACTION SELECTION is dissolved (intents resolved off live affordances); coupling for GUARD/BLIND CONTEXT remains by necessity. This is worth calling out vs the vision's "dissolve page/phase coupling": the page concept is demoted from "how we pick actions" to "coarse context," not 100% gone. `PHASE_RULES` is already ≥0.99 reliable, so reusing it as a hint is the cheapest correct path; reinventing dialog/loading detection as affordances on day one would be net negative.

---

## 10. Record/replay relation (orthogonal; intent-tap seam documented, not built)

Two layers, both kept, nothing ripped out:

- **Pixel tap (today, UNCHANGED):** `service.py`'s `_rec_input` (service.py:114-125) appends `{dt, phase, cmd, nx, ny|k}` for every executed input regardless of source, coords normalized. Because behaviours act through the SAME `_job_click`/`_job_key` worker jobs (which already call `_rec_input`), a running behaviour is ALREADY captured by the pixel tap with ZERO new code — a recorded `host`/`share` run replays pixel-for-pixel. This is the robust fallback and the ONLY faithful way to record BLIND clicks (blind coords are real pixels; there is no anchor to re-resolve). The `phase` field already in the macro JSONL generalizes to the Situation `tag` (same value), so formats stay compatible.
- **Intent tap (NEW, optional, documented seam — not v1):** `run_behaviour` can additionally emit an intent transcript `{dt, tag, intent, source}` per resolved step (the same data it already computes to act), via a `_rec_intent` hook mirroring `_rec_input`. This is a res- AND layout-portable macro: replay re-resolves each intent against the LIVE Situation (re-finds the current `cx/cy`) instead of replaying a frozen pixel, so intent-macros self-heal when a button moves. Replay degrades gracefully: an intent with no live affordance and a recorded blind source falls back to the recorded pixel coords — so intent and pixel lines coexist in one file, each tagged. The `sfctl` replay reader (sfctl.py:143-162) grows one branch: if a line has `intent`, `POST /situation`, match the intent, click the resolved target (falling back to `nx/ny` on miss); else the existing `nx/ny` path.

Summary: pixel record/replay = device tape (orthogonal, untouched, universal, captures blinds); intent record = a behaviour transcript that IS a re-runnable behaviour. v1 keeps pixel record/replay exactly as-is and ships the intent tap as a one-branch follow-up.

---

## 11. Migration map (each flow → new home, what shell remains)

| Flow | Today | New home | Shell that remains |
|---|---|---|---|
| **drive** | `lib/service/drive.py` (host-side Python CLI; shells `sfctl.py` per step, drive.py:57,62) | DELETED → `behaviour.py` `GoalPlanner` + `run_behaviour`, in-service via `POST /behaviour {name:"drive",goal}`. `ADVANCE`→`ADVANCE_INTENT`; `SETTLE`/`WAIT_PHASES`/`STUCK_LIMIT`/`MAX_STEPS` → guards + per-`Step.settle`. | — |
| **host** | implicit (drive→lobby in recon.sh) | `behaviour_host()` = `GoalPlanner("lobby")`. New named behaviour. | — |
| **start** | `recon.sh:108-109` (click Start) | `behaviour_start()` = 1-step `ScriptPlanner([Step("start_game",settle=25)])`, goal `in_game`. | — |
| **join** | `lib/scripts/join.sh` (shell) | DELETED → `behaviour_join()` (`select_row` blind → `join_game`, `done_tag="!lan"`) + `JoinGuard` for the refresh-bounce (`join.sh:43-48`→`back`+`lan` as data) and "must specify a game" dialog-retry. `JOIN_ROW`→blind `BlindSpec`. `POST /behaviour {name:"join"}`. | — |
| **share** | `lib/scripts/share.sh` (shell, blind coords) | DELETED → `behaviour_share()` (`open_allies` key F11 → `share_units`×2 blind → `commit` blind). `SHARE_BOXES`/`ACCEPT`→blind `BlindSpec`s. `POST /behaviour {name:"share"}`. | — |
| **recon** | `lib/scripts/recon.sh` (shell, cross-instance) | DELETED → `lib/service/orchestrate.py` (host-side client driving 2 `InstanceClient`s via `/behaviour`+`/phase`). Still shells `sf up` for provisioning. `sf recon`→`exec orchestrate.py`. | `sf up`/boot-gate calls `instance.sh` (infra). |
| **record/replay** | server tap `service.py _rec_*`; client reader `sfctl.py` | UNCHANGED. Optional intent-tap is a documented follow-up. | — |
| **launch-orchestration** | `launch.sh` (sway/wine/netns/state-file/service-spawn supervise+teardown) | STAYS shell — it is infra, not behaviour. No launch logic moves. | all of `launch.sh`. |

**New Python files:** `lib/service/affordance.py` (Situation/Affordance/`read_situation`/`ANCHOR_INTENT`/`INTENT_HOTKEY`/`BLIND_AFFORDANCES`), `lib/service/behaviour.py` (`Step`/`Planner`/`ScriptPlanner`/`GoalPlanner`/guards/`run_behaviour` + the 4 flows), `lib/service/orchestrate.py` (cross-instance recon). **Modified:** `service.py` gains `/situation` + `/behaviour*` routes + `_job_situation` + `ServiceSensor`/`ServiceEffector` + the `Job` supervisor; `sfctl.py` gains `cmd_behaviour` + the `InstanceClient` class; `sf` dispatcher re-points `drive`/`join`/`share`/`recon`. `detect.py` is reused as-is (`find_anchors`/`derive_phase`/`ACTION_THRESHOLD` unchanged).

**Shell that REMAINS (infra only):** `bootstrap.sh`, `instance.sh` (up/down/destroy/list — process+netns+prefix lifecycle), and the low-level infra they compose: `launch.sh`, `net.sh`, `prefix.sh`, `view.sh`. The `sf` dispatcher stays shell but its game-flow arms become thin `exec sfctl.py behaviour …` / `exec orchestrate.py` calls. Net deletion: `recon.sh`, `join.sh`, `share.sh`, `drive.py`. No menu/lobby/share/join LOGIC remains in any `.sh`.