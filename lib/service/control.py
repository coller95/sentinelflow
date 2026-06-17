#!/usr/bin/env python3
"""control.py — raw I/O for one headless WC3 instance: capture a frame and send
input that lands. Reads the instance's session env (STATE via sway.load_state)
and drives the backend for the active MODE (see CLAUDE.md):

  gpu  : window/output handle via sway.py (i3ipc); capture = grim (composited
         GPU frame, no X roundtrip); input = persistent vptr/vkbd over FIFOs
         (abs motion + button/key on the sway output). Res control = sway.py.
  xvfb : capture = scrot; input = xdotool (a real XTEST event). No i3ipc.
  desktop: attended — visual only (GNOME blocks headless capture/inject).

Coordinates are OUTPUT/root pixels (the window fills the display at 0,0).
Re-derive dynamic positions from the live frame — never hardcode a movable one.

This file is raw I/O only; flows live elsewhere (drive.py, recon.sh).

CLI (via `sf <cmd> <name> ...`):
  shot [out.png] | move X Y | click X Y | key K | phase [flags] |
  actions [--watch] | res WxH | ls
"""
import os
import sys
import time
import subprocess

LIB = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, LIB)
from sway import Sway, load_state, STATE_DIR  # noqa: E402
import detect  # noqa: E402

# Named keys -> Linux evdev keycodes (case-insensitive). WC3 leans on these
# (F9-F12 menus, Esc, arrows) and vkbd's ASCII map can't reach them — a single
# char that isn't a name falls through to the ASCII path. Mirrors vkbd's `kc`.
EVDEV = {
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64,
    "f7": 65, "f8": 66, "f9": 67, "f10": 68, "f11": 87, "f12": 88,
    "esc": 1, "escape": 1, "enter": 28, "return": 28, "tab": 15,
    "space": 57, "backspace": 14, "bksp": 14, "delete": 111, "del": 111,
    "up": 103, "down": 108, "left": 105, "right": 106,
}


def _mode():
    return os.environ["MODE"]


def _name():
    return os.environ.get("SF_NAME", "sf")


def _fifo(path, msg):
    # The vptr/vkbd C tools hold the FIFO open for reading; one open/write/close
    # per message (matches the old shell `> $FIFO` redirection).
    with open(path, "w") as f:
        f.write(msg if msg.endswith("\n") else msg + "\n")


def _xvfb_wid():
    # The engine window id changes across menu transitions, so re-derive the live
    # "Warcraft III" window each call.
    out = subprocess.run(["xdotool", "search", "--name", "Warcraft III"],
                         capture_output=True, text=True).stdout.split()
    if not out:
        sys.exit(f"!! no Warcraft III window on {os.environ.get('DISPLAY')}")
    return out[-1]


# ---- capture ----------------------------------------------------------------
def shot(out=None):
    out = out or f"/tmp/{_name()}.png"
    m = _mode()
    if m == "gpu":
        subprocess.run(["grim", "-o", os.environ["OUTPUT"], out], check=True)
    elif m == "xvfb":
        # `import -window root` races the GL blit; scrot is reliable.
        subprocess.run(["scrot", "-o", out], check=True)
    elif m == "desktop":
        sys.exit("!! desktop is attended/visual-only — GNOME blocks headless "
                 "capture (use MODE=gpu)")
    else:
        sys.exit(f"!! unknown MODE={m}")
    return out


# ---- input ------------------------------------------------------------------
def move(x, y):
    m = _mode()
    if m == "gpu":
        _fifo(os.environ["VPTR_FIFO"], f"abs {x} {y}")
    elif m == "xvfb":
        subprocess.run(["xdotool", "mousemove", str(x), str(y)], check=True)
    elif m == "desktop":
        sys.exit("!! desktop is attended — use the real mouse")
    else:
        sys.exit(f"!! unknown MODE={m}")


def click(x, y):
    # WC3 only registers a click when the button lands on an ALREADY hovered
    # widget, and a zero-duration press can be dropped (esp. in-game). So make it
    # human-like: move, let a frame process the hover (CLICK_SETTLE), press, HOLD
    # (CLICK_HOLD), release. All timings overridable.
    settle = float(os.environ.get("CLICK_SETTLE", "0.2"))
    hold = float(os.environ.get("CLICK_HOLD", "0.09"))
    m = _mode()
    if m == "gpu":
        fifo = os.environ["VPTR_FIFO"]
        _fifo(fifo, f"abs {x} {y}")
        time.sleep(settle)
        _fifo(fifo, "down")
        time.sleep(hold)
        _fifo(fifo, "up")
    elif m == "xvfb":
        wid = _xvfb_wid()
        subprocess.run(["xdotool", "windowfocus", "--sync", wid], check=True)
        subprocess.run(["xdotool", "mousemove", str(x), str(y)], check=True)
        time.sleep(settle)
        subprocess.run(["xdotool", "click", "1"], check=True)
    elif m == "desktop":
        sys.exit("!! desktop is attended — use the real mouse")
    else:
        sys.exit(f"!! unknown MODE={m}")


def key(k):
    code = EVDEV.get(k.lower())
    m = _mode()
    if m == "gpu":
        if code is not None:
            _fifo(os.environ["VKBD_FIFO"], f"kc {code}")
        else:
            _fifo(os.environ["VKBD_FIFO"], f"key {k[:1]}")
    elif m == "xvfb":
        wid = _xvfb_wid()
        subprocess.run(["xdotool", "windowfocus", "--sync", wid], check=True)
        subprocess.run(["xdotool", "key", k], check=True)
    elif m == "desktop":
        sys.exit("!! desktop is attended — use the real keyboard")
    else:
        sys.exit(f"!! unknown MODE={m}")


# ---- detection --------------------------------------------------------------
def phase(*flags):
    # Capture a temp frame, then hand off to detect.py's CLI (so --json/--anchor/
    # --actions and the exit-2 "anchor absent" contract stay in one place).
    f = f"/tmp/{_name()}-phase.png"
    shot(f)
    detect.main(["detect.py", f, *flags])


def actions(watch=False):
    if not watch:
        phase("--actions")
        return
    while True:
        print("\033[H\033[2J", end="")
        print(f"[{_name()}] {time.strftime('%T')}")
        try:
            phase("--actions")
        except SystemExit:
            pass
        time.sleep(float(os.environ.get("ACTIONS_INTERVAL", "2")))


# ---- size / misc ------------------------------------------------------------
def res(spec):
    if _mode() != "gpu":
        sys.exit(f"!! res needs gpu mode (got {_mode()})")
    w, h = spec.split("x")
    Sway().set_mode(int(w), int(h))


def ls():
    print(open(os.path.join(STATE_DIR, f"{_name()}.env")).read(), end="")


def main(argv):
    if len(argv) < 2:
        sys.exit("usage: control.py {shot|move|click|key|phase|actions|res|ls} ...")
    load_state()
    cmd, rest = argv[1], argv[2:]
    if cmd == "shot":
        print(shot(rest[0] if rest else None))
    elif cmd == "move":
        move(rest[0], rest[1])
    elif cmd == "click":
        click(rest[0], rest[1])
    elif cmd == "key":
        key(rest[0])
    elif cmd == "phase":
        phase(*rest)
    elif cmd == "actions":
        actions(bool(rest) and rest[0] == "--watch")
    elif cmd == "res":
        res(rest[0])
    elif cmd == "ls":
        ls()
    else:
        sys.exit(f"!! unknown command {cmd}")


if __name__ == "__main__":
    main(sys.argv)
