#!/usr/bin/env python3
"""sfctl.py — thin client for the per-instance control service (service.py).

The CLI surface (`sf shot|click|key|phase|...`) is just an HTTP call to the
instance's service, so it starts fast (urllib only — no cv2/i3ipc). The service
URL is read from $XDG_RUNTIME_DIR/sf-<name>.url (written by the service; a
filesystem path, host-readable even though the service runs in the netns).
Override with SVC_URL.

Output formats match the old control.sh contracts so recon.sh / join.sh /
drive.py keep parsing `phase` the same way:
  phase            -> "<phase> <score>"
  phase --anchor N -> "<cx> <cy>"   (exit 2 if absent)
  phase --json     -> the JSON
  phase --actions  -> phase + the clickable buttons

Usage (via `sf <cmd> <name> ...`):
  shot [out.png] | move X Y | click X Y | key K | phase [flags] |
  actions [--watch] | res WxH | health | ls |
  record {start <file>|stop} | replay <file> [--sync]

record/replay: the service taps every input it executes into a JSONL macro
(coords normalized to the screen, the phase-before, the inter-step delay). replay
reads the macro here and drives it back through the normal /move|/click|/key
routes — denormalizing coords with the live /health screen, so it survives a res
change. --sync waits for each step's recorded phase before sending (vs raw dt
timing). Recording is server-side (catches every input regardless of source);
replay is client-side (just an orchestrated reader).
"""
from __future__ import annotations

import os
import sys
import json
import time
import urllib.request
import urllib.error
from http.client import HTTPResponse
from typing import Any, Optional, cast

NAME = os.environ.get("SF_NAME", "sf")
STATE_DIR = os.environ.get("SF_STATE_DIR", os.path.expanduser("~/.local/state/sentinelflow"))
XDG = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")

# Parsed JSON object from a service response.
JSON = dict[str, Any]


def base_url() -> str:
    if os.environ.get("SVC_URL"):
        return os.environ["SVC_URL"].rstrip("/")
    f = os.path.join(XDG, f"sf-{NAME}.url")
    if not os.path.exists(f):
        sys.exit(f"!! no service for {NAME} at {f} (is it up? launch.sh starts it)")
    return open(f).read().strip().rstrip("/")


def req(method: str, path: str, body: Optional[JSON] = None,
        timeout: float = 90) -> HTTPResponse:
    url = base_url() + path
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json"} if data else {})
    return cast(HTTPResponse, urllib.request.urlopen(r, timeout=timeout))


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
        print(f"{d['cx']} {d['cy']}")
    elif "--json" in args:
        print(json.dumps(get_json("/phase?json")))
    elif "--actions" in args:
        d = get_json("/phase?actions")
        acts = cast("list[JSON]", d.get("actions", []))
        print(f"phase: {d['phase']} ({d['score']:.2f})  —  {len(acts)} action(s):")
        for a in acts:
            print(f"  {a['name']:<24} click {a['cx']:>4} {a['cy']:>4}  ({a['score']:.2f})")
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
    w, h = get_json("/health")["screen"]
    steps = [cast(JSON, json.loads(ln)) for ln in open(path) if ln.strip()]
    for i, s in enumerate(steps):
        time.sleep(s["dt"])
        if sync and s.get("phase") not in (None, "unknown") and not _wait_phase(s["phase"]):
            print(f"!! step {i + 1}: timeout waiting for phase {s['phase']}, sending anyway",
                  file=sys.stderr)
        cmd = s["cmd"]
        if cmd == "key":
            post("/key", {"k": s["k"]})
        else:
            post("/" + cmd, {"x": round(s["nx"] * w), "y": round(s["ny"] * h)})
        print(f"  [{i + 1}/{len(steps)}] {cmd} (phase={s.get('phase', '-')})", file=sys.stderr)
    print(f">> replayed {len(steps)} step(s) from {path}")


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        sys.exit("usage: sfctl.py {shot|move|click|key|phase|actions|res|health|ls|record|replay} ...")
    cmd, rest = argv[1], argv[2:]
    if cmd == "shot":
        cmd_shot(rest)
    elif cmd == "move":
        post("/move", {"x": int(rest[0]), "y": int(rest[1])})
    elif cmd == "click":
        post("/click", {"x": int(rest[0]), "y": int(rest[1])})
    elif cmd == "key":
        post("/key", {"k": rest[0]})
    elif cmd == "res":
        print(post("/res", {"res": rest[0]}))
    elif cmd == "phase":
        cmd_phase(rest)
    elif cmd == "actions":
        cmd_actions(rest)
    elif cmd == "record":
        cmd_record(rest)
    elif cmd == "replay":
        cmd_replay(rest)
    elif cmd == "health":
        print(json.dumps(get_json("/health")))
    elif cmd == "ls":
        print(open(os.path.join(STATE_DIR, f"{NAME}.env")).read(), end="")
    else:
        sys.exit(f"!! unknown command {cmd}")


if __name__ == "__main__":
    main(sys.argv)
