#!/usr/bin/env python3
"""sfctl.py — thin client for the per-instance control service (service.py).

The CLI surface (`sf shot|click|key|phase|...`) is just an HTTP call to the
instance's service, so it starts fast (urllib only — no cv2/i3ipc). The service
URL is read from $XDG_RUNTIME_DIR/sf-<name>.url (written by the service; a
filesystem path, host-readable even though the service runs in the netns).
Override with SVC_URL.

Coordinates are NORMALIZED [0,1] everywhere above the metal (the single denorm
seam is the service's _job_click/_job_move). So `move`/`click` take normalized
floats and POST {nx,ny}; `phase --anchor`/`--actions`/`situation` report nx,ny.

Output formats are stable so callers can parse `phase` the same way:
  phase            -> "<phase> <score>"
  phase --anchor N -> "<nx> <ny>"   (normalized; exit 2 if absent)
  phase --json     -> the JSON
  phase --actions  -> phase + the clickable buttons (normalized targets)

Usage (via `sf <cmd> <name> ...`):
  shot [out.png] | move NX NY | click NX NY | key K | phase [flags] |
  actions [--watch] | res WxH | health | ls |
  record {start <file>|stop} | replay <file> [--sync]

record/replay: the service taps every input it executes into a JSONL macro
(coords NORMALIZED to the screen, the phase-before, the inter-step delay). Input
is already normalized, so replay passes the stored nx,ny STRAIGHT to /click — no
client-side denorm (the service's single seam denorms against the live screen),
so it survives a res change for free. --sync waits for each step's recorded phase
before sending (vs raw dt timing). Recording is server-side (catches every input
regardless of source); replay is client-side (just an orchestrated reader).
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.client import HTTPResponse
from typing import Any, cast

NAME = os.environ.get("SF_NAME", "sf")
STATE_DIR = os.environ.get("SF_STATE_DIR", os.path.expanduser("~/.local/state/sentinelflow"))
XDG = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
# Where the sf-<name>.url discovery files live. Defaults to XDG_RUNTIME_DIR (the
# single-host model: every service + the daemon share one runtime dir). Override
# with SF_URL_DIR to point at a SHARED dir so a daemon can discover instances
# that run in OTHER containers/hosts (each mounts the same dir) — the URL files
# carry the reachable IP, so cross-container fan-out just works.
URL_DIR = os.environ.get("SF_URL_DIR", XDG)

# Parsed JSON object from a service response.
JSON = dict[str, Any]


def _resolve_url(name: str) -> str:
    """The service base URL for `name`: SVC_URL override, else the URL file the
    service wrote to $XDG_RUNTIME_DIR/sf-<name>.url. Raises FileNotFoundError
    when the URL file is absent (service not yet up); callers that need a hard
    exit (CLI) should catch it and sys.exit; the orchestrator's tag_of() catches
    it as an ordinary Exception and retries until the boot gate passes."""
    if os.environ.get("SVC_URL"):
        return os.environ["SVC_URL"].rstrip("/")
    f = os.path.join(URL_DIR, f"sf-{name}.url")
    if not os.path.exists(f):
        raise FileNotFoundError(f"!! no service for {name} at {f} (is it up? launch.sh starts it)")
    return open(f).read().strip().rstrip("/")


class InstanceClient:
    """The HTTP half of sfctl, one per instance. Factored out so the cross-
    instance orchestrator (Phase B) can drive N services with the same client.
    The module-level base_url/req/get_json/post below are thin wrappers over an
    InstanceClient(NAME), so the CLI stays byte-for-byte identical.

    URL resolution is LAZY (on first req()): constructing InstanceClient(name)
    succeeds even before the service is up; the URL file is read on the first
    actual HTTP call. This lets the orchestrator call make_client() immediately
    after sf_up() and then poll via wait_tag() — which catches FileNotFoundError
    as an ordinary Exception and retries until the boot gate passes."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._base: str | None = None    # resolved lazily on first req()

    def base_url(self) -> str:
        if self._base is None:
            self._base = _resolve_url(self.name)
        return self._base

    def req(self, method: str, path: str, body: JSON | None = None,
            timeout: float = 90) -> HTTPResponse:
        url = self.base_url() + path
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(url, data=data, method=method,
                                   headers={"Content-Type": "application/json"} if data else {})
        return cast(HTTPResponse, urllib.request.urlopen(r, timeout=timeout))

    def get_json(self, path: str, timeout: float = 90) -> JSON:
        return cast(JSON, json.loads(self.req("GET", path, timeout=timeout).read()))

    def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
        return cast(JSON, json.loads(self.req("POST", path, body, timeout=timeout).read()))


