#!/usr/bin/env python3
"""dashboard.py — the fleet web dashboard: watch + drive many instances at once.

A thin aggregator above the per-instance services (the same client tier as
play.py / orchestrate.py), serving a browser UI. It fans out to the live fleet via
FleetClient (concurrent reads) and proxies each instance's frame, so one page
shows every game's phase + a live thumbnail. Control actions shell out to the `sf`
entrypoint (so the dashboard stays app-agnostic — it never imports apps/).

Stdlib ThreadingHTTPServer (no async, no deps): a dashboard serves a handful of
browser clients and proxies small payloads — threads are simpler than the device
service's asyncio loop and naturally concurrent. The per-request fleet fan-out is
itself concurrent (FleetClient's ThreadPoolExecutor).

Routes:
  GET  /                       the dashboard page (embedded HTML+JS, no build step)
  GET  /api/fleet              {instances:[{name,up,phase,behaviour,...}]} (fan-out)
  GET  /api/shot?name=N        image/png — that instance's current frame
  POST /api/play?name=N        run `sf play N` (detached autopilot)
  POST /api/down?name=N        `sf down N`
  POST /api/up?name=N&octet=K  `sf up N K` (detached; boot takes ~18s)

Run: `sf dash [port]` (default 9000, binds 0.0.0.0).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # lib/service
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.fleet import FleetClient  # noqa: E402

# repo root holds the `sf` entrypoint (lib/service -> ../.. -> repo root).
ROOT = os.path.dirname(os.path.dirname(_SVC))
SF = os.path.join(ROOT, "sf")

_FLEET = FleetClient()


_PAGE = """<!doctype html><html><head><meta charset=utf-8>
<title>SentinelFlow fleet</title><style>
 body{background:#11141a;color:#cdd3de;font:13px system-ui,sans-serif;margin:0;padding:16px}
 h1{font-size:15px;font-weight:600;margin:0 0 12px;color:#8fb7ff}
 #grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px}
 .card{background:#1a1f29;border:1px solid #2a313d;border-radius:8px;overflow:hidden}
 .card img{width:100%;display:block;background:#000;aspect-ratio:4/3;object-fit:contain}
 .hd{display:flex;justify-content:space-between;align-items:center;padding:6px 10px}
 .nm{font-weight:600;color:#fff}
 .ph{font-size:11px;padding:2px 7px;border-radius:10px;background:#2a313d}
 .ph.in_game{background:#1d4d2b;color:#9be8af}.ph.lobby,.ph.lan,.ph.map_select{background:#3a3320;color:#e8d79b}
 .ph.unknown,.ph.loading{background:#3a2a20;color:#e8b89b}.ph.down{background:#4d1d1d;color:#e89b9b}
 .meta{padding:0 10px 6px;font-size:11px;color:#7b8494;min-height:14px}
 .btns{display:flex;gap:6px;padding:8px 10px;border-top:1px solid #2a313d}
 button{flex:1;background:#2a313d;color:#cdd3de;border:0;border-radius:5px;padding:6px;cursor:pointer;font-size:12px}
 button:hover{background:#36404f}button.play{background:#1d4d2b;color:#9be8af}button.down{background:#4d1d1d;color:#e89b9b}
 #bar{margin-bottom:12px;color:#7b8494}#bar input{background:#1a1f29;border:1px solid #2a313d;color:#cdd3de;border-radius:4px;padding:4px;width:70px}
</style></head><body>
<h1>SentinelFlow — fleet</h1>
<div id=bar>
 up: <input id=upn placeholder=sf3> <input id=upo placeholder=octet size=4>
 <button onclick=up() style=flex:none;padding:4px 10px>boot</button>
 <span id=count></span>
</div>
<div id=grid></div>
<script>
const G=document.getElementById('grid'),C=document.getElementById('count');
async function api(p,m){await fetch(p,{method:m||'POST'});setTimeout(tick,400);}
function up(){const n=upn.value.trim(),o=upo.value.trim();if(n&&o)api('/api/up?name='+n+'&octet='+o);}
async function tick(){
 let d;try{d=await(await fetch('/api/fleet')).json()}catch(e){return}
 const ins=d.instances||[];C.textContent=ins.length+' instance(s)';
 G.innerHTML='';
 for(const i of ins){
  const ph=i.up?(i.phase||'unknown'):'down';
  const beh=i.behaviour?(i.behaviour+(i.behaviour_state?' ('+i.behaviour_state+')':'')):'';
  const c=document.createElement('div');c.className='card';
  c.innerHTML=`${i.up?`<img src="/api/shot?name=${i.name}&t=${Date.now()}">`:'<img>'}
   <div class=hd><span class=nm>${i.name}</span><span class="ph ${ph}">${ph}</span></div>
   <div class=meta>${beh||(i.up?'idle':(i.error||'down'))}</div>
   <div class=btns>
    <button class=play onclick="api('/api/play?name=${i.name}')">play</button>
    <button class=down onclick="api('/api/down?name=${i.name}')">down</button>
   </div>`;
  G.appendChild(c);
 }
}
tick();setInterval(tick,2500);
</script></body></html>"""


def _run_sf(args: list[str], *, detach: bool) -> None:
    """Invoke the `sf` entrypoint. `detach` for long-running/slow verbs (play's
    forever-cast, up's ~18s boot) so the request returns immediately."""
    if detach:
        subprocess.Popen([SF, *args], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run([SF, *args], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass                                                 # quiet

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict[str, Any]) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _qs1(self, qs: dict[str, list[str]], key: str) -> str | None:
        v = qs.get(key)
        return v[0] if v else None

    def do_GET(self) -> None:
        u = urlparse(self.path)
        if u.path == "/":
            self._send(200, _PAGE.encode(), "text/html; charset=utf-8")
            return
        if u.path == "/api/fleet":
            self._json(200, {"instances": _FLEET.status()})
            return
        if u.path == "/api/shot":
            name = self._qs1(parse_qs(u.query), "name")
            if not name:
                self._json(400, {"error": "name required"})
                return
            try:
                self._send(200, _FLEET.shot(name), "image/png")
            except Exception as e:
                self._json(502, {"error": str(e)})
            return
        self._json(404, {"error": "no route"})

    def do_POST(self) -> None:
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        name = self._qs1(qs, "name")
        if not name:
            self._json(400, {"error": "name required"})
            return
        if u.path == "/api/play":
            _run_sf(["play", name], detach=True)
        elif u.path == "/api/down":
            _run_sf(["down", name], detach=False)
        elif u.path == "/api/up":
            octet = self._qs1(qs, "octet")
            if not octet:
                self._json(400, {"error": "octet required"})
                return
            _run_sf(["up", name, octet], detach=True)
        else:
            self._json(404, {"error": "no route"})
            return
        self._json(200, {"ok": True})


def main(argv: list[str]) -> int:
    port = int(argv[1]) if len(argv) > 1 else int(os.environ.get("DASH_PORT", "9000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f">> [dashboard] fleet dashboard on http://0.0.0.0:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
