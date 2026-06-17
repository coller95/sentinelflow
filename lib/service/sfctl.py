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
  actions [--watch] | res WxH | health | ls
"""
import os
import sys
import json
import time
import urllib.request
import urllib.error

NAME = os.environ.get("SF_NAME", "sf")
STATE_DIR = os.environ.get("SF_STATE_DIR", os.path.expanduser("~/.local/state/sentinelflow"))
XDG = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")


def base_url():
    if os.environ.get("SVC_URL"):
        return os.environ["SVC_URL"].rstrip("/")
    f = os.path.join(XDG, f"sf-{NAME}.url")
    if not os.path.exists(f):
        sys.exit(f"!! no service for {NAME} at {f} (is it up? launch.sh starts it)")
    return open(f).read().strip().rstrip("/")


def req(method, path, body=None, timeout=90):
    url = base_url() + path
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json"} if data else {})
    return urllib.request.urlopen(r, timeout=timeout)


def get_json(path, timeout=90):
    return json.loads(req("GET", path, timeout=timeout).read())


def post(path, body, timeout=90):
    return json.loads(req("POST", path, body, timeout=timeout).read())


def cmd_shot(args):
    out = args[0] if args else f"/tmp/{NAME}.png"
    data = req("GET", "/shot").read()
    with open(out, "wb") as fh:
        fh.write(data)
    print(out)


def cmd_phase(args):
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
        acts = d.get("actions", [])
        print(f"phase: {d['phase']} ({d['score']:.2f})  —  {len(acts)} action(s):")
        for a in acts:
            print(f"  {a['name']:<24} click {a['cx']:>4} {a['cy']:>4}  ({a['score']:.2f})")
    else:
        d = get_json("/phase")
        print(f"{d['phase']} {d['score']:.4f}")


def cmd_actions(args):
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


def main(argv):
    if len(argv) < 2:
        sys.exit("usage: sfctl.py {shot|move|click|key|phase|actions|res|health|ls} ...")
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
    elif cmd == "health":
        print(json.dumps(get_json("/health")))
    elif cmd == "ls":
        print(open(os.path.join(STATE_DIR, f"{NAME}.env")).read(), end="")
    else:
        sys.exit(f"!! unknown command {cmd}")


if __name__ == "__main__":
    main(sys.argv)