def base_url() -> str:
    try:
        return _resolve_url(NAME)
    except FileNotFoundError as e:
        sys.exit(str(e))


def req(method: str, path: str, body: JSON | None = None,
        timeout: float = 90) -> HTTPResponse:
    return InstanceClient(NAME).req(method, path, body, timeout)


def get_json(path: str, timeout: float = 90) -> JSON:
    return cast(JSON, json.loads(req("GET", path, timeout=timeout).read()))


def post(path: str, body: JSON, timeout: float = 90) -> JSON:
    return cast(JSON, json.loads(req("POST", path, body, timeout=timeout).read()))


def cmd_shot(args: list[str]) -> None:
    out = args[0] if args else f"/tmp/{NAME}.png"
    data = req("GET", "/shot").read()
    with open(out, "wb") as fh:
        fh.write(data)
    print(out)


def cmd_grid(args: list[str]) -> None:
    """Capture + a labeled NATIVE-px grid overlay (server-side cv2), saved as PNG —
    fast visual locate: read a box centre off the labels, divide by the frame dims
    for normalized coords. Usage: sf grid <name> [x0 y0 x1 y1] [step] [--out FILE].
    Default = whole frame coarse; pass a box to zoom + auto-fine-step. Fire several
    in parallel with distinct --out and Read them in one message."""
    out = f"/tmp/{NAME}-grid.png"
    rest = list(args)
    if "--out" in rest:
        i = rest.index("--out")
        out = rest[i + 1]
        del rest[i:i + 2]
    q = "&".join(f"{k}={int(v)}" for k, v in zip(("x0", "y0", "x1", "y1", "step"), rest, strict=False))
    data = req("GET", "/grid" + (f"?{q}" if q else "")).read()
    with open(out, "wb") as fh:
        fh.write(data)
    print(out)


def cmd_hover(args: list[str]) -> None:
    """Move the pointer (NO click) so a hover tooltip appears, settle, then return a
    labeled-grid PNG of a region (default whole frame) — fast tooltip reading for a
    hover-heavy map. Usage: sf hover <name> nx ny [x0 y0 x1 y1] [step] [--out f].
    HOVER_SETTLE env tunes the dwell (default 0.9s)."""
    if len(args) < 2:
        sys.exit("usage: sf hover <name> nx ny [x0 y0 x1 y1] [step] [--out f]")
    post("/move", {"nx": float(args[0]), "ny": float(args[1])})
    time.sleep(float(os.environ.get("HOVER_SETTLE", "0.9")))
    cmd_grid(args[2:])          # the region/step/--out pass straight to the grid endpoint


def cmd_discover(args: list[str]) -> None:
    """Discovery scan: hover each point (NO click) and capture its tooltip box, so the
    INTENT of each button is read before clicking. Usage:
      sf discover <name> nx1 ny1 [nx2 ny2 ...]
    Saves /tmp/<name>-tip<i>.png per point (read them together — the 'parallel'
    read). Tooltip region defaults to the in-game command-tooltip box (native
    "398 260 640 342"); SF_TIP_REGION="x0 y0 x1 y1" overrides; HOVER_SETTLE tunes the
    dwell (default 0.9s)."""
    nums = [a for a in args if not a.startswith("--")]
    if len(nums) < 2 or len(nums) % 2:
        sys.exit("usage: sf discover <name> nx1 ny1 [nx2 ny2 ...]")
    region = os.environ.get("SF_TIP_REGION", "398 260 640 342").split()
    q = "&".join(f"{k}={int(float(v))}" for k, v in zip(("x0", "y0", "x1", "y1"), region, strict=False))
    settle = float(os.environ.get("HOVER_SETTLE", "0.9"))
    for i in range(0, len(nums), 2):
        post("/move", {"nx": float(nums[i]), "ny": float(nums[i + 1])})
        time.sleep(settle)
        data = req("GET", f"/grid?{q}").read()
        out = f"/tmp/{NAME}-tip{i // 2 + 1}.png"
        with open(out, "wb") as fh:
            fh.write(data)
        print(out)


