#!/usr/bin/env python3
"""service.py — the per-instance control service. After launch.sh brings up the
infra (sway + wine), this attaches and owns the control plane: one persistent
i3ipc connection (window/output), the anchor templates preloaded into memory, and
a persistent Xlib Display for XTEST input — so commands are fast (no per-call
cv2/i3ipc cold start) and capture/input have a single stable owner.

HTTP/REST, one server per instance. Supervised by launch.sh (gpu mode): it runs
INSIDE the netns, binds the netns eth0 (10.0.0.<octet>), and the host client
reaches it over the br-sf bridge — same path `sf view` uses. The reachable URL is
written to $XDG_RUNTIME_DIR/sf-<name>.url for the client to read.

Single-threaded on purpose: clicks/captures share the held Sway + FIFOs, so
serial handling avoids races (each command is quick).

Routes:
  GET  /health                         {ok,name,mode,output,res,window}
  GET  /window                         {name,class,xid,rect}
  GET  /phase[?json|?anchor=N|?actions] detection (preloaded anchors)
  GET  /shot[?path=...]                 image/png bytes (capture)
  POST /move    {x,y}                   pointer move
  POST /click   {x,y}                   human-like click
  POST /key     {k}                     key (name or char)
  POST /res     {res:"WxH"}             set output mode (utility; not a click fix)
  POST /record  {action:"start",file}  start/stop the macro input-tap (JSONL)
"""
import os
import re
import sys
import json
import time
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

LIB = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, LIB)
from sway import Sway, load_state  # noqa: E402
import control  # noqa: E402
import detect  # noqa: E402

NAME = os.environ.get("SF_NAME", "sf")
ANCHORS = None   # preloaded cv2 templates
SWAY = None      # persistent i3ipc handle

# Macro recording: when on, each input is appended to a JSONL file with the
# delay since the previous action, the phase it was performed on (for --sync
# replay), and click/move coords NORMALIZED to the screen (res-portable).
_REC = None      # {"fh": file, "last": monotonic} | None


def _cur_phase():
    f = f"/tmp/{NAME}-rec.png"
    control.shot(f)
    return detect.derive_phase(detect.find_anchors(f, anchors=ANCHORS))[0]


def _rec_log(cmd, fields):
    if not _REC:
        return
    now = time.monotonic()
    dt = round(now - _REC["last"], 3)
    _REC["last"] = now
    _REC["fh"].write(json.dumps({"dt": dt, **fields, "cmd": cmd}) + "\n")
    _REC["fh"].flush()


def _rec_capture():
    """Phase BEFORE an input action (recorded so --sync replay can wait for it).
    Only screenshots when actually recording — zero overhead otherwise."""
    return _cur_phase() if _REC else None


def _rec_input(cmd, ph, x=None, y=None, k=None):
    """Append one input to the macro: coords NORMALIZED to the screen (0..1) so a
    macro replays across output resolutions; keys stored by name."""
    if not _REC:
        return
    if k is not None:
        _rec_log(cmd, {"phase": ph, "k": k})
    else:
        w, h = control.screen()
        _rec_log(cmd, {"phase": ph, "nx": round(x / w, 4), "ny": round(y / h, 4)})


def _record(b):
    """Start/stop recording. action=start needs file=<path> (service-side fs,
    shared with the host via the mount ns). Returns the recording state."""
    global _REC
    action = b.get("action")
    if action == "start":
        if _REC:
            _REC["fh"].close()
        path = b["file"]
        _REC = {"fh": open(path, "w"), "last": time.monotonic(), "file": path}
        return {"ok": True, "recording": path}
    if action == "stop":
        path = _REC and _REC["file"]
        if _REC:
            _REC["fh"].close()
            _REC = None
        return {"ok": True, "stopped": path}
    raise ValueError(f"bad record action {action!r} (want start|stop)")


def _eth0_ip():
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


def _phase_payload(qs):
    f = f"/tmp/{NAME}-phase.png"
    control.shot(f)
    found = detect.find_anchors(f, anchors=ANCHORS)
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


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # quiet; launch.sh captures stdout/err
        pass

    def _send(self, code, obj, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return {}

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query, keep_blank_values=True)
        try:
            if u.path == "/health":
                w = SWAY.window()
                self._send(200, {"ok": True, "name": NAME, "mode": os.environ.get("MODE"),
                                 "output": SWAY.output, "res": "%dx%d" % SWAY.get_mode(),
                                 "screen": list(control.screen()), "window": bool(w)})
            elif u.path == "/window":
                w = SWAY.window()
                if not w:
                    self._send(404, {"error": "no WC3 window"})
                else:
                    self._send(200, {"name": w.name, "class": w.window_class, "xid": w.window,
                                     "rect": [w.rect.x, w.rect.y, w.rect.width, w.rect.height]})
            elif u.path == "/phase":
                code, payload = _phase_payload(qs)
                self._send(code, payload)
            elif u.path == "/shot":
                out = qs.get("path", [f"/tmp/{NAME}.png"])[0]
                control.shot(out)
                with open(out, "rb") as fh:
                    self._send(200, fh.read(), ctype="image/png")
            else:
                self._send(404, {"error": f"no route {u.path}"})
        except Exception as e:
            self._send(500, {"error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        b = self._body()
        try:
            if u.path == "/move":
                ph = _rec_capture()
                control.move(b["x"], b["y"])
                _rec_input("move", ph, x=b["x"], y=b["y"])
                self._send(200, {"ok": True})
            elif u.path == "/click":
                ph = _rec_capture()
                control.click(b["x"], b["y"])
                _rec_input("click", ph, x=b["x"], y=b["y"])
                self._send(200, {"ok": True})
            elif u.path == "/key":
                ph = _rec_capture()
                control.key(str(b["k"]))
                _rec_input("key", ph, k=str(b["k"]))
                self._send(200, {"ok": True})
            elif u.path == "/record":
                self._send(200, _record(b))
            elif u.path == "/res":
                w, h = str(b["res"]).split("x")
                SWAY.set_mode(int(w), int(h))
                self._send(200, {"ok": True, "mode": [int(w), int(h)]})
            else:
                self._send(404, {"error": f"no route {u.path}"})
        except SystemExit as e:        # handler refusals (e.g. wrong mode) -> 409
            self._send(409, {"error": str(e)})
        except KeyError as e:
            self._send(400, {"error": f"missing field {e}"})
        except Exception as e:
            self._send(500, {"error": str(e)})


def main():
    global ANCHORS, SWAY
    load_state()
    if os.environ.get("MODE") != "gpu":
        sys.exit(f"!! service needs gpu mode (got {os.environ.get('MODE')})")
    ANCHORS = detect.load_anchors()
    SWAY = Sway()
    port = int(os.environ.get("SVC_PORT", "8080"))
    ip = _eth0_ip()
    url = f"http://{ip}:{port}"
    url_file = os.path.join(os.environ["XDG_RUNTIME_DIR"], f"sf-{NAME}.url")
    with open(url_file, "w") as fh:
        fh.write(url)
    print(f">> [service] {NAME} up on {url} ({len(ANCHORS)} anchors) -> {url_file}", flush=True)
    try:
        HTTPServer(("0.0.0.0", port), Handler).serve_forever()
    finally:
        try:
            os.remove(url_file)
        except OSError:
            pass


if __name__ == "__main__":
    main()
