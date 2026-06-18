#!/usr/bin/env python3
"""xinput.py — XTEST input on the instance's X display.

WC3 runs as an Xwayland X11 client (forced by WINEDLLOVERRIDES=winewayland.drv=d),
so XTEST synthetic input lands directly — clicks/keys reach the game at a menu OR
in-game, with NO wlroots seat pointer, NO abs-extent, NO calibration (Xwayland
processes XTEST entirely in X-land; verified with the seat reporting zero input
caps). This replaces the old Wayland vptr/vkbd path. DISPLAY is the instance's
nested Xwayland (gpu, one :N per netns) or the Xvfb display (xvfb).

A cached module-level connection (get()) so the long-lived service reuses one
persistent Display; a one-shot CLI use just opens it once.
"""
import os
import time

from Xlib import display, X, XK
from Xlib.ext import xtest

# Friendly key-name aliases -> X keysym names. XK.string_to_keysym already
# understands X names ("F11", "Escape", "Up", "space") and single chars ("l"),
# but X names are case-sensitive, so map the case-insensitive forms WC3 uses.
_KEY_ALIAS = {f"f{i}": f"F{i}" for i in range(1, 13)}
_KEY_ALIAS.update({
    "esc": "Escape", "escape": "Escape",
    "enter": "Return", "return": "Return",
    "del": "Delete", "delete": "Delete",
    "bksp": "BackSpace", "backspace": "BackSpace",
    "space": "space", "tab": "Tab",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
})


class XInput:
    def __init__(self, disp=None):
        self.d = display.Display(disp or os.environ["DISPLAY"])
        self.root = self.d.screen().root

    def size(self):
        """Screen (W, H) in pixels — for normalizing/denormalizing macro coords."""
        s = self.d.screen()
        return s.width_in_pixels, s.height_in_pixels

    def move(self, x, y):
        self.root.warp_pointer(int(x), int(y))
        self.d.sync()

    def click(self, x, y, settle=0.2, hold=0.09):
        # Warp, let a frame register the hover, press, HOLD, release (WC3 only
        # registers a click on an already-hovered widget; a zero-duration press
        # can be dropped). All timings overridable by the caller.
        self.move(x, y)
        time.sleep(settle)
        xtest.fake_input(self.d, X.ButtonPress, 1)
        self.d.sync()
        time.sleep(hold)
        xtest.fake_input(self.d, X.ButtonRelease, 1)
        self.d.sync()
        self.d.flush()

    def key(self, name):
        n = _KEY_ALIAS.get(name.lower(), name)   # named key (case-insens) or single char
        ks = XK.string_to_keysym(n)
        if not ks:
            raise SystemExit(f"!! unknown key {name!r}")
        kc = self.d.keysym_to_keycode(ks)
        xtest.fake_input(self.d, X.KeyPress, kc)
        self.d.sync()
        xtest.fake_input(self.d, X.KeyRelease, kc)
        self.d.sync()
        self.d.flush()


_xin = None


def get():
    """Cached XInput (one persistent Display per process)."""
    global _xin
    if _xin is None:
        _xin = XInput()
    return _xin
