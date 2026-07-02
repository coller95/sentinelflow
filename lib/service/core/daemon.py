#!/usr/bin/env python3
"""daemon.py — the control daemon's thin HTTP/UI shell (the system front door).

This is what `sfd` execs. It is a stdlib ThreadingHTTPServer + request handler
(routes) + an embedded browser page, delegating EVERY action to a module-level
Controller (core/controller.py — the brain). The page fans out to the live fleet
so one view shows every game's phase + a live thumbnail; control actions
(play/recon/offline/behaviour/up/down) call the Controller.

Stdlib ThreadingHTTPServer (no async, no deps): a dashboard serves a handful of
browser clients and proxies small payloads — threads are simpler than the device
service's asyncio loop and naturally concurrent. The per-request fleet fan-out is
itself concurrent (FleetClient's ThreadPoolExecutor).

This IS the control surface (with each instance's own REST): per the
responsibility split, game-driving + orchestration moved off the `sf` CLI to here.

Routes:
  GET  /                          the dashboard page (embedded HTML+JS, no build step)
  GET  /api/fleet                 {instances:[{name,up,phase,behaviour,...}]} (fan-out)
  GET  /api/shot?name=N           image/png — that instance's current frame
  POST /api/play?name=N           the autopilot (runs run.py game, detached)
  POST /api/behaviour?name=N&b=B&goal=G  trigger one behaviour (join/share/cast/...) on N
  POST /api/act?name=N[&max_steps&settle]  start the twin actor loop (decide->enact) on N
  POST /api/recon[?host&ho&join&jo]      orchestrate a host+join session (run.py recon).
                                          Params are a CONTIGUOUS positional prefix (any
                                          omitted from the tail fall through to run.py's
                                          own sf1/11/sf2/12 defaults — not duplicated here);
                                          a gap (e.g. jo without join) is a 400.
  POST /api/offline[?host&ho&join&jo]    autonomous offline self-host + routine (run.py
                                          play) — same contiguous-prefix param rule as recon.
  GET  /api/intents?name=N        one instance's IntentBoard (simple-routine intent status)
  POST /api/intents?name=N&intent=I&enabled=B  flip one intent on/off on N (next cycle)
  POST /api/intents/all?intent=I&enabled=B     flip one intent on/off on EVERY live instance
  POST /api/hero?name=N&hero=H    set the per-instance SIMPLE hero on N (the per-card dropdown)
  POST /api/simple?name=N         fire the simple routine on N (tolerates 409 already-running)
  POST /api/simple/all            fire the simple routine on EVERY live instance ("start simple (all)")
  POST /api/up?name=N&octet=K     `sf up N K` (lifecycle, detached; boot ~18s)
  POST /api/down?name=N           `sf down N` (lifecycle)

Run: `sfd [port]` — the control daemon / system front door (default 9000, 0.0.0.0).
"""
from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # lib/service
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.controller import Controller  # noqa: E402

_CTL = Controller()

