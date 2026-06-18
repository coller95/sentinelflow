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
  GET  /behaviour[?wait=1]             current/last behaviour status (long-poll)
  GET  /shot[?path=...]                 image/png bytes (capture)
  POST /move    {x,y}                   pointer move
  POST /click   {x,y}                   human-like click
  POST /key     {k}                     key (name or char)
  POST /res     {res:"WxH"}             set output mode (utility; not a click fix)
  POST /record  {action:"start",file}  start/stop the macro input-tap (JSONL)
  POST /behaviour {name,goal?}         start a behaviour (202 + job id; 409 if one runs)
"""
from __future__ import annotations

import os
import re
import sys
import json
import time
import asyncio
import subprocess
from typing import Any, Optional, TextIO, TypedDict, cast
from urllib.parse import urlparse, parse_qs

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # lib/service (package root)
sys.path.insert(0, LIB)
from core.sway import Sway, load_state  # noqa: E402
from core.detect import Anchors, Found  # noqa: E402
from core.worker import run_device, prime  # noqa: E402
from core import control  # noqa: E402
from core import detect  # noqa: E402
from core import affordance  # noqa: E402
from core import behaviour  # noqa: E402
from core.behaviour import Outcome, Planner, GuardFn  # noqa: E402

NAME = os.environ.get("SF_NAME", "sf")
# Device-owned caches, all built/used only on the worker thread (so they keep
# their single owner). Lower-case because they are mutated after init.
_anchors: Anchors = {}            # preloaded cv2 templates
_sway: Optional[Sway] = None      # persistent i3ipc handle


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
_rec: Optional[Rec] = None      # None when not recording

# Parsed JSON request body / response object.
JSON = dict[str, Any]


def _require_sway() -> Sway:
    """The module Sway (built at startup on the worker thread). Only reached from
    inside worker jobs, so the i3ipc Connection stays on its owner thread."""
    if _sway is None:
        raise RuntimeError("service not initialized (_sway is None)")
    return _sway


def _cur_phase() -> str:
    f = f"/tmp/{NAME}-rec.png"
    control.shot(f)
    return detect.derive_phase(detect.find_anchors(f, anchors=_anchors))[0]


def _rec_log(cmd: str, fields: JSON) -> None:
    if not _rec:
        return
    now = time.monotonic()
    dt = round(now - _rec["last"], 3)
    _rec["last"] = now
    _rec["fh"].write(json.dumps({"dt": dt, **fields, "cmd": cmd}) + "\n")
    _rec["fh"].flush()


def _rec_capture() -> Optional[str]:
    """Phase BEFORE an input action (recorded so --sync replay can wait for it).
    Only screenshots when actually recording — zero overhead otherwise."""
    return _cur_phase() if _rec else None


def _rec_input(cmd: str, ph: Optional[str], x: Optional[int] = None,
               y: Optional[int] = None, k: Optional[str] = None) -> None:
    """Append one input to the macro: coords NORMALIZED to the screen (0..1) so a
    macro replays across output resolutions; keys stored by name."""
    if not _rec:
        return
    if k is not None:
        _rec_log(cmd, {"phase": ph, "k": k})
    else:
        assert x is not None and y is not None
        w, h = control.screen()
        _rec_log(cmd, {"phase": ph, "nx": round(x / w, 4), "ny": round(y / h, 4)})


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
        _rec = {"fh": open(path, "w"), "last": time.monotonic(), "file": path}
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
            "output": sway.output, "res": "%dx%d" % sway.get_mode(),
            "screen": list(control.screen()), "window": bool(w)}


def _job_window() -> Optional[JSON]:
    w = _require_sway().window()
    if not w:
        return None
    return {"name": w.name, "class": w.window_class, "xid": w.window,
            "rect": [w.x, w.y, w.width, w.height]}


def _job_phase(qs: dict[str, list[str]]) -> tuple[int, JSON]:
    f = f"/tmp/{NAME}-phase.png"
    control.shot(f)
    found: Found = detect.find_anchors(f, anchors=_anchors)
    phase, score = detect.derive_phase(found)
    if "anchor" in qs:
        a = found.get(qs["anchor"][0])
        if not a:
            return 404, {"error": f"anchor {qs['anchor'][0]} not present"}
        return 200, {"cx": a["cx"], "cy": a["cy"]}
    if "json" in qs:
        return 200, {"phase": phase, "score": round(score, 4), "anchors": found}
    if "actions" in qs:
        acts = sorted(((n, a) for n, a in found.items()
                       if not n.startswith("title_") and a["score"] >= detect.ACTION_THRESHOLD),
                      key=lambda kv: -kv[1]["score"])
        return 200, {"phase": phase, "score": round(score, 4),
                     "actions": [{"name": n, "cx": a["cx"], "cy": a["cy"],
                                  "score": a["score"]} for n, a in acts]}
    return 200, {"phase": phase, "score": round(score, 4)}


def _job_situation() -> tuple[int, JSON]:
    """The affordance view: capture + find_anchors + screen + derive_phase +
    read_situation (the pure, deviceless mapper). Mirrors _job_phase; runs whole
    on the worker thread so capture and the Situation come from one frame.
    /phase is UNCHANGED — this is an additive sibling."""
    f = f"/tmp/{NAME}-sit.png"
    control.shot(f)
    found: Found = detect.find_anchors(f, anchors=_anchors)
    tag, _ = detect.derive_phase(found)
    sit = affordance.read_situation(found, control.screen(), tag)
    return 200, cast(JSON, sit)


def _job_shot(out: str) -> bytes:
    control.shot(out)
    with open(out, "rb") as fh:
        return fh.read()


def _job_move(x: int, y: int) -> JSON:
    ph = _rec_capture()
    control.move(x, y)
    _rec_input("move", ph, x=x, y=y)
    return {"ok": True}


def _job_click(x: int, y: int) -> JSON:
    ph = _rec_capture()
    control.click(x, y)
    _rec_input("click", ph, x=x, y=y)
    return {"ok": True}


def _job_key(k: str) -> JSON:
    ph = _rec_capture()
    control.key(k)
    _rec_input("key", ph, k=k)
    return {"ok": True}


def _job_res(w: int, h: int) -> JSON:
    _require_sway().set_mode(w, h)
    return {"ok": True, "mode": [w, h]}


def _job_init() -> None:
    """Build the device-owned caches ON the worker thread: load anchors, open the
    i3ipc Connection (Sway), and warm the Xlib Display. After this, every device
    resource has been created on the worker thread and is only ever used there."""
    global _anchors, _sway
    _anchors = detect.load_anchors()
    _sway = Sway()
    # Warm the Xlib Display so it, too, is created on the worker thread (Xlib is
    # thread-affine). control.screen() touches xinput.get() -> opens the Display.
    control.screen()


# ---- behaviour supervisor (the async saga) ----------------------------------
# A behaviour runs MANY device ops over tens of seconds. It must NOT be one
# run_device job (that would monopolize the single worker and head-of-line block
# every other client). Instead it runs as an asyncio supervisor Task: each
# capture/act is its OWN short run_device job and each settle is asyncio.sleep on
# the event loop — so the worker is released between every step and concurrent
# /phase, /health, /click from another client interleave freely. One active
# behaviour per instance (a second POST /behaviour -> 409); two would fight the
# same game.

class ServiceSensor:
    """Sensor port: situation() is ONE short run_device job (capture + detect +
    read_situation), the same machinery _job_situation uses — so capture+decide
    is one frame and the worker is released after it."""
    async def situation(self) -> affordance.Situation:
        _, payload = await run_device(_job_situation)
        return cast(affordance.Situation, payload)


class ServiceEffector:
    """Effector port: click()/key() are each their OWN short run_device job (the
    existing _job_click/_job_key — which also tap the macro recorder). wait() is
    asyncio.sleep on the EVENT LOOP, NEVER the worker — so settles never hold the
    device thread and /phase still answers mid-behaviour."""
    async def click(self, x: int, y: int) -> None:
        await run_device(lambda: _job_click(x, y))

    async def key(self, k: str) -> None:
        await run_device(lambda: _job_key(k))

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class BehaviourJob(TypedDict):
    """The tracked state of one running/finished behaviour supervisor."""
    id: str
    name: str
    state: str                      # "running" | "done" | "failed"
    outcome: Optional[Outcome]


# At most one behaviour per instance (the worker is shared; two behaviours would
# fight the same game). Guarded by the single event-loop thread — no lock needed.
_behaviour: Optional[BehaviourJob] = None
_behaviour_task: "Optional[asyncio.Task[None]]" = None
_behaviour_done: Optional[asyncio.Event] = None


def _make_planner(name: str, goal: str) -> tuple[Planner, str, GuardFn]:
    """Build the (planner, goal, guard_fn) for a named behaviour from behaviour.py.
    Most behaviours use the standard guard; share uses guard_in_game (which does
    NOT wait on unknown, so blind clicks inside the Alliances panel are not
    blocked — see resolution #7)."""
    gd = behaviour.guard                        # standard guard (menu-safe)
    gi = behaviour.guard_in_game                # in-game guard (unknown allowed)
    if name == "drive":
        p, g = behaviour.make_drive(goal or "in_game")
        return p, g, gd
    if name == "host":
        p, g = behaviour.make_host()
        return p, g, gd
    if name == "start":
        # from the lobby, click Start and ride loading -> in_game (recon host leg
        # 2, after the joiner is in). Same GoalPlanner as drive; lobby only
        # affords start_game, so it clicks Start and waits out the map load.
        p, g = behaviour.make_drive(goal or "in_game")
        return p, g, gd
    if name == "share":
        p, g = behaviour.make_share()
        return p, g, gi        # in-game guard: unknown OK (Alliances panel open)
    if name == "join":
        p, g = behaviour.make_join()
        return behaviour.JoinGuard(p), g, gd
    raise ValueError(f"unknown behaviour {name!r} (want drive|host|start|join|share)")


async def _run_behaviour_task(job: BehaviourJob, planner: Planner, goal: str,
                              done: asyncio.Event,
                              guard_fn: GuardFn = behaviour.guard) -> None:
    """The supervisor coroutine: drive the engine to its Outcome, record it, and
    signal completion (for ?wait long-poll). Never blocks the loop — every device
    touch inside run_behaviour is its own short run_device job; settles sleep on
    the loop."""
    global _behaviour
    try:
        outcome = await behaviour.run_behaviour(
            ServiceSensor(), ServiceEffector(), planner, goal=goal,
            guard_fn=guard_fn)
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
    planner, g, gd = _make_planner(name, goal)
    job_id = f"{name}-{int(time.time() * 1000)}"
    job: BehaviourJob = {"id": job_id, "name": name, "state": "running", "outcome": None}
    done = asyncio.Event()
    _behaviour = job
    _behaviour_done = done
    _behaviour_task = asyncio.create_task(_run_behaviour_task(job, planner, g, done, gd))
    return 202, {"job": job_id, "name": name, "state": "running"}


async def _behaviour_status(qs: dict[str, list[str]]) -> tuple[int, JSON]:
    """GET /behaviour: the current/last behaviour's status. ?wait=1 long-polls
    until the running behaviour finishes (capped well under the client's 90s
    timeout) before returning."""
    if _behaviour is None:
        return 404, {"error": "no behaviour has run"}
    if "wait" in qs and _behaviour["state"] == "running" and _behaviour_done is not None:
        try:
            await asyncio.wait_for(_behaviour_done.wait(), timeout=BEHAVIOUR_WAIT_CAP)
        except asyncio.TimeoutError:
            pass                                    # still running — return current state
    return 200, cast(JSON, dict(_behaviour))


BEHAVIOUR_WAIT_CAP = 60.0    # ?wait long-poll cap, well under sfctl's 90s timeout


def _eth0_ip() -> str:
    """The netns eth0 address (10.0.0.<octet>) the host reaches us by, else
    localhost (non-netns / debug)."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "eth0"],
                             capture_output=True, text=True).stdout
        m = re.search(r"inet (10\.0\.0\.\d+)", out)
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
    __slots__ = ("code", "body", "ctype")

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


async def _read_request(reader: asyncio.StreamReader) -> Optional[tuple[str, str, dict[str, str], bytes]]:
    """Read one HTTP request: returns (method, target, headers, body) or None on a
    clean EOF (client closed between requests). Headers are lower-cased keys."""
    request_line = await reader.readline()
    if not request_line:
        return None                      # clean close — no more requests
    try:
        method, target, _ = request_line.decode("latin-1").rstrip("\r\n").split(" ", 2)
    except ValueError:
        raise HTTPError(400, "malformed request line")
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
        raise HTTPError(400, "bad content-length")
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
        if path == "/behaviour":
            code, payload = await _behaviour_status(qs)
            return _json_response(code, payload)
        if path == "/shot":
            out = qs.get("path", [f"/tmp/{NAME}.png"])[0]
            png = await run_device(lambda: _job_shot(out))
            return Response(200, png, ctype="image/png")
        return _json_response(404, {"error": f"no route {path}"})

    if method == "POST":
        b = _parse_body(body)
        try:
            if path == "/move":
                x, y = int(b["x"]), int(b["y"])
                return _json_response(200, await run_device(lambda: _job_move(x, y)))
            if path == "/click":
                x, y = int(b["x"]), int(b["y"])
                return _json_response(200, await run_device(lambda: _job_click(x, y)))
            if path == "/key":
                k = str(b["k"])
                return _json_response(200, await run_device(lambda: _job_key(k)))
            if path == "/behaviour":
                # runs on the event loop (creates the supervisor Task), NOT the
                # worker — starting a behaviour must not block the device thread.
                code, payload = _start_behaviour(b)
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
    url_file = os.path.join(os.environ["XDG_RUNTIME_DIR"], f"sf-{NAME}.url")
    with open(url_file, "w") as fh:
        fh.write(url)
    print(f">> [service] {NAME} up on {url} ({len(_anchors)} anchors) -> {url_file}", flush=True)
    server = await asyncio.start_server(_handle, "0.0.0.0", port)
    try:
        async with server:
            await server.serve_forever()
    finally:
        try:
            os.remove(url_file)
        except OSError:
            pass


def main() -> None:
    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