# The fixed command-card grid (4 cols x 3 rows), NORMALIZED. MIRRORS
# apps/wc3/heroes.CARD_COL_X / CARD_ROW_Y (core/ must not import apps/, so the
# calibration tool keeps its own copy — keep these two in sync). Used only as a
# FALLBACK when /state carries no card cells (e.g. no hero selected yet); when it
# does, the live cell nx/ny win.
_CARD_COL_X: tuple[float, ...] = (0.775, 0.833, 0.891, 0.949)
_CARD_ROW_Y: tuple[float, ...] = (0.788, 0.865, 0.942)


def _card_cells() -> dict[tuple[int, int], tuple[float, float]]:
    """The 12 command-card cell coords (col,row)->(nx,ny): the live twin's cells
    (GET /state) when present, else the fixed-grid fallback above."""
    cells: dict[tuple[int, int], tuple[float, float]] = {}
    try:
        s = get_json("/state")
        for c in cast("list[JSON]", s.get("card", [])):
            cells[(int(c["col"]), int(c["row"]))] = (float(c["nx"]), float(c["ny"]))
    except Exception:
        pass
    if len(cells) == 12:
        return cells
    return {(col, row): (_CARD_COL_X[col - 1], _CARD_ROW_Y[row - 1])
            for col in range(1, 5) for row in range(1, 4)}


def cmd_discover_card(args: list[str]) -> None:
    """Calibration sweep: hover EACH of the 12 command-card cells (NO click) and save
    its tooltip crop — the raw INPUT an off-process agent/vision reads to INFER the
    ability name/hotkey/targeted for the cell (the data heroes.AbilitySpec needs);
    `col,row` here is the sweep INDEX, not a discovered fact. Usage:
      sf discover-card <name>
    Saves /tmp/<name>-cardtip-<col><row>.png per cell and prints a manifest line
    `col,row -> file` each. Reuses the hover+grid tooltip machinery (no VLM call —
    the read is done off-process at calibration time). For the HERO-ABILITIES LEARN
    menu (select hero, press `o`) the skill tooltips render TALLER than the in-game
    command box — sweep with SF_TIP_REGION="330 150 640 345" to catch the name+hotkey
    (the default region clips them). Tooltip region defaults to the
    in-game command-tooltip box (native "398 260 640 342"); SF_TIP_REGION overrides;
    HOVER_SETTLE tunes the dwell (default 0.9s)."""
    region = os.environ.get("SF_TIP_REGION", "398 260 640 342").split()
    q = "&".join(f"{k}={int(float(v))}" for k, v in zip(("x0", "y0", "x1", "y1"), region, strict=False))
    settle = float(os.environ.get("HOVER_SETTLE", "0.9"))
    cells = _card_cells()
    for row in range(1, 4):
        for col in range(1, 5):
            nx, ny = cells[(col, row)]
            post("/move", {"nx": nx, "ny": ny})
            time.sleep(settle)
            data = req("GET", f"/grid?{q}").read()
            out = f"/tmp/{NAME}-cardtip-{col}{row}.png"
            with open(out, "wb") as fh:
                fh.write(data)
            print(f"{col},{row} -> {out}")


