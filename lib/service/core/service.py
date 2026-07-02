#!/usr/bin/env python3
"""service.py — the per-instance control service. After launch.sh brings up the
infra (sway + wine), this attaches and owns the control plane: one persistent
i3ipc connection (window/output), the anchor templates preloaded into memory, and
a persistent Xlib Display for XTEST input — so commands are fast (no per-call
cv2/i3ipc cold start) and capture/input have a single stable owner.

HTTP/REST on asyncio (stdlib only), one server per instance. Supervised by
launch.sh (gpu mode): it runs INSIDE the netns, binds the netns eth0
(10.0.0.<octet>), and the host client reaches it over the br-sf bridge — same
path `sf view` uses. The reachable URL is written to $XDG_RUNTIME_DIR/sf-<name>.url
for the client to read.

Async + single device worker (NOT single-threaded): the event loop accepts and
pipelines concurrent clients (HTTP/1.1 keep-alive), but EVERY operation that
touches a non-thread-safe device resource — the Xlib Display (xinput), the i3ipc
Connection (sway), cv2 matching (detect), the grim capture + PNG writes
(control), and the macro-record file — runs on ONE dedicated worker thread via
`worker.run_device(...)`. python-xlib's Display and i3ipc's Connection are
thread-affine (create+use on the same thread) and not thread-safe; funnelling all
device I/O onto that single thread serializes them (preserving the old "single
owner, no races" guarantee) while the loop stays responsive. The event-loop
thread NEVER calls Xlib/i3ipc/cv2/grim directly. The caches behind those
resources (xinput.get(), the module _sway) are therefore only ever reached from
inside worker jobs; startup primes them on the worker thread up front.

Routes:
  GET  /health                         {ok,name,mode,output,res,screen,window}
  GET  /window                         {name,class,xid,rect}
  GET  /phase[?json|?anchor=N|?actions] detection (preloaded anchors)
  GET  /situation                      the affordance view (Situation JSON)
  GET  /see[?query=LABEL]              the SEE harness: discovered Observations (template match)
  GET  /state[?fresh=1]                the maintained stateful twin (current GameState + recent events); ?fresh forces a fresh read
  GET  /decide                         the twin -> recommended actions (situation->decision)
  GET  /behaviour[?wait=1]             current/last behaviour status (long-poll)
  GET  /intents                        the SIMPLE routine's IntentBoard: {intents:[{name,enabled,status,last_fired,count,detail}], running}
  GET  /shot[?path=...]                 image/png bytes (capture)
  GET  /grid[?x0&y0&x1&y1&step]         image/png: frame upscaled + labeled native-px grid (locate)
  GET  /brightness?x0&y0&x1&y1          {mean} mean grayscale brightness of a NORMALIZED region (state sensor)
  POST /move    {nx,ny}                 pointer move (NORMALIZED [0,1]; denorm at the seam)
  POST /click   {nx,ny}                 human-like click (NORMALIZED [0,1]; denorm at the seam)
  POST /rclick  {nx,ny}                 right-click = in-game move/attack order (NORMALIZED [0,1])
  POST /key     {k}                     key (name or char)
  POST /cell    {col,row,via?}          trigger a command-card cell off the maintained twin (via "click"=its fixed HUD coord [default] | "key"=its hotkey, falls back to click)
  POST /res     {res:"WxH"}             set output mode (utility; not a click fix)
  POST /record  {action:"start",file}  start/stop the macro input-tap (JSONL)
  POST /behaviour {name,goal?}         start a behaviour (202 + job id; 409 if one runs).
                                       name=="routine" runs the run_routine loop over the
                                       coupler's common rule list (goal="<hero> [lane]");
                                       name=="simple" runs the SIMPLE (share/pick/send_money)
                                       ruleset with a seeded IntentBoard (runtime toggle + status).
  POST /act     {max_steps?,settle?}   start the twin actor loop (decide->enact); status at /behaviour
  POST /simple  {goal?,max_cycles?}    fire the SIMPLE routine (sugar for /behaviour {name:"simple"})
  POST /intents {name,enabled}         flip one IntentBoard intent on/off (effect next cycle)
  GET  /intents  (also returns)        hero: the selected simple hero; heroes: the pickable roster
  POST /hero {hero}                    set the per-instance hero the SIMPLE routine picks (validated)
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, TextIO, TypedDict, cast
from urllib.parse import parse_qs, urlparse

import cv2  # grid overlay; cv2 is already the service's matching engine (detect.py)

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # lib/service (package root)
sys.path.insert(0, LIB)
from core.coupler import Coupler, load_coupler  # noqa: E402
from core.device import control  # noqa: E402
from core.device.sway import Sway, load_state  # noqa: E402
from core.device.worker import prime, run_device  # noqa: E402
from core.engine import actor, affordance, behaviour, detect, routine  # noqa: E402
from core.engine.behaviour import GuardFn, Outcome, Planner  # noqa: E402
from core.engine.model import Event, GameState, diff_events, resolve_cell  # noqa: E402

NAME = os.environ.get("SF_NAME", "sf")
# The app coupler carries ALL game knowledge (anchors, phase rules, intent
# tables, flows). Resolved at startup from SF_APP (default wc3); the service
# itself stays app-agnostic. coupler.load() (preloading anchors) runs on the
# worker thread inside _job_init.
_coupler: Coupler = load_coupler(os.environ.get("SF_APP", "wc3"))
# Device-owned caches, all built/used only on the worker thread (so they keep
# their single owner). Lower-case because they are mutated after init.
_sway: Sway | None = None      # persistent i3ipc handle


class Rec(TypedDict):
    """Active macro-recording state: the open JSONL handle, the monotonic time of
    the previous action (for the inter-step delay), and the macro path."""
    fh: TextIO
    last: float
    file: str


# Macro recording: when on, each input is appended to a JSONL file with the
# delay since the previous action, the phase it was performed on (for --sync
# replay), and click/move coords NORMALIZED to the screen (res-portable). The
# file is touched only from worker jobs (alongside the input it records), so the
# single worker thread is its sole writer — no lock needed.
_rec: Rec | None = None      # None when not recording

# ---- the maintained, STATEFUL twin -----------------------------------------
# A background asyncio task (_twin_loop) keeps a current GameState fresh and
# derives cross-frame EVENTS (diff_events) the snapshot alone can't express. All
# three are touched only on the event-loop thread (the loop updates them; the
# /state and /decide handlers read them) — no lock needed.
_twin_current: GameState | None = None   # the latest maintained snapshot
_twin_prev: GameState | None = None      # the previous one (for the diff)
_twin_events: list[Event] = []           # recent cross-frame events (capped)

TWIN_INTERVAL = float(os.environ.get("TWIN_INTERVAL", "1.5"))   # maintainer tick (s)
TWIN_EVENTS_CAP = 20                                            # keep the last N events

# Parsed JSON request body / response object.
JSON = dict[str, Any]


def _require_sway() -> Sway:
    """The module Sway (built at startup on the worker thread). Only reached from
    inside worker jobs, so the i3ipc Connection stays on its owner thread."""
    if _sway is None:
        raise RuntimeError("service not initialized (_sway is None)")
    return _sway


def _cur_phase() -> str:
    f = control.scratch(f"{NAME}-rec.png")
    control.shot(f)
    return _coupler.phase(f)[0]


def _rec_log(cmd: str, fields: JSON) -> None:
    if not _rec:
        return
    now = time.monotonic()
    dt = round(now - _rec["last"], 3)
    _rec["last"] = now
    _rec["fh"].write(json.dumps({"dt": dt, **fields, "cmd": cmd}) + "\n")
    _rec["fh"].flush()


def _rec_capture() -> str | None:
    """Phase BEFORE an input action (recorded so --sync replay can wait for it).
    Only screenshots when actually recording — zero overhead otherwise."""
    return _cur_phase() if _rec else None


def _rec_input(cmd: str, ph: str | None, nx: float | None = None,
               ny: float | None = None, k: str | None = None) -> None:
    """Append one input to the macro. Input is ALREADY NORMALIZED (everything above
    the metal is — the denorm seam is _job_click/_job_move), so coords are stored
    straight, no divide-by-screen here; keys stored by name."""
    if not _rec:
        return
    if k is not None:
        _rec_log(cmd, {"phase": ph, "k": k})
    else:
        assert nx is not None and ny is not None
        _rec_log(cmd, {"phase": ph, "nx": round(nx, 4), "ny": round(ny, 4)})


def _record(b: JSON) -> JSON:
    """Start/stop recording. action=start needs file=<path> (service-side fs,
    shared with the host via the mount ns). Returns the recording state. Runs on
    the worker thread (it opens/closes the shared _rec file handle)."""
    global _rec
    action = b.get("action")
    if action == "start":
        if _rec:
            _rec["fh"].close()
        path = b["file"]
        _rec = {"fh": open(path, "w"), "last": time.monotonic(), "file": path}  # noqa: SIM115 - fh persists across requests; closed on "stop"
        return {"ok": True, "recording": path}
    if action == "stop":
        path = _rec["file"] if _rec else None
        if _rec:
            _rec["fh"].close()
            _rec = None
        return {"ok": True, "stopped": path}
    raise ValueError(f"bad record action {action!r} (want start|stop)")


# ---- device jobs (run on the single worker thread) --------------------------
# Each bundles the FULL server-side work for one request so it executes
# atomically on the worker thread: capture + input + macro-log together, the
# i3ipc/grim reads together. The async handlers only await these + serialize JSON.

def _job_health() -> JSON:
    sway = _require_sway()
    w = sway.window()
    return {"ok": True, "name": NAME, "mode": os.environ.get("MODE"),
            "output": sway.output, "res": "{}x{}".format(*sway.get_mode()),
            "screen": list(control.screen()), "window": bool(w)}


def _job_window() -> JSON | None:
    w = _require_sway().window()
    if not w:
        return None
    return {"name": w.name, "class": w.window_class, "xid": w.window,
            "rect": [w.x, w.y, w.width, w.height]}


def _job_phase(qs: dict[str, list[str]]) -> tuple[int, JSON]:
    f = control.scratch(f"{NAME}-phase.png")
    control.shot(f)
    phase, score, found = _coupler.phase(f)
    if "anchor" in qs:
        a = found.get(qs["anchor"][0])
        if not a:
            return 404, {"error": f"anchor {qs['anchor'][0]} not present"}
        return 200, {"nx": a["nx"], "ny": a["ny"]}
    if "json" in qs:
        return 200, {"phase": phase, "score": round(score, 4), "anchors": found}
    if "actions" in qs:
        acts = sorted(((n, a) for n, a in found.items()
                       if not n.startswith("title_") and a["score"] >= detect.ACTION_THRESHOLD),
                      key=lambda kv: -kv[1]["score"])
        return 200, {"phase": phase, "score": round(score, 4),
                     "actions": [{"name": n, "nx": a["nx"], "ny": a["ny"],
                                  "score": a["score"]} for n, a in acts]}
    return 200, {"phase": phase, "score": round(score, 4)}


def _job_situation() -> tuple[int, JSON]:
    """The affordance view: capture + find_anchors + screen + derive_phase +
    read_situation (the pure, deviceless mapper). Mirrors _job_phase; runs whole
    on the worker thread so capture and the Situation come from one frame.
    /phase is UNCHANGED — this is an additive sibling."""
    f = control.scratch(f"{NAME}-sit.png")
    control.shot(f)
    sit = _coupler.perceive(f, control.screen())
    return 200, cast(JSON, sit)


def _job_see(query: str | None) -> tuple[int, JSON]:
    """The SEE harness: capture + the coupler's Perceiver -> discovered
    Observations. Mirrors _job_situation (one frame, whole job on the worker
    thread). `query` narrows to one sprite label; absent -> report all."""
    f = control.scratch(f"{NAME}-see.png")
    control.shot(f)
    obs = _coupler.see(f, control.screen(), query)
    return 200, {"query": query, "observations": cast(JSON, obs)}


def _job_state_raw() -> GameState:
    """Capture one frame + read the GameState twin off it (cheap-CV card cells +
    selection). The shared core of /state and the background maintainer — factored
    out so both read the model the SAME way (one capture, on the worker thread)."""
    f = control.scratch(f"{NAME}-state.png")
    control.shot(f)
    return _coupler.read_state(f, control.screen())


def _job_state() -> tuple[int, JSON]:
    """A FRESH GameState twin (capture + read_state). Mirrors _job_situation/
    _job_see (one frame, whole job on the worker thread). The maintained twin
    (GET /state) returns _twin_current; this is the fallback / ?fresh=1 path."""
    return 200, cast(JSON, _job_state_raw())


def _job_decide() -> tuple[int, JSON]:
    """The situation->decision layer: capture + read_state (the twin) + decide ->
    the recommended actions. Mirrors _job_state; the whole job runs on the worker
    thread so the twin and decisions come from one frame. The payload carries BOTH
    the state it reasoned over and the decisions, so /decide shows the full
    reasoning (see the situation, pick the action)."""
    f = control.scratch(f"{NAME}-decide.png")
    control.shot(f)
    st = _coupler.read_state(f, control.screen())
    d = _coupler.decide(st, SIMPLE_DEFAULT_HERO)
    return 200, {"state": cast(JSON, st), "decisions": cast(JSON, d)}


def _job_shot(out: str) -> bytes:
    control.shot(out)
    with open(out, "rb") as fh:
        return fh.read()


GRID_TARGET = 1200    # upscale the region's longest side to ~this many px (legibility)


def _auto_step(span: int) -> int:
    """Grid step (native px) for a region `span` px wide: coarse 40 for a full
    frame, finer (multiple of 5, ~12 lines across) when zoomed into a region."""
    return 40 if span >= 480 else max(5, round(span / 12 / 5) * 5)


def _job_grid(out: str, x0: int, y0: int, x1: int, y1: int, step: int) -> bytes:
    """Capture a frame and return it upscaled with a labeled NATIVE-px grid
    (drawn with cv2 — the service's existing image engine), so a coordinate can be
    read off in ONE look instead of iterative crop-and-zoom. Region defaults to the
    whole frame; step auto-scales to the region. Labels are native px — the SAME
    coords sf click normalizes (nx=px/W, ny=px/H), so read a box centre off the
    labels and divide by the frame dims. Vertical lines yellow, horizontal cyan."""
    control.shot(out)
    frame = cv2.imread(out)
    if frame is None:
        raise SystemExit(f"!! cannot read frame {out}")
    h_full, w_full = int(frame.shape[0]), int(frame.shape[1])
    if x1 <= x0 or y1 <= y0:                       # default / invalid -> whole frame
        x0, y0, x1, y1 = 0, 0, w_full, h_full
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w_full, x1), min(h_full, y1)
    if step <= 0:
        step = _auto_step(x1 - x0)
    s = max(1, round(GRID_TARGET / max(x1 - x0, y1 - y0)))
    crop = cv2.resize(frame[y0:y1, x0:x1], ((x1 - x0) * s, (y1 - y0) * s),
                      interpolation=cv2.INTER_LANCZOS4)
    ch, cw = int(crop.shape[0]), int(crop.shape[1])
    ystep = max(5, step // 2)
    font = cv2.FONT_HERSHEY_SIMPLEX
    for nx in range(x0 + (step - x0 % step) % step, x1 + 1, step):
        gx = (nx - x0) * s
        cv2.line(crop, (gx, 0), (gx, ch), (0, 255, 255), 1)
        cv2.putText(crop, str(nx), (gx + 1, 12), font, 0.35, (60, 60, 255), 1, cv2.LINE_AA)
    for ny in range(y0 + (ystep - y0 % ystep) % ystep, y1 + 1, ystep):
        gy = (ny - y0) * s
        cv2.line(crop, (0, gy), (cw, gy), (255, 255, 0), 1)
        cv2.putText(crop, str(ny), (1, gy - 2), font, 0.35, (60, 60, 255), 1, cv2.LINE_AA)
    ok, buf = cv2.imencode(".png", crop)
    if not ok:
        raise SystemExit("!! cannot encode grid PNG")
    return buf.tobytes()


def _qint(qs: dict[str, list[str]], key: str, default: int = 0) -> int:
    """Parse a query-string int (the /grid region/step params), default on absent/bad."""
    try:
        return int(qs[key][0]) if key in qs else default
    except (ValueError, IndexError):
        return default


def _qfloat(qs: dict[str, list[str]], key: str, default: float = 0.0) -> float:
    """Parse a query-string float (the /brightness normalized region), default on absent/bad."""
    try:
        return float(qs[key][0]) if key in qs else default
    except (ValueError, IndexError):
        return default


def _job_brightness(region: tuple[float, float, float, float]) -> JSON:
    """Capture a frame and return the mean grayscale brightness of a NORMALIZED
    [0,1] region (the generic state sensor — e.g. an ability icon dims on
    cooldown). cv2 runs on the device worker, alongside capture."""
    f = control.scratch(f"{NAME}.png")
    control.shot(f)
    return {"mean": detect.region_mean(f, region)}


def _denorm(nx: float, ny: float) -> tuple[int, int]:
    """THE SINGLE DENORM SEAM: normalized [0,1] -> live-screen pixels for xinput
    (the metal). W,H = control.screen() (== the captured frame's dims). Every
    coordinate above the metal is normalized; only here (and _job_move) do we
    recover pixels."""
    w, h = control.screen()
    return round(nx * w), round(ny * h)


def _job_move(nx: float, ny: float) -> JSON:
    ph = _rec_capture()
    px, py = _denorm(nx, ny)
    control.move(px, py)
    _rec_input("move", ph, nx=nx, ny=ny)
    return {"ok": True}


def _job_click(nx: float, ny: float) -> JSON:
    ph = _rec_capture()
    px, py = _denorm(nx, ny)
    control.click(px, py)
    _rec_input("click", ph, nx=nx, ny=ny)
    return {"ok": True}


def _job_rclick(nx: float, ny: float) -> JSON:
    """A RIGHT-click at NORMALIZED (nx,ny) — in-game, a move/attack order to that
    point (e.g. right-click the minimap to send the selected hero there). Same
    denorm seam as _job_click; button=3."""
    ph = _rec_capture()
    px, py = _denorm(nx, ny)
    control.click(px, py, button=3)
    _rec_input("rclick", ph, nx=nx, ny=ny)
    return {"ok": True}


def _job_key(k: str) -> JSON:
    ph = _rec_capture()
    control.key(k)
    _rec_input("key", ph, k=k)
    return {"ok": True}


def _job_cell(col: int, row: int, via: str) -> tuple[int, JSON]:
    """Trigger command-card cell (col,row) off the MAINTAINED twin (the primary
    in-game control surface). Reads the current twin's card, resolves HOW to act
    (resolve_cell: a hotkey press when via=="key" and the cell has one, else a
    click of its fixed HUD coord), and runs that device op. 400 (clear error) if no
    twin yet or no such cell. Runs on the device worker (it touches the metal)."""
    if _twin_current is None:
        return 400, {"error": "no twin yet (maintainer has not ticked)"}
    act = resolve_cell(_twin_current["card"], col, row, via)
    if act is None:
        return 400, {"error": f"no card cell {col},{row} in the twin"
                              " (off in_game or empty card)"}
    if act["kind"] == "key" and act["key"] is not None:
        _job_key(act["key"])
        return 200, {"ok": True, "via": "key", "key": act["key"],
                     "col": col, "row": row}
    nx, ny = act["nx"], act["ny"]
    assert nx is not None and ny is not None   # resolve_cell guarantees on "click"
    _job_click(nx, ny)
    return 200, {"ok": True, "via": "click", "nx": nx, "ny": ny,
                 "col": col, "row": row}


def _job_res(w: int, h: int) -> JSON:
    _require_sway().set_mode(w, h)
    return {"ok": True, "mode": [w, h]}


def _job_init() -> None:
    """Build the device-owned caches ON the worker thread: preload the coupler's
    anchors (cv2 is thread-affine), open the i3ipc Connection (Sway), and warm the
    Xlib Display. After this, every device resource has been created on the worker
    thread and is only ever used there."""
    global _sway
    _coupler.load()
    _sway = Sway(match=_coupler.window_match)
    # Warm the Xlib Display so it, too, is created on the worker thread (Xlib is
    # thread-affine). control.screen() touches xinput.get() -> opens the Display.
    control.screen()


# ---- the twin maintainer (background loop) ----------------------------------
# Keeps _twin_current fresh and accumulates cross-frame events. The capture+read
# is just another run_device job (_job_state_raw), so it serializes naturally with
# clicks/behaviours on the single worker — no extra lock. The loop runs on the
# event loop; it owns the module twin state (read by /state and /decide).

_twin_task: asyncio.Task[None] | None = None


def _twin_payload() -> JSON:
    """The maintained twin as the GET /state body: the current snapshot's fields
    spread alongside `events` (a superset of GameState so today's readers don't
    break). Assumes _twin_current is not None."""
    assert _twin_current is not None
    return {**cast(JSON, _twin_current), "events": cast(JSON, list(_twin_events))}


async def _twin_loop() -> None:
    """The background maintainer: every TWIN_INTERVAL, capture+read a fresh
    GameState (on the worker), derive the cross-frame events vs the previous
    snapshot, and update the module twin (capped event ring). Wrapped so a single
    bad tick never kills the loop (it logs and keeps going)."""
    global _twin_current, _twin_prev, _twin_events
    while True:
        await asyncio.sleep(TWIN_INTERVAL)
        try:
            st = await run_device(_job_state_raw)
            ev = diff_events(_twin_prev, st)
            _twin_prev = st
            _twin_current = st
            if ev:
                _twin_events = (_twin_events + ev)[-TWIN_EVENTS_CAP:]
        except Exception as e:                      # never let the maintainer die
            print(f"!! [twin] tick failed: {e}", flush=True)


# ---- behaviour supervisor (the async saga) ----------------------------------
# A behaviour runs MANY device ops over tens of seconds. It must NOT be one
# run_device job (that would monopolize the single worker and head-of-line block
# every other client). Instead it runs as an asyncio supervisor Task: each
# capture/act is its OWN short run_device job and each settle is asyncio.sleep on
# the event loop — so the worker is released between every step and concurrent
# /phase, /health, /click from another client interleave freely. One active
# behaviour per instance (a second POST /behaviour -> 409); two would fight the
# same game.

def _job_situation_state(regions: behaviour.StateRegions) -> tuple[int, JSON]:
    """_job_situation, plus the planner's declared SCALAR sensings read off the
    SAME frame: for each named region, the generic brightness sensor's mean ->
    Situation["state"][name]. One capture feeds both the affordances and the state
    (no second screenshot), so the planner's perception is coherent. Reused frame
    path matches _job_situation; cv2 runs on the worker."""
    f = control.scratch(f"{NAME}-sit.png")
    control.shot(f)
    sit = _coupler.perceive(f, control.screen())
    if regions:
        sit["state"] = {name: detect.region_mean(f, r) for name, r in regions.items()}
    return 200, cast(JSON, sit)


class ServiceSensor:
    """Sensor port: situation() is ONE short run_device job (capture + detect +
    read_situation), the same machinery _job_situation uses — so capture+decide
    is one frame and the worker is released after it. `regions` (a planner's
    declared StateRegions, default none) are sampled off the SAME frame into
    Situation["state"] — so a state-driven planner (e.g. cast-when-ready) reads
    its cooldown brightness from the same capture as its affordances."""
    def __init__(self, regions: behaviour.StateRegions | None = None) -> None:
        self._regions: behaviour.StateRegions = regions or {}

    async def situation(self) -> affordance.Situation:
        if not self._regions:
            _, payload = await run_device(_job_situation)
            return cast(affordance.Situation, payload)
        _, payload = await run_device(lambda: _job_situation_state(self._regions))
        return cast(affordance.Situation, payload)


class ServiceEffector:
    """Effector port: click()/key() are each their OWN short run_device job (the
    existing _job_click/_job_key — which also tap the macro recorder). wait() is
    asyncio.sleep on the EVENT LOOP, NEVER the worker — so settles never hold the
    device thread and /phase still answers mid-behaviour."""
    async def click(self, nx: float, ny: float) -> None:
        await run_device(lambda: _job_click(nx, ny))

    async def rclick(self, nx: float, ny: float) -> None:
        await run_device(lambda: _job_rclick(nx, ny))

    async def key(self, k: str) -> None:
        await run_device(lambda: _job_key(k))

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class BehaviourJob(TypedDict):
    """The tracked state of one running/finished behaviour supervisor."""
    id: str
    name: str
    state: str                      # "running" | "done" | "failed"
    outcome: Outcome | None


# At most one behaviour per instance (the worker is shared; two behaviours would
# fight the same game). Guarded by the single event-loop thread — no lock needed.
_behaviour: BehaviourJob | None = None
_behaviour_task: asyncio.Task[None] | None = None
_behaviour_done: asyncio.Event | None = None

# The per-instance IntentBoard — the dashboard's PERSISTENT toggle + status surface
# for the SIMPLE intents (share/pick/send_money). ONE object shared between the
# routine loop (which writes status/meta each cycle while a simple routine is live)
# and the GET/POST /intents handlers (which read status + flip enabled). It is a
# MODULE GLOBAL seeded EAGERLY at import (below) and NEVER nulled, so the three
# per-instance checkboxes are always visible + independently settable BEFORE, DURING
# and AFTER a run — decoupled from any running routine. _start_simple REUSES this
# same object (resetting only status, preserving enabled) so an operator's toggles
# survive every fire. Mutated ONLY on the event-loop thread (the handlers + the
# loop's board writes are pure dict ops on the loop; device work hops to the worker
# but never touches the board) — no lock.
def _resolve_default_hero() -> str:
    """The default hero for the SIMPLE routine (and any generic /decide|/act call
    that needs one): SF_SIMPLE_HERO overrides when set; otherwise the coupler's
    pickable_heroes() first entry (its docstring: "first entry is the default").
    "" when the app has no hero concept (empty pickable_heroes()) — never invent a
    hero string; callers already treat an unresolvable/empty hero as a graceful
    no-op (decide() degrades to no cast decisions, simple_routine_rules/_hero_post
    reject "" cleanly)."""
    env = os.environ.get("SF_SIMPLE_HERO")
    if env:
        return env
    heroes = _coupler.pickable_heroes()
    return heroes[0] if heroes else ""


SIMPLE_DEFAULT_HERO = _resolve_default_hero()

# The per-instance hero the SIMPLE routine picks — set live from the dashboard
# (POST /hero), persists like the IntentBoard. _start_simple reads it (when no
# explicit goal is passed); a running routine keeps its hero until restarted.
_simple_hero: str = SIMPLE_DEFAULT_HERO


def _simple_intent_names() -> list[str]:
    """The SIMPLE intent names (share/pick/send_money) to seed the board from —
    the COMPILED rule names off the coupler (data; no device work: simple_routine_rules
    is a pure data + heroes.HEROES lookup, so this is safe to call at import before any
    capture/i3ipc/cv2 init). The names are hero-independent (SIMPLE_RULESET is a fixed
    list), so the default hero only drives compilation. Falls back to the literal name
    list if the configured SF_SIMPLE_HERO is unknown (so a bad env can't break boot)."""
    try:
        rules, _ = _coupler.simple_routine_rules(SIMPLE_DEFAULT_HERO)
        return [r.name for r in rules]
    except ValueError as e:        # the EXPECTED bad-env case: unknown SF_SIMPLE_HERO
        print(f"!! [intents] bad SF_SIMPLE_HERO seed ({e}); "
              "falling back to the literal SIMPLE names", flush=True)
        return ["share", "pick", "send_money"]


_intent_board: routine.IntentBoard = routine.IntentBoard.seed(_simple_intent_names())


def _make_planner(name: str, goal: str) -> tuple[Planner, str, GuardFn]:
    """Build the (planner, goal, guard_fn) for a named behaviour — routed through
    the app coupler (coupler.flow), which owns the named-behaviour registry."""
    return _coupler.flow(name, goal)


async def _run_behaviour_task(job: BehaviourJob, planner: Planner, goal: str,
                              done: asyncio.Event, guard_fn: GuardFn) -> None:
    """The supervisor coroutine: drive the engine to its Outcome, record it, and
    signal completion (for ?wait long-poll). Never blocks the loop — every device
    touch inside run_behaviour is its own short run_device job; settles sleep on
    the loop."""
    global _behaviour
    try:
        # a state-driven planner (e.g. cast-when-ready) declares the regions to
        # sample; the sensor fills Situation["state"] off the same frame. Plain
        # planners declare none -> the sensor samples nothing (state stays {}).
        sensor = ServiceSensor(behaviour.planner_regions(planner))
        outcome = await behaviour.run_behaviour(
            sensor, ServiceEffector(), planner, goal=goal,
            guard_fn=guard_fn, wait_tags=_coupler.wait_tags)
        job["state"] = "done" if outcome["ok"] else "failed"
        job["outcome"] = outcome
    except Exception as e:                          # a device/engine failure
        job["state"] = "failed"
        job["outcome"] = {"ok": False, "goal": goal, "tag": "",
                          "steps_done": 0, "reason": f"error: {e}"}
    finally:
        done.set()


def _start_behaviour(b: JSON) -> tuple[int, JSON]:
    """POST /behaviour: start a named behaviour as a supervisor Task. 202 + a job
    id, or 409 if one is already running. Runs on the event loop (not the worker)
    so it can create the Task."""
    global _behaviour, _behaviour_task, _behaviour_done
    if _behaviour is not None and _behaviour["state"] == "running":
        return 409, {"error": "a behaviour is already running",
                     "job": _behaviour["id"], "name": _behaviour["name"]}
    name = str(b.get("name", ""))
    goal = str(b.get("goal", ""))
    # The "routine" name is NOT a Step-planner — it is the run_routine loop over the
    # coupler's common rule list. Dispatch it to its own supervisor (which still
    # shares the single behaviour slot + status endpoint).
    if name == "routine":
        return _start_routine(b)
    # "simple" is the Stage-1 dashboard mode: the SIMPLE rule list driven with a
    # seeded IntentBoard (runtime toggle + status). Shares the behaviour slot.
    if name == "simple":
        return _start_simple(b)
    # A NON-simple behaviour takes the slot but does NOT touch the persistent
    # IntentBoard: the per-instance intent toggles are an always-visible control
    # surface (settable before/during/after any run), not tied to a running simple
    # routine. GET /intents still reports the board (running:false while non-simple).
    planner, g, gd = _make_planner(name, goal)
    job_id = f"{name}-{int(time.time() * 1000)}"
    job: BehaviourJob = {"id": job_id, "name": name, "state": "running", "outcome": None}
    done = asyncio.Event()
    _behaviour = job
    _behaviour_done = done
    _behaviour_task = asyncio.create_task(_run_behaviour_task(job, planner, g, done, gd))
    return 202, {"job": job_id, "name": name, "state": "running"}


class ServiceTwinSource:
    """TwinSource port for the actor: twin() is ONE short run_device job (capture +
    read_state) — a FRESH coherent frame each cycle, NOT the maintained _twin_current
    (the policy keys off fast-changing cooldown/threat; a stale snapshot mis-decides).
    The worker is released after it, like ServiceSensor."""
    async def twin(self) -> GameState:
        return await run_device(_job_state_raw)


async def _run_actor_task(job: BehaviourJob, done: asyncio.Event,
                          max_steps: int, settle: float) -> None:
    """The actor supervisor (sibling of _run_behaviour_task): drive the twin->decide
    ->enact loop to its Outcome. Reuses the single behaviour slot so only one driver
    (behaviour OR actor) touches the game at a time. Every device touch inside
    run_actor is its own short run_device job; settles sleep on the loop."""
    global _behaviour
    try:
        outcome = await actor.run_actor(
            ServiceTwinSource(), ServiceEffector(),
            lambda twin: _coupler.decide(twin, SIMPLE_DEFAULT_HERO), _coupler.enact,
            max_steps=max_steps, settle=settle)
        job["state"] = "done" if outcome["ok"] else "failed"
        job["outcome"] = outcome
    except Exception as e:                          # a device/engine failure
        job["state"] = "failed"
        job["outcome"] = {"ok": False, "goal": "act", "tag": "",
                          "steps_done": 0, "reason": f"error: {e}"}
    finally:
        done.set()


def _start_actor(b: JSON) -> tuple[int, JSON]:
    """POST /act: start the twin actor loop as a supervisor Task (202 + a job id,
    or 409 if a behaviour/actor already runs — one driver per instance). Body:
    {max_steps?, settle?}. Status polls the shared /behaviour endpoint."""
    global _behaviour, _behaviour_task, _behaviour_done
    if _behaviour is not None and _behaviour["state"] == "running":
        return 409, {"error": "a behaviour is already running",
                     "job": _behaviour["id"], "name": _behaviour["name"]}
    # The actor takes the driver slot but leaves the persistent IntentBoard intact
    # (the per-instance toggles stay visible + settable; running:false while acting).
    max_steps = int(b.get("max_steps", actor.MAX_STEPS))
    settle = float(b.get("settle", 2.0))
    job_id = f"act-{int(time.time() * 1000)}"
    job: BehaviourJob = {"id": job_id, "name": "act", "state": "running", "outcome": None}
    done = asyncio.Event()
    _behaviour = job
    _behaviour_done = done
    _behaviour_task = asyncio.create_task(_run_actor_task(job, done, max_steps, settle))
    return 202, {"job": job_id, "name": "act", "state": "running"}


# ---- the routine driver (the run_routine loop over the coupler's rule list) ---
# The routine is NOT a Step-planner: it is core.engine.routine.run_routine driving
# the coupler's prioritized Rule list. We bind its three injected ports to THIS
# service — all device touches stay on the worker (capture/enact), like the
# behaviour/actor supervisors. run_flow reuses the SAME run_behaviour machinery the
# /behaviour saga uses (build the coupler planner, drive it to its Outcome).

async def _routine_run_flow(name: str, goal: str) -> bool:
    """Run a named sub-behaviour (pick_hero/share/go_lane/send_resource/...) to
    COMPLETION via the SAME machinery the /behaviour saga uses, returning success.
    Builds the coupler planner+guard, drives run_behaviour, and reports outcome.ok.
    A bad flow name / spec (ValueError) -> False (the routine treats it as a failed
    flow and re-tries next cycle per the once_key contract)."""
    try:
        planner, g, guard_fn = _make_planner(name, goal)
        sensor = ServiceSensor(behaviour.planner_regions(planner))
        outcome = await behaviour.run_behaviour(
            sensor, ServiceEffector(), planner, goal=g,
            guard_fn=guard_fn, wait_tags=_coupler.wait_tags)
        return outcome["ok"]
    except Exception as e:                          # a device/engine/spec failure
        print(f"!! [routine] flow {name}/{goal} failed: {e}", flush=True)
        return False


async def _routine_enact_react(twin: GameState, hero: str) -> None:
    """ONE reactive policy cycle for the given twin: coupler.decide(twin, hero) ->
    enact the top decision through the device (as /act does for one step). idle/alert/
    wait decisions are no-ops in coupler.enact (the routine just settles next cycle).
    `hero` threads the routine's configured hero so the react path uses ITS abilities
    (not the frog default)."""
    decisions = _coupler.decide(twin, hero)
    if decisions:
        await _coupler.enact(decisions[0], ServiceEffector())


async def _routine_settle(seconds: float) -> None:
    """The routine's settle port: asyncio.sleep on the EVENT LOOP (never the worker)
    — same discipline as ServiceEffector.wait, so a settle never holds the device."""
    await asyncio.sleep(seconds)


async def _run_routine_task(job: BehaviourJob, done: asyncio.Event,
                            spec: str, max_cycles: int,
                            rules: list[routine.Rule], hero: str,
                            board: routine.IntentBoard | None = None) -> None:
    """The routine supervisor (sibling of _run_behaviour_task/_run_actor_task): drive
    run_routine over the (already-resolved) rule list with the three ports bound to
    this service. Reuses the single behaviour slot (one driver per instance). Every
    device touch inside the injected callables is its own short run_device job;
    settles sleep on the loop. `board` (the simple routine's IntentBoard, else None)
    is threaded straight into run_routine so its toggle/status overlay is live."""
    global _behaviour
    label = job["name"]
    try:
        memory: routine.RoutineMemory = {}
        outcome = await routine.run_routine(
            lambda: run_device(_job_state_raw), _routine_run_flow,
            lambda twin: _routine_enact_react(twin, hero), rules, memory,
            settle=_routine_settle, max_cycles=max_cycles,
            board=board, wait_tags=_coupler.wait_tags)
        job["state"] = "done"
        job["outcome"] = {"ok": True, "goal": f"{label} {spec}", "tag": outcome.tag,
                          "steps_done": outcome.cycles,
                          "reason": f"{outcome.ended_reason}; fired {outcome.fired}"}
    except Exception as e:                          # a device/engine/spec failure
        job["state"] = "failed"
        job["outcome"] = {"ok": False, "goal": f"{label} {spec}", "tag": "",
                          "steps_done": 0, "reason": f"error: {e}"}
    finally:
        done.set()


def _launch_routine(label: str, spec: str, max_cycles: int,
                    rules: list[routine.Rule], hero: str,
                    board: routine.IntentBoard | None) -> tuple[int, JSON]:
    """Shared launcher for the routine + simple drivers: stamp the behaviour slot and
    spawn the supervisor Task. Caller has already resolved (rules, hero) + seeded the
    board, and checked the 409 (so the board is seeded before the slot is taken).
    `label` is the job name ("routine" | "simple") the /behaviour status reports."""
    global _behaviour, _behaviour_task, _behaviour_done
    job_id = f"{label}-{int(time.time() * 1000)}"
    job: BehaviourJob = {"id": job_id, "name": label, "state": "running", "outcome": None}
    done = asyncio.Event()
    _behaviour = job
    _behaviour_done = done
    _behaviour_task = asyncio.create_task(
        _run_routine_task(job, done, spec, max_cycles, rules, hero, board))
    return 202, {"job": job_id, "name": label, "state": "running"}


def _start_routine(b: JSON) -> tuple[int, JSON]:
    """Start the ROUTINE driver as a supervisor Task: the run_routine loop over the
    coupler's common rule list. 202 + a job id, or 409 if a driver already runs (one
    per instance). Body: {goal: "<hero> [lane]", max_cycles?}. Shares the behaviour
    slot + status endpoint. Reached from POST /behaviour {name:"routine", goal:...}."""
    if _behaviour is not None and _behaviour["state"] == "running":
        return 409, {"error": "a behaviour is already running",
                     "job": _behaviour["id"], "name": _behaviour["name"]}
    # The full routine does not drive the SIMPLE IntentBoard (it passes board=None
    # into its loop), and it must NOT destroy the persistent per-instance toggles —
    # leave _intent_board untouched (running:false for it on the GET).
    spec = str(b.get("goal", ""))
    max_cycles = int(b.get("max_cycles", routine.MAX_CYCLES))
    rules, hero = _coupler.routine_rules(spec)
    return _launch_routine("routine", spec, max_cycles, rules, hero, None)


def _start_simple(b: JSON) -> tuple[int, JSON]:
    """Start the SIMPLE routine driver: the run_routine loop over the coupler's SIMPLE
    rule list, with the PERSISTENT IntentBoard (the dashboard's live toggle + status).
    202 + a job id, or 409 if a driver already runs (one per instance). Body: {goal?
    (defaults to the SIMPLE hero), max_cycles?}. The board persists across runs (seeded
    eagerly at import, never nulled), so this REUSES it — resetting only STATUS/meta to
    a fresh baseline while PRESERVING each intent's enabled flag, so an operator's
    per-instance toggles survive every fire. Reached from POST /behaviour {name:"simple"}
    (or POST /simple)."""
    if _behaviour is not None and _behaviour["state"] == "running":
        return 409, {"error": "a behaviour is already running",
                     "job": _behaviour["id"], "name": _behaviour["name"]}
    spec = str(b.get("goal", "")) or _simple_hero   # the dashboard-selected per-instance hero
    max_cycles = int(b.get("max_cycles", routine.MAX_CYCLES))
    rules, hero = _coupler.simple_routine_rules(spec)
    # Reset STATUS/meta for the compiled rule names on the PERSISTENT board (drops
    # stale last_fired/count from a prior run) while keeping each intent's enabled
    # flag — NOT IntentBoard.seed(), which would force every enabled back to True and
    # clobber the operator's per-instance toggles. The same object drives the loop.
    _intent_board.reset_status([r.name for r in rules])
    return _launch_routine("simple", spec, max_cycles, rules, hero, _intent_board)


async def _behaviour_status(qs: dict[str, list[str]]) -> tuple[int, JSON]:
    """GET /behaviour: the current/last behaviour's status. ?wait=1 long-polls
    until the running behaviour finishes (capped well under the client's 90s
    timeout) before returning."""
    if _behaviour is None:
        return 404, {"error": "no behaviour has run"}
    if "wait" in qs and _behaviour["state"] == "running" and _behaviour_done is not None:
        # on timeout fall through: still running — return current state
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(_behaviour_done.wait(), timeout=BEHAVIOUR_WAIT_CAP)
    return 200, cast(JSON, dict(_behaviour))


BEHAVIOUR_WAIT_CAP = 60.0    # ?wait long-poll cap, well under sfctl's 90s timeout


# ---- the IntentBoard API (GET/POST /intents) --------------------------------
# Pure in-memory module state, read/written ON THE EVENT LOOP (never run_device):
# the board is not a device resource, so routing it through the single worker would
# needlessly serialize it behind capture/click jobs. The handlers are plain dict ops.

def _routine_running() -> bool:
    """Whether the simple routine driver is live now — derived from the shared
    behaviour slot (the SAME check used everywhere), not a separate flag."""
    return (_behaviour is not None and _behaviour["state"] == "running"
            and _behaviour["name"] == "simple")


def _intents_payload() -> JSON:
    """GET /intents body: the per-intent rows (name/enabled/status/last_fired/count/
    detail) in board order, plus `running`. The board is PERSISTENT (seeded eagerly,
    never nulled), so this ALWAYS returns the 3 SIMPLE intents — visible before/during/
    after any run. When no simple routine is live, status reads `pending` (the seeded
    not-running baseline) and `running` is false."""
    board = _intent_board
    rows: list[JSON] = []
    for name in board.enabled:
        m = board.meta.get(name, {"last_fired": None, "count": 0, "detail": ""})
        rows.append({"name": name, "enabled": board.enabled[name],
                     "status": board.status.get(name, "pending"),
                     "last_fired": m["last_fired"], "count": m["count"],
                     "detail": m["detail"]})
    return {"intents": rows, "running": _routine_running(),
            "hero": _simple_hero, "heroes": _coupler.pickable_heroes()}


def _hero_post(b: JSON) -> tuple[int, JSON]:
    """POST /hero {hero}: set the per-instance hero the SIMPLE routine picks.
    Validated against the coupler's pickable roster (400 on unknown). Persists; the
    NEXT 'start simple' uses it (a live routine keeps its hero until restarted)."""
    global _simple_hero
    hero = str(b.get("hero", ""))
    avail = _coupler.pickable_heroes()
    if hero not in avail:
        return 400, {"error": f"unknown hero {hero!r} (have: {avail})"}
    _simple_hero = hero
    return 200, {"ok": True, "hero": hero}


def _intents_get() -> tuple[int, JSON]:
    """GET /intents: the live IntentBoard view (200, always — an unstarted board is
    an empty intents list + running:false, never a 404, so the dashboard renders an
    empty panel cleanly)."""
    return 200, _intents_payload()


def _intents_post(b: JSON) -> tuple[int, JSON]:
    """POST /intents {name, enabled}: flip ONE intent's board.enabled — accepted
    ANYTIME (before, during, or after a run). The flag PERSISTS on the per-instance
    board: a live simple routine picks it up next cycle; otherwise it survives until
    one starts (and _start_simple preserves it across fires). 400 only if the name is
    unknown to the board (a typo can't silently create a phantom intent). `enabled` is
    coerced to a real bool (the daemon already parses the query-string 'false' -> False;
    here we accept a JSON bool)."""
    name = str(b.get("name", ""))
    if name not in _intent_board.enabled:
        return 400, {"error": f"unknown intent {name!r} "
                              f"(have: {sorted(_intent_board.enabled)})"}
    _intent_board.set_enabled(name, bool(b.get("enabled", True)))
    return 200, {"ok": True, "name": name, "enabled": _intent_board.enabled[name]}


def _eth0_ip() -> str:
    """The eth0 address peers reach us by — the netns eth0 (bare-metal br-sf,
    10.0.0.<octet>) OR the container eth0 (any docker subnet). We take the FIRST
    IPv4 on eth0 rather than pinning the 10.0.0.0/24 range, so the docker network
    can use a non-colliding subnet without breaking discovery. Falls back to
    localhost (no eth0 / debug)."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "eth0"],
                             capture_output=True, text=True).stdout
        m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "127.0.0.1"


# ---- minimal async HTTP/1.1 -------------------------------------------------
class HTTPError(Exception):
    """Map a handler outcome to an HTTP status with a JSON error body."""
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class Response:
    """A ready-to-write HTTP response: status, body bytes, content type."""
    __slots__ = ("body", "code", "ctype")

    def __init__(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.code = code
        self.body = body
        self.ctype = ctype


def _json_response(code: int, obj: JSON) -> Response:
    return Response(code, json.dumps(obj).encode())


_STATUS = {
    200: "OK", 202: "Accepted", 400: "Bad Request", 404: "Not Found",
    409: "Conflict", 500: "Internal Server Error",
}

_MAX_BODY = 1 << 20   # 1 MiB cap on a request body (all real requests are tiny JSON)


async def _read_request(reader: asyncio.StreamReader) -> tuple[str, str, dict[str, str], bytes] | None:
    """Read one HTTP request: returns (method, target, headers, body) or None on a
    clean EOF (client closed between requests). Headers are lower-cased keys."""
    request_line = await reader.readline()
    if not request_line:
        return None                      # clean close — no more requests
    try:
        method, target, _ = request_line.decode("latin-1").rstrip("\r\n").split(" ", 2)
    except ValueError:
        raise HTTPError(400, "malformed request line") from None
    headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        text = line.decode("latin-1").rstrip("\r\n")
        if ":" in text:
            k, v = text.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    try:
        n = int(headers.get("content-length", "0") or "0")
    except ValueError:
        raise HTTPError(400, "bad content-length") from None
    if n < 0 or n > _MAX_BODY:
        raise HTTPError(400, "content-length out of range")
    body = await reader.readexactly(n) if n else b""
    return method, target, headers, body


def _parse_body(body: bytes) -> JSON:
    if not body:
        return {}
    try:
        obj: object = json.loads(body)
    except json.JSONDecodeError:
        return {}
    return cast(JSON, obj) if isinstance(obj, dict) else {}


async def _dispatch(method: str, target: str, body: bytes) -> Response:
    """Route one request to its handler, awaiting device work on the worker
    thread. Status codes match the old server: 404 no route / anchor absent,
    400 missing field, 409 handler refusal (SystemExit), 500 other."""
    u = urlparse(target)
    path = u.path
    if method == "GET":
        qs = parse_qs(u.query, keep_blank_values=True)
        if path == "/health":
            return _json_response(200, await run_device(_job_health))
        if path == "/window":
            w = await run_device(_job_window)
            if w is None:
                return _json_response(404, {"error": "no WC3 window"})
            return _json_response(200, w)
        if path == "/phase":
            code, payload = await run_device(lambda: _job_phase(qs))
            return _json_response(code, payload)
        if path == "/situation":
            code, payload = await run_device(_job_situation)
            return _json_response(code, payload)
        if path == "/see":
            query = qs["query"][0] if "query" in qs else None
            code, payload = await run_device(lambda: _job_see(query))
            return _json_response(code, payload)
        if path == "/state":
            # the MAINTAINED twin (current snapshot + recent events); ?fresh=1
            # forces a fresh capture+read (debug). Falls back to a fresh read
            # before the first maintainer tick.
            if "fresh" not in qs and _twin_current is not None:
                return _json_response(200, _twin_payload())
            code, payload = await run_device(_job_state)
            return _json_response(code, payload)
        if path == "/decide":
            # read the maintained twin (fall back to fresh) -> coupler.decide.
            if _twin_current is not None:
                st = _twin_current
                return _json_response(200, {"state": cast(JSON, st),
                                            "decisions": cast(JSON, _coupler.decide(
                                                st, SIMPLE_DEFAULT_HERO))})
            code, payload = await run_device(_job_decide)
            return _json_response(code, payload)
        if path == "/behaviour":
            code, payload = await _behaviour_status(qs)
            return _json_response(code, payload)
        if path == "/intents":
            # the IntentBoard view — pure module state, read ON THE LOOP (not the
            # worker): the board is not a device resource.
            code, payload = _intents_get()
            return _json_response(code, payload)
        if path == "/shot":
            out = qs.get("path", [control.scratch(f"{NAME}.png")])[0]
            png = await run_device(lambda: _job_shot(out))
            return Response(200, png, ctype="image/png")
        if path == "/grid":
            out = qs.get("path", [control.scratch(f"{NAME}-grid.png")])[0]
            x0, y0 = _qint(qs, "x0"), _qint(qs, "y0")
            x1, y1, step = _qint(qs, "x1"), _qint(qs, "y1"), _qint(qs, "step")
            png = await run_device(lambda: _job_grid(out, x0, y0, x1, y1, step))
            return Response(200, png, ctype="image/png")
        if path == "/brightness":
            region = (_qfloat(qs, "x0"), _qfloat(qs, "y0"),
                      _qfloat(qs, "x1"), _qfloat(qs, "y1"))
            return _json_response(200, await run_device(lambda: _job_brightness(region)))
        return _json_response(404, {"error": f"no route {path}"})

    if method == "POST":
        b = _parse_body(body)
        try:
            if path == "/move":
                nx, ny = float(b["nx"]), float(b["ny"])
                return _json_response(200, await run_device(lambda: _job_move(nx, ny)))
            if path == "/click":
                nx, ny = float(b["nx"]), float(b["ny"])
                return _json_response(200, await run_device(lambda: _job_click(nx, ny)))
            if path == "/rclick":
                nx, ny = float(b["nx"]), float(b["ny"])
                return _json_response(200, await run_device(lambda: _job_rclick(nx, ny)))
            if path == "/key":
                k = str(b["k"])
                return _json_response(200, await run_device(lambda: _job_key(k)))
            if path == "/cell":
                # trigger a command-card cell off the maintained twin (click its
                # fixed HUD coord, or press its hotkey when via=="key" + known).
                col, row = int(b["col"]), int(b["row"])
                via = str(b.get("via", "click"))
                code, payload = await run_device(lambda: _job_cell(col, row, via))
                return _json_response(code, payload)
            if path == "/behaviour":
                # runs on the event loop (creates the supervisor Task), NOT the
                # worker — starting a behaviour must not block the device thread.
                code, payload = _start_behaviour(b)
                return _json_response(code, payload)
            if path == "/act":
                # the twin actor loop (decide->enact); shares the behaviour slot +
                # status endpoint. On the event loop, like /behaviour.
                code, payload = _start_actor(b)
                return _json_response(code, payload)
            if path == "/simple":
                # fire the SIMPLE routine (sugar for POST /behaviour {name:"simple"}).
                # On the event loop (creates the Task + seeds the board), not the worker.
                code, payload = _start_simple(b)
                return _json_response(code, payload)
            if path == "/intents":
                # flip one intent's board.enabled — pure module state, ON THE LOOP.
                code, payload = _intents_post(b)
                return _json_response(code, payload)
            if path == "/hero":
                # set the per-instance simple hero — pure module state, ON THE LOOP.
                code, payload = _hero_post(b)
                return _json_response(code, payload)
            if path == "/record":
                return _json_response(200, await run_device(lambda: _record(b)))
            if path == "/res":
                w, h = str(b["res"]).split("x")
                wi, hi = int(w), int(h)
                return _json_response(200, await run_device(lambda: _job_res(wi, hi)))
            return _json_response(404, {"error": f"no route {path}"})
        except SystemExit as e:        # handler refusals (e.g. wrong mode) -> 409
            return _json_response(409, {"error": str(e)})
        except KeyError as e:
            return _json_response(400, {"error": f"missing field {e}"})
        except (ValueError, TypeError) as e:   # bad field value (x="foo", res="640")
            return _json_response(400, {"error": str(e)})

    return _json_response(404, {"error": f"no route {path}"})


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """One client connection: serve requests on it until close/keep-alive ends.
    Never blocks the loop — all device work is awaited on the worker thread."""
    try:
        while True:
            try:
                parsed = await _read_request(reader)
            except HTTPError as e:
                await _write_response(writer, _error_response(e), close=True)
                return
            except (asyncio.IncompleteReadError, ConnectionError):
                return
            if parsed is None:
                return
            method, target, headers, body = parsed
            keep_alive = headers.get("connection", "").lower() != "close"
            try:
                resp = await _dispatch(method, target, body)
            except Exception as e:                 # any other failure -> 500
                resp = _json_response(500, {"error": str(e)})
            try:
                await _write_response(writer, resp, close=not keep_alive)
            except ConnectionError:
                return
            if not keep_alive:
                return
    finally:
        writer.close()


def _error_response(e: HTTPError) -> Response:
    return _json_response(e.code, {"error": e.message})


async def _write_response(writer: asyncio.StreamWriter, resp: Response, close: bool) -> None:
    reason = _STATUS.get(resp.code, "OK")
    head = [
        f"HTTP/1.1 {resp.code} {reason}",
        f"Content-Type: {resp.ctype}",
        f"Content-Length: {len(resp.body)}",
        f"Connection: {'close' if close else 'keep-alive'}",
    ]
    writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + resp.body)
    await writer.drain()


async def _serve() -> None:
    load_state()
    if os.environ.get("MODE") != "gpu":
        sys.exit(f"!! service needs gpu mode (got {os.environ.get('MODE')})")
    # Build every device-owned resource (anchors, i3ipc, Xlib) ON the worker
    # thread, up front, so they are only ever created and used there.
    await prime(_job_init)
    port = int(os.environ.get("SVC_PORT", "8080"))
    ip = _eth0_ip()
    url = f"http://{ip}:{port}"
    url_dir = os.environ.get("SF_URL_DIR", os.environ["XDG_RUNTIME_DIR"])
    url_file = os.path.join(url_dir, f"sf-{NAME}.url")
    with open(url_file, "w") as fh:
        fh.write(url)
    app = os.environ.get("SF_APP", "wc3")
    print(f">> [service] {NAME} up on {url} (app={app}) -> {url_file}", flush=True)
    server = await asyncio.start_server(_handle, "0.0.0.0", port)
    global _twin_task
    _twin_task = asyncio.create_task(_twin_loop())   # the background twin maintainer
    try:
        async with server:
            await server.serve_forever()
    finally:
        _twin_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _twin_task
        with contextlib.suppress(OSError):
            os.remove(url_file)


def main() -> None:
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve())


if __name__ == "__main__":
    main()