# recon/offline's roster query params, in the SAME order as run.py's own argv
# (recon/play [host ho join jo]) — the daemon must not duplicate run.py's
# sf1/11/sf2/12 defaults, so a missing param is simply OMITTED from the spawned
# argv and run.py's own default fills it in.
_ROSTER_KEYS = ("host", "ho", "join", "jo")
_ROSTER_PREFIX_ERR = ("host/ho/join/jo must be given as a contiguous prefix "
                      "(e.g. host+ho, or host+ho+join+jo) — a later param can't "
                      "be set without the earlier ones; omit a trailing param to "
                      "use run.py's own default instead")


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
 .twin{padding:0 10px 6px;font-size:11px;color:#9aa6b8;min-height:14px}
 .decide{padding:0 10px 6px;font-size:11px;color:#9be8af;min-height:14px}
 .event{padding:0 10px 6px;font-size:11px;color:#e8b89b;min-height:0}
 .event.alert{color:#e89b9b;font-weight:600}
 .intents{padding:0 10px 6px;font-size:11px}
 .intents .hdr{color:#7b8494;font-size:10px;text-transform:uppercase;letter-spacing:.04em;padding:2px 0 1px}
 .intents .row{display:flex;align-items:center;gap:6px;padding:1px 0}
 .intents .row label{flex:1;display:flex;align-items:center;gap:5px;cursor:pointer;color:#9aa6b8}
 .intents .row input{margin:0;cursor:pointer}
 .intents .herosel{background:#11141a;color:#cdd3de;border:1px solid #2a313d;border-radius:4px;font-size:11px;padding:1px 4px;cursor:pointer}
 .badge{font-size:10px;padding:1px 6px;border-radius:8px;background:#2a313d;color:#9aa6b8}
 .badge.done{background:#1d4d2b;color:#9be8af}.badge.active{background:#1d3a4d;color:#9bd0e8}
 .badge.pending{background:#2a313d;color:#9aa6b8}.badge.disabled{background:#15181f;color:#5a626e}
 .badge.error{background:#4d1d1d;color:#e89b9b}
 .btns{display:flex;gap:6px;padding:8px 10px;border-top:1px solid #2a313d}
 button{flex:1;background:#2a313d;color:#cdd3de;border:0;border-radius:5px;padding:6px;cursor:pointer;font-size:12px}
 button:hover{background:#36404f}button.play{background:#1d4d2b;color:#9be8af}button.down{background:#4d1d1d;color:#e89b9b}
 #bar{margin-bottom:12px;color:#7b8494}#bar input[type=text],#bar input:not([type]){background:#1a1f29;border:1px solid #2a313d;color:#cdd3de;border-radius:4px;padding:4px;width:70px}
 #fleetbar{margin-bottom:12px;color:#7b8494;display:flex;align-items:center;gap:10px;flex-wrap:wrap}
 #fleetbar label{display:flex;align-items:center;gap:4px;cursor:pointer}
</style></head><body>
<h1>SentinelFlow — fleet</h1>
<div id=bar>
 up: <input id=upn placeholder=sf3> <input id=upo placeholder=octet size=4>
 <button onclick=up() style=flex:none;padding:4px 10px>boot</button>
 <button onclick="api('/api/recon')" style=flex:none;padding:4px 10px>recon (self-host)</button>
 <button onclick="api('/api/offline')" style=flex:none;padding:4px 10px>offline play (self-host)</button>
 <span id=count></span>
</div>
<!-- The fleet bar is a WRITE-ONLY command row: each checkbox FIRES a fleet-wide
     toggle on change, it does NOT mirror live per-instance state (per-instance
     state is shown + driven on each card's own intents panel below). Its checked
     attr is just the default command (on); toggling it sends that command to every
     instance. The "(write-only)" label says so to the operator. The checkbox SET
     itself is DATA-DRIVEN, not hardcoded: it is the union of intent names seen
     across each live instance's own GET /api/intents (the same source the
     per-instance panel below already fetches) — see noteFleetIntents() in the
     script. Zero instances up -> the empty-state span below, never a crash. -->
<div id=fleetbar>
 simple intents (all, write-only):
 <span id=fleetIntents><span style=color:#5a626e>no live instances yet</span></span>
 <button onclick="api('/api/simple/all')" style=flex:none;padding:4px 10px>start simple (all)</button>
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
   <div class=twin id="twin-${i.name}"></div>
   <div class=event id="event-${i.name}"></div>
   <div class=decide id="decide-${i.name}"></div>
   <div class=intents id="intents-${i.name}"></div>
   <div class=btns>
    <button class=play onclick="api('/api/play?name=${i.name}')">play</button>
    <button class=play onclick="api('/api/simple?name=${i.name}')">simple</button>
    <button class=act onclick="api('/api/act?name=${i.name}')">act</button>
    <button class=down onclick="api('/api/down?name=${i.name}')">down</button>
   </div>`;
  G.appendChild(c);
  if(i.up){refreshTwin(i.name);refreshIntents(i.name);}
 }
}
const ALERT=new Set(['hp_dropped','defeat']);
async function refreshTwin(name){
 const el=document.getElementById('twin-'+name);
 const de=document.getElementById('decide-'+name);
 const ev=document.getElementById('event-'+name);
 try{
  const s=await(await fetch('/api/state?name='+name)).json();
  if(s.error){if(el)el.textContent='';if(de)de.textContent='';if(ev)ev.textContent='';return;}
  const ready=(s.card||[]).filter(c=>c.ready).length;
  if(el)el.textContent=`sel: ${s.selection&&s.selection.present?'yes':'no'} · skills ready: ${ready}/12`;
  // surface the latest cross-frame event (hp_dropped/defeat highlighted).
  const last=(s.events||[]).slice(-1)[0];
  if(ev){
   ev.textContent=last?('⚠ '+last.kind+(last.detail?' '+last.detail:'')):'';
   ev.className='event'+(last&&ALERT.has(last.kind)?' alert':'');
  }
  const d=await(await fetch('/api/decide?name='+name)).json();
  const top=!d.error&&(d.decisions||[])[0];
  if(de)de.textContent=top?('→ '+top.action+(top.ability?' '+top.ability:'')):'';
 }catch(e){if(el)el.textContent='';if(de)de.textContent='';if(ev)ev.textContent='';}
}
function toggleAll(intent,on){
 fetch('/api/intents/all?intent='+intent+'&enabled='+on,{method:'POST'});setTimeout(tick,400);
}
// the fleet-wide checkbox row is DATA-DRIVEN off the same GET /api/intents each
// live instance's own panel already fetches (refreshIntents below) — no separate
// server route, no hardcoded intent-name list. fleetIntentNames is the UNION seen
// so far across the fleet; only re-render when it actually grows (so mid-poll
// checkbox state isn't clobbered every tick).
let fleetIntentNames=[];
function noteFleetIntents(names){
 let changed=false;
 for(const n of names){if(!fleetIntentNames.includes(n)){fleetIntentNames.push(n);changed=true;}}
 if(changed)renderFleetIntents();
}
function renderFleetIntents(){
 const el=document.getElementById('fleetIntents');
 if(!el)return;
 el.innerHTML=fleetIntentNames.length
  ?fleetIntentNames.map(n=>`<label><input type=checkbox checked onchange="toggleAll('${n}',this.checked)">${n}</label>`).join('')
  :'<span style=color:#5a626e>no live instances yet</span>';
}
function toggleIntent(name,intent,on){
 fetch('/api/intents?name='+name+'&intent='+intent+'&enabled='+on,{method:'POST'});setTimeout(tick,400);
}
function setHero(name,hero){
 fetch('/api/hero?name='+name+'&hero='+encodeURIComponent(hero),{method:'POST'});setTimeout(tick,400);
}
// poll one instance's IntentBoard + render a checkbox+badge row per intent. The
// board is PERSISTENT per-instance (always seeded server-side), so the 3 checkboxes
// ALWAYS render — settable independently before/during/after a run. A small header
// marks these as the per-instance control (vs the write-only fleet "all" bar above).
async function refreshIntents(name){
 const el=document.getElementById('intents-'+name);
 if(!el)return;
 const hdr=`<div class=hdr>intents (this instance)</div>`;
 try{
  const r=await(await fetch('/api/intents?name='+name)).json();
  const ins=(r&&r.intents)||[];
  noteFleetIntents(ins.map(it=>it.name));   // feed the fleet-wide row's union
  // the per-instance HERO dropdown (which hero this instance's pick intent spawns):
  // options = the pickable roster, selected = the current per-instance hero.
  const heroes=(r&&r.heroes)||[],cur=(r&&r.hero)||'';
  const heroSel=heroes.length?`<div class=row><label>hero</label>`+
   `<select class=herosel onchange="setHero('${name}',this.value)">`+
   heroes.map(h=>`<option ${h===cur?'selected':''}>${h}</option>`).join('')+
   `</select></div>`:'';
  el.innerHTML=hdr+heroSel+ins.map(it=>{
   const st=it.status||'pending';
   const ck=it.enabled?'checked':'';
   return `<div class=row><label><input type=checkbox ${ck}`+
    ` onchange="toggleIntent('${name}','${it.name}',this.checked)">${it.name}</label>`+
    `<span class="badge ${st}">${st}</span></div>`;
  }).join('');
 }catch(e){el.innerHTML=hdr;}
}
tick();setInterval(tick,2500);
</script></body></html>"""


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

    def _parse_enabled(self, qs: dict[str, list[str]]) -> bool | None:
        """Parse the `enabled` query param to a real bool, or None when it is MISSING
        or an unrecognized token. A missing `enabled` must NOT silently mean False (the
        old `not in (...,None)` test disabled the intent on a typo'd/absent param) — the
        caller returns 400 on None. Accepts true/1/yes/on and false/0/no/off (case-
        insensitive); anything else is None (rejected)."""
        raw = self._qs1(qs, "enabled")
        if raw is None:
            return None
        low = raw.lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
        return None

    def _roster_argv(self, qs: dict[str, list[str]]) -> list[str] | None:
        """Pull host/ho/join/jo into a CONTIGUOUS positional prefix matching run.py's
        own argv order (recon/play [host ho join jo]). A query param is only omittable
        from the TAIL — run.py's own defaults (sf1 11 sf2 12) fill in whatever's left
        off, so the daemon never hardcodes them. A GAP (e.g. `jo` given without `join`)
        can't be expressed positionally, so that returns None (caller -> 400)."""
        argv: list[str] = []
        gap = False
        for key in _ROSTER_KEYS:
            v = self._qs1(qs, key)
            if v is None:
                gap = True
                continue
            if gap:
                return None                          # a later param set, an earlier one missing
            argv.append(v)
        return argv

    def do_GET(self) -> None:
        u = urlparse(self.path)
        if u.path == "/":
            self._send(200, _PAGE.encode(), "text/html; charset=utf-8")
            return
        if u.path == "/api/fleet":
            self._json(200, {"instances": _CTL.status()})
            return
        if u.path == "/api/shot":
            name = self._qs1(parse_qs(u.query), "name")
            if not name:
                self._json(400, {"error": "name required"})
                return
            try:
                self._send(200, _CTL.shot(name), "image/png")
            except Exception as e:
                self._json(502, {"error": str(e)})
            return
        if u.path == "/api/state":
            name = self._qs1(parse_qs(u.query), "name")
            if not name:
                self._json(400, {"error": "name required"})
                return
            try:
                self._json(200, _CTL.state(name))
            except Exception as e:
                self._json(502, {"error": str(e)})
            return
        if u.path == "/api/decide":
            name = self._qs1(parse_qs(u.query), "name")
            if not name:
                self._json(400, {"error": "name required"})
                return
            try:
                self._json(200, _CTL.decide(name))
            except Exception as e:
                self._json(502, {"error": str(e)})
            return
        if u.path == "/api/intents":
            # one instance's IntentBoard (the simple routine's live intent status).
            name = self._qs1(parse_qs(u.query), "name")
            if not name:
                self._json(400, {"error": "name required"})
                return
            try:
                self._json(200, _CTL.intents(name))
            except Exception as e:
                self._json(502, {"error": str(e)})
            return
        self._json(404, {"error": "no route"})

    def do_POST(self) -> None:
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        # fleet-level (no name): recon orchestrates a whole host+join session.
        if u.path == "/api/recon":
            roster = self._roster_argv(qs)
            if roster is None:
                self._json(400, {"error": _ROSTER_PREFIX_ERR})
                return
            _CTL.recon(roster)
            self._json(200, {"ok": True})
            return
        # offline self-play: the SAME 2-instance roster as recon, then routine.
        if u.path == "/api/offline":
            roster = self._roster_argv(qs)
            if roster is None:
                self._json(400, {"error": _ROSTER_PREFIX_ERR})
                return
            _CTL.offline(roster)
            self._json(200, {"ok": True})
            return
        # fleet-wide simple-intent toggle: flip ONE intent on EVERY live instance.
        # `enabled` is a query-string ('false' is a truthy string!) — parse it
        # explicitly to a real bool before proxying.
        if u.path == "/api/intents/all":
            intent = self._qs1(qs, "intent")
            if not intent:
                self._json(400, {"error": "intent required"})
                return
            en = self._parse_enabled(qs)
            if en is None:                           # missing/invalid -> explicit 400
                self._json(400, {"error": "enabled required (true|false)"})
                return
            _CTL.toggle_all(intent, en)
            self._json(200, {"ok": True})
            return
        # fleet-wide "start simple (all)": fire the simple routine everywhere.
        if u.path == "/api/simple/all":
            _CTL.simple_all()
            self._json(200, {"ok": True})
            return
        # per-instance actions.
        name = self._qs1(qs, "name")
        if not name:
            self._json(400, {"error": "name required"})
            return
        if u.path == "/api/play":
            _CTL.play(name)                      # the autopilot (control)
        elif u.path == "/api/behaviour":
            # generic per-instance behaviour trigger (join/share/cast/pick-hero/
            # drive) proxied to the instance's REST. ?b=<name>&goal=<goal>.
            b = self._qs1(qs, "b")
            if not b:
                self._json(400, {"error": "b (behaviour) required"})
                return
            try:
                _CTL.behaviour(name, b, self._qs1(qs, "goal"))
            except Exception as e:
                self._json(502, {"error": str(e)})
                return
        elif u.path == "/api/act":
            # the twin actor loop (decide->enact) on N. ?max_steps=&settle=.
            try:
                ms = self._qs1(qs, "max_steps")
                st = self._qs1(qs, "settle")
                self._json(200, _CTL.act(name, int(ms) if ms else None,
                                         float(st) if st else None))
            except Exception as e:
                self._json(502, {"error": str(e)})
            return
        elif u.path == "/api/intents":
            # flip one intent on/off for one instance. `enabled` is a query-string
            # ('false' is a truthy string) — parse to a real bool before proxying, and
            # reject a missing/invalid value (a typo must not silently disable).
            intent = self._qs1(qs, "intent")
            if not intent:
                self._json(400, {"error": "intent required"})
                return
            en = self._parse_enabled(qs)
            if en is None:
                self._json(400, {"error": "enabled required (true|false)"})
                return
            try:
                _CTL.toggle(name, intent, en)
            except Exception as e:
                self._json(502, {"error": str(e)})
                return
        elif u.path == "/api/hero":
            # set the per-instance SIMPLE hero (the per-card dropdown). Validated
            # server-side against the pickable roster (a bad hero -> 502 here).
            hero = self._qs1(qs, "hero")
            if not hero:
                self._json(400, {"error": "hero required"})
                return
            try:
                _CTL.set_hero(name, hero)
            except Exception as e:
                self._json(502, {"error": str(e)})
                return
        elif u.path == "/api/simple":
            _CTL.simple(name)                    # fire the simple routine (tolerates 409)
        elif u.path == "/api/down":
            _CTL.down(name)                      # lifecycle -> sf
        elif u.path == "/api/up":
            octet = self._qs1(qs, "octet")
            if not octet:
                self._json(400, {"error": "octet required"})
                return
            _CTL.up(name, octet)                 # lifecycle (slow boot) -> sf, detached
        else:
            self._json(404, {"error": "no route"})
            return
        self._json(200, {"ok": True})


def main(argv: list[str]) -> int:
    port = int(argv[1]) if len(argv) > 1 else int(os.environ.get("DASH_PORT", "9000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f">> [daemon] fleet control daemon on http://0.0.0.0:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