def cmd_phase(args: list[str]) -> None:
    if "--anchor" in args:
        name = args[args.index("--anchor") + 1]
        try:
            d = get_json(f"/phase?anchor={name}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                print(f"!! anchor {name} not present", file=sys.stderr)
                sys.exit(2)
            raise
        print(f"{d['nx']} {d['ny']}")
    elif "--json" in args:
        print(json.dumps(get_json("/phase?json")))
    elif "--actions" in args:
        d = get_json("/phase?actions")
        acts = cast("list[JSON]", d.get("actions", []))
        print(f"phase: {d['phase']} ({d['score']:.2f})  —  {len(acts)} action(s):")
        for a in acts:
            print(f"  {a['name']:<24} click {a['nx']:.3f} {a['ny']:.3f}  ({a['score']:.2f})")
    else:
        d = get_json("/phase")
        print(f"{d['phase']} {d['score']:.4f}")


def cmd_actions(args: list[str]) -> None:
    if args[:1] != ["--watch"]:
        cmd_phase(["--actions"])
        return
    while True:
        print("\033[H\033[2J", end="")
        print(f"[{NAME}] {time.strftime('%T')}")
        try:
            cmd_phase(["--actions"])
        except Exception as e:
            print(f"(error: {e})")
        time.sleep(float(os.environ.get("ACTIONS_INTERVAL", "2")))


def cmd_situation(args: list[str]) -> None:
    """The unified Option view ("Gibson affordances"): WHAT YOU CAN DO and WHAT YOU
    CANNOT (and why), partitioned into a CAN block then a CANNOT block. `sf options`
    is a thin alias for the same GET /situation + formatter. --json prints the raw
    Situation (incl. options[] with available/reason; affordances[] still present).

    Falls back to s["affordances"] when options is absent/empty (an older service
    or a state-less menu frame) so output is exactly as today in that case."""
    s = get_json("/situation")
    if "--json" in args:
        print(json.dumps(s))
        return
    opts = cast("list[JSON]", s.get("options") or [])
    if not opts:                       # older service / menu frame -> the affordance view
        opts = [{**a, "available": True, "reason": ""}
                for a in cast("list[JSON]", s.get("affordances", []))]
    can = [o for o in opts if o.get("available")]
    cannot = [o for o in opts if not o.get("available")]
    print(f"tag: {s['tag']} ({s['score']:.2f})  —  {len(can)} can, {len(cannot)} cannot:")
    print("CAN:")
    for o in can:
        print(f"  {o['intent']:<18} {o['kind']:<6} {_target(o)}  ({o['score']:.2f})")
    if cannot:
        print("CANNOT:")
        for o in cannot:
            reason = o.get("reason") or "unavailable"
            print(f"  {o['intent']:<18} {o['kind']:<6} CANT ({reason})  "
                  f"{_target(o)}  ({o['score']:.2f})")


def cmd_see(args: list[str]) -> None:
    """The SEE harness: discovered Observations (multi-scale template match over the
    app's sprites). Usage: sf see <name> [label] [--json]. With a label, narrows to
    that one sprite; without, reports every sprite found. Prints "label nx ny score"
    per hit (camera-independent world locate — what a fixed blind coord cannot do)."""
    label = next((a for a in args if not a.startswith("--")), None)
    q = f"?query={label}" if label else ""   # sprite labels are simple ascii filenames
    d = get_json("/see" + q)
    if "--json" in args:
        print(json.dumps(d))
        return
    obs = cast("list[JSON]", d.get("observations", []))
    print(f"see: {len(obs)} observation(s)" + (f" for {label!r}" if label else "") + ":")
    for o in obs:
        print(f"  {o['label']:<22} {o['nx']:.3f} {o['ny']:.3f}  ({o['score']:.2f})")


def cmd_state(args: list[str]) -> None:
    """The GameState twin: GET /state, pretty-print the cheap-CV view — the phase
    tag, a selection line, and the 12 command-card cells as a compact 3x4 grid of
    brightness with an occupied/ready marker (. empty, o occupied, R ready).
    Also prints a short "events: ..." line of recent cross-frame events when the
    maintained twin reports them. --json prints the raw twin (GameState + events).
    Usage: sf state <name> [--json]."""
    s = get_json("/state")
    if "--json" in args:
        print(json.dumps(s))
        return
    sel = cast(JSON, s["selection"])
    print(f"tag: {s['tag']}")
    print(f"sel: {'yes' if sel['present'] else 'no'}  "
          f"hero={sel['is_hero']} name={sel['name']} "
          f"hp={sel['hp_frac']} mana={sel['mana_frac']}")
    events = cast("list[JSON]", s.get("events", []))
    if events:
        print("events: " + "; ".join(f"{e['kind']}({e['detail']})" for e in events[-5:]))
    lobby = s.get("lobby")
    if lobby is not None:
        lob = cast(JSON, lobby)
        print(f"map: {lob['map']}")
        slots = cast("list[JSON]", lob["slots"])
        print(f"lobby ({len(slots)} slots — row kind race self):")
        for sl in slots:
            self_mark = " *self" if sl["is_self"] else ""
            race = sl["race"] if sl["race"] is not None else "-"
            print(f"  {int(sl['row'])}  {sl['kind']!s:<8} {race!s:<9}{self_mark}")
        return
    minimap = s.get("minimap")
    if minimap is not None:
        mm = cast(JSON, minimap)
        cam = mm["camera"]
        cam_s = (f"({float(cast('list[float]', cam)[0]):.2f},"
                 f"{float(cast('list[float]', cam)[1]):.2f})"
                 if cam is not None else "none")
        print(f"minimap: enemy={float(mm['enemy_strength']):.3f} "
              f"own={float(mm['own_strength']):.3f} camera={cam_s} "
              f"near_base={mm['enemy_near_base']}")
    card = cast("list[JSON]", s["card"])
    by_cell = {(int(c["col"]), int(c["row"])): c for c in card}
    print("card (3 rows x 4 cols — brightness, mark . empty / o occ / R ready):")
    for row in range(1, 4):
        cells: list[str] = []
        for col in range(1, 5):
            c = by_cell.get((col, row))
            if c is None:
                cells.append("    --   ")
                continue
            mark = "R" if c["ready"] else ("o" if c["occupied"] else ".")
            cells.append(f"{float(c['brightness']):6.1f}{mark}")
        print("  " + " ".join(cells))


def cmd_decide(args: list[str]) -> None:
    """The situation->decision layer: GET /decide, print a one-line situation
    summary (tag; selection hero/hp/mana) then each recommended decision as
    "<action> <ability?> — <reason>". --json prints the raw {state, decisions}.
    Usage: sf decide <name> [--json]. Mirrors cmd_state's style."""
    d = get_json("/decide")
    if "--json" in args:
        print(json.dumps(d))
        return
    st = cast(JSON, d["state"])
    sel = cast(JSON, st["selection"])
    print(f"tag: {st['tag']}  "
          f"sel={'yes' if sel['present'] else 'no'} hero={sel['is_hero']} "
          f"hp={sel['hp_frac']} mana={sel['mana_frac']}")
    decisions = cast("list[JSON]", d["decisions"])
    for dec in decisions:
        ability = f" {dec['ability']}" if dec["ability"] else ""
        print(f"  {dec['action']}{ability} — {dec['reason']}")


def _target(o: JSON) -> str:
    """Render an option's act target: a key send, else a click coord."""
    return f"key {o['key']}" if o["kind"] == "key" else f"click {o['nx']:.3f} {o['ny']:.3f}"


def cmd_behaviour(args: list[str]) -> None:
    """Start a named behaviour on the service and poll to completion.

    POST /behaviour {name, goal?} -> 202 + a job id (or 409 if one already runs);
    then GET /behaviour?wait=1 long-polls each cycle until the job leaves
    "running", printing the final outcome. Exit code reflects outcome["ok"].
    A 2nd arg is forwarded as the behaviour's `goal` for ANY behaviour (the goal's
    meaning is per-behaviour: drive's target tag, upskill/go_lane's hero/lane,
    routine's "<hero> [lane]", ...).
    Usage: sf behaviour <name> {drive|host|join|share|upskill|go_lane|routine} [goal]."""
    if not args:
        sys.exit("usage: sf behaviour <name> "
                 "{drive|host|join|share|upskill|go_lane|routine} [goal]")
    name = args[0]
    body: JSON = {"name": name}
    if len(args) > 1:
        # JOIN the trailing args into one goal (not just args[1]) so multi-token
        # specs reach the service intact: `behaviour routine frog 2` -> "frog 2"
        # (the lane survives), `go_lane mid 2`, etc. — matches cmd_pick_hero.
        body["goal"] = " ".join(args[1:])
    _await_outcome(name, _start_behaviour(name, body))


def cmd_act(args: list[str]) -> None:
    """Start the twin actor loop (decide->enact) and poll to completion.

    POST /act {max_steps?, settle?} -> 202 + a job id (or 409 if a behaviour/actor
    already runs); status polls the shared /behaviour endpoint. The actor reads the
    twin each cycle, asks the policy, and enacts the top decision until the game
    leaves in_game or the cap is hit. Usage: sf ctl <name> act [max_steps] [settle]."""
    body: JSON = {}
    if args:
        body["max_steps"] = int(args[0])
    if len(args) > 1:
        body["settle"] = float(args[1])
    try:
        started = post("/act", body)
    except urllib.error.HTTPError as e:
        if e.code == 409:
            sys.exit(f"!! a behaviour is already running ({e.read().decode()})")
        raise
    _await_outcome("act", started)


def _start_behaviour(name: str, body: JSON) -> JSON:
    """POST /behaviour, mapping the 409 (one already running) / 400 (bad) to a CLI
    exit. Shared by cmd_behaviour and the resource-send verbs."""
    try:
        return post("/behaviour", body)
    except urllib.error.HTTPError as e:
        if e.code == 409:
            sys.exit(f"!! a behaviour is already running ({e.read().decode()})")
        if e.code == 400:
            sys.exit(f"!! bad behaviour: {e.read().decode()}")
        raise


def _await_outcome(name: str, started: JSON) -> None:
    """Long-poll GET /behaviour?wait=1 to completion, print the outcome, exit by ok."""
    print(f">> [{NAME}] behaviour {name} started (job {started.get('job')})", file=sys.stderr)
    while True:
        st = get_json("/behaviour?wait=1")
        if st.get("state") != "running":
            break
    outcome = cast("JSON | None", st.get("outcome"))
    if outcome is None:
        sys.exit(f"!! behaviour {name} ended without an outcome ({st.get('state')})")
    print(f"{'reached' if outcome['ok'] else 'failed'} {outcome.get('goal') or name}: "
          f"tag={outcome['tag']} steps={outcome['steps_done']} ({outcome['reason']})")
    sys.exit(0 if outcome["ok"] else 1)


def cmd_pick_hero(args: list[str]) -> None:
    """In-game hero pick: `sf pick-hero <name> <hero>` (registry key like frog/clawed/
    muradin) or `sf pick-hero <name> <barracks_nx> <barracks_ny> <col> <row>` (raw).
    Selects the typed barracks then clicks the hero's card cell. Drives the pick_hero
    behaviour and polls to completion."""
    if not args:
        sys.exit("usage: sf pick-hero <name> <hero> | <barracks_nx> <barracks_ny> <col> <row>")
    body: JSON = {"name": "pick_hero", "goal": " ".join(args)}
    _await_outcome("pick_hero", _start_behaviour("pick_hero", body))


def cmd_send(kind: str, args: list[str]) -> None:
    """In-game resource transfer to an ally row: `sf send-gold|send-lumber <name>
    <row> <clicks>`. row is 1-based (top to bottom in the F11 Alliances panel);
    clicks = box-click count (each QUEUES +100, auto-capped to what you hold) then
    Accept commits. Drives the send_resource behaviour and polls to completion."""
    if len(args) < 2:
        sys.exit(f"usage: sf send-{kind} <name> <row> <clicks>")
    body: JSON = {"name": "send_resource", "goal": f"{kind} {int(args[0])} {int(args[1])}"}
    _await_outcome("send_resource", _start_behaviour("send_resource", body))


def cmd_record(args: list[str]) -> None:
    action = args[0] if args else ""
    if action == "start":
        if len(args) < 2:
            sys.exit("usage: sf record <name> start <file>")
        # abspath here: the service shares our filesystem but not our cwd.
        print(json.dumps(post("/record", {"action": "start", "file": os.path.abspath(args[1])})))
    elif action == "stop":
        print(json.dumps(post("/record", {"action": "stop"})))
    else:
        sys.exit("usage: sf record <name> {start <file>|stop}")


def _wait_phase(target: str, timeout: float = 30.0, interval: float = 1.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if get_json("/phase")["phase"] == target:
            return True
        time.sleep(interval)
    return False


def cmd_replay(args: list[str]) -> None:
    sync = "--sync" in args
    rest = [a for a in args if not a.startswith("--")]
    if not rest:
        sys.exit("usage: sf replay <name> <file> [--sync]")
    path = rest[0]
    with open(path) as fh:
        steps = [cast(JSON, json.loads(ln)) for ln in fh if ln.strip()]
    for i, s in enumerate(steps):
        time.sleep(s["dt"])
        if sync and s.get("phase") not in (None, "unknown") and not _wait_phase(s["phase"]):
            print(f"!! step {i + 1}: timeout waiting for phase {s['phase']}, sending anyway",
                  file=sys.stderr)
        cmd = s["cmd"]
        if cmd == "key":
            post("/key", {"k": s["k"]})
        else:
            # coords are stored NORMALIZED; pass straight through — the service's
            # single denorm seam recovers pixels against the live screen.
            post("/" + cmd, {"nx": s["nx"], "ny": s["ny"]})
        print(f"  [{i + 1}/{len(steps)}] {cmd} (phase={s.get('phase', '-')})", file=sys.stderr)
    print(f">> replayed {len(steps)} step(s) from {path}")


def cmd_cell(args: list[str]) -> None:
    """`cell <col> <row> [--key]` -> POST /cell: trigger a command-card cell off the
    maintained twin. Default via="click" (the cell's fixed HUD coord); --key uses
    its hotkey (falling back to click when the hotkey is not yet discovered)."""
    pos = [a for a in args if a != "--key"]
    if len(pos) < 2:
        sys.exit("usage: sf cell <name> <col> <row> [--key]")
    via = "key" if "--key" in args else "click"
    print(post("/cell", {"col": int(pos[0]), "row": int(pos[1]), "via": via}))


def cmd_cast(args: list[str]) -> None:
    """In-game cast-when-ready: `sf cast <name> <hero> <ability> [count|forever]`.
    `count` may be a number, or 0 / "forever" / "loop" to MAINTAIN THE CYCLE
    indefinitely (cast each time the cooldown is done, until the game ends). Drives
    the SERVER-SIDE `cast` behaviour (apps/wc3/flows.CastPlanner) and polls to
    completion — matching pick_hero/send_resource/share. The WC3 ability POLICY
    lives in the coupler: the planner declares the cooldown brightness region, the
    service samples it into Situation["state"], and the planner activates the icon
    + clicks the target when it reads above ready_threshold (else waits, re-polls).
    A forever cast keeps running server-side even if this client is detached.
    Env overrides (read in the flow): CAST_TARGET="nx ny", CAST_SETTLE, CAST_WAIT."""
    if len(args) < 2:
        sys.exit("usage: sf cast <name> <hero> <ability> [count|forever]")
    body: JSON = {"name": "cast", "goal": " ".join(args)}
    _await_outcome("cast", _start_behaviour("cast", body))


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        sys.exit("usage: sfctl.py {shot|grid|move|click|key|cell|phase|situation|options|see|state|behaviour|send-gold|send-lumber|actions|res|health|ls|record|replay} ...")
    cmd, rest = argv[1], argv[2:]
    if cmd == "shot":
        cmd_shot(rest)
    elif cmd == "grid":
        cmd_grid(rest)
    elif cmd == "hover":
        cmd_hover(rest)
    elif cmd == "discover":
        cmd_discover(rest)
    elif cmd == "discover-card":
        cmd_discover_card(rest)
    elif cmd == "move":
        post("/move", {"nx": float(rest[0]), "ny": float(rest[1])})
    elif cmd == "click":
        post("/click", {"nx": float(rest[0]), "ny": float(rest[1])})
    elif cmd == "rclick":
        post("/rclick", {"nx": float(rest[0]), "ny": float(rest[1])})
    elif cmd == "key":
        post("/key", {"k": rest[0]})
    elif cmd == "res":
        print(post("/res", {"res": rest[0]}))
    elif cmd == "phase":
        cmd_phase(rest)
    elif cmd in ("situation", "options"):
        cmd_situation(rest)
    elif cmd == "see":
        cmd_see(rest)
    elif cmd == "state":
        cmd_state(rest)
    elif cmd == "decide":
        cmd_decide(rest)
    elif cmd == "behaviour":
        cmd_behaviour(rest)
    elif cmd == "act":
        cmd_act(rest)
    elif cmd in ("send-gold", "send-lumber"):
        cmd_send(cmd.split("-")[1], rest)
    elif cmd == "pick-hero":
        cmd_pick_hero(rest)
    elif cmd == "cast":
        cmd_cast(rest)
    elif cmd == "cell":
        cmd_cell(rest)
    elif cmd == "actions":
        cmd_actions(rest)
    elif cmd == "record":
        cmd_record(rest)
    elif cmd == "replay":
        cmd_replay(rest)
    elif cmd == "health":
        print(json.dumps(get_json("/health")))
    elif cmd == "ls":
        with open(os.path.join(STATE_DIR, f"{NAME}.env")) as fh:
            print(fh.read(), end="")
    else:
        sys.exit(f"!! unknown command {cmd}")


if __name__ == "__main__":
    try:
        main(sys.argv)
    except FileNotFoundError as e:
        sys.exit(str(e))
