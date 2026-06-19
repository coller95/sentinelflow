#!/usr/bin/env python3
"""xinput.py — XTEST input on the instance's X display.

WC3 runs as an Xwayland X11 client (forced by WINEDLLOVERRIDES=winewayland.drv=d),
so XTEST synthetic input lands directly — clicks/keys reach the game at a menu OR
in-game, with NO wlroots seat pointer, NO abs-extent, NO calibration (Xwayland
processes XTEST entirely in X-land; verified with the seat reporting zero input
caps). This replaces the old Wayland vptr/vkbd path. DISPLAY is the instance's
nested Xwayland (gpu, one :N per netns).

A cached module-level connection (get()) so the long-lived service reuses one
persistent Display. python-xlib's Display is NOT thread-safe and must be created
and used on the same thread, so the service only ever reaches get() from inside a
device-worker job (see worker.py) — one thread, one Display, no races. A one-shot
CLI use just opens it once on the main thread.
"""
from __future__ import annotations

import os
import time

from Xlib import XK, X, display
from Xlib.display import Display
from Xlib.ext import xtest

# Friendly key-name aliases -> X keysym names. XK.string_to_keysym already
# understands X names ("F11", "Escape", "Up", "space") and single chars ("l"),
# but X names are case-sensitive, so map the case-insensitive forms WC3 uses.
_KEY_ALIAS: dict[str, str] = {f"f{i}": f"F{i}" for i in range(1, 13)}
_KEY_ALIAS.update({
    "esc": "Escape", "escape": "Escape",
    "enter": "Return", "return": "Return",
    "del": "Delete", "delete": "Delete",
    "bksp": "BackSpace", "backspace": "BackSpace",
    "space": "space", "tab": "Tab",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
})


class XInput:
    def __init__(self, disp: str | None = None) -> None:
        self.d: Display = display.Display(disp or os.environ["DISPLAY"])
        # screen().root and the *_in_pixels fields come back untyped (Any) from
        # the python-xlib stubs; pin them to the values we know they hold.
        self.root: object = self.d.screen().root

    def size(self) -> tuple[int, int]:
        """Screen (W, H) in pixels — for normalizing/denormalizing macro coords."""
        s = self.d.screen()
        return int(s.width_in_pixels), int(s.height_in_pixels)

    def move(self, x: int, y: int) -> None:
        self.root.warp_pointer(int(x), int(y))  # pyright: ignore[reportUnknownMemberType,reportAttributeAccessIssue]
        self.d.sync()

    def click(self, x: int, y: int, settle: float = 0.2, hold: float = 0.09,
              button: int = 1) -> None:
        # Warp, let a frame register the hover, press, HOLD, release (WC3 only
        # registers a click on an already-hovered widget; a zero-duration press
        # can be dropped). All timings overridable by the caller. `button` selects
        # the X button: 1=left (default), 3=right (an in-game move/attack order).
        self.move(x, y)
        time.sleep(settle)
        xtest.fake_input(self.d, X.ButtonPress, button)
        self.d.sync()
        time.sleep(hold)
        xtest.fake_input(self.d, X.ButtonRelease, button)
        self.d.sync()
        self.d.flush()

    def key(self, name: str) -> None:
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


_xin: XInput | None = None


def get() -> XInput:
    """Cached XInput (one persistent Display per process). Only ever called from
    the single device-worker thread in the service (Xlib is thread-affine)."""
    global _xin
    if _xin is None:
        _xin = XInput()
    return _xin
