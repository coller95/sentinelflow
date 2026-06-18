#!/usr/bin/env python3
"""affordance.py — the perception ENGINE: one capture's anchor dict -> a Situation.

A Situation is "what decisions can I take now", read off the live frame like a
human reading a screen — never "this is the lan page, so these coords". Each
Affordance is one DECISION (an intent from the app's vocabulary) with a live
target: an anchored button (coords off the frame) or a keyboard hotkey.

This module is the ENGINE — app-agnostic and PURE/DEVICELESS (binding-resolution
#10). It imports NO device module (no control/xinput/sway) AND NO app data: the
`screen` size, the `found` anchor dict, the advisory `tag`, the derive_phase
`score`, and the perception data tables (`intent_map`, `hotkeys`, `key_specs`,
`action_threshold`) are all passed IN. So it is unit-testable by handing
`read_situation` literal data; that testability is the whole point. It must STAY
deviceless — never call control.screen() or open Xlib here.

Decoupling from page names (resolution #1/#3): `read_situation` emits every
intent whose affordance is actually present this frame; a behaviour asks
`by_intent(s, intent)` and whichever screen exposes it satisfies the request.
There is NO {page: {intent: coord}} table anywhere — only the app's data tables
(intent_map = anchor name -> decision, hotkeys = decision -> hotkey, key_specs =
the gated key affordances), supplied as params (see apps/wc3/intents.py).

The engine intent type is plain `str` (the closed-vocab Literal lives in the app
layer — apps/wc3/intents.py IntentId). BLIND targets (undetected UI — the share
checkboxes, Accept, the LAN game row) do NOT appear here (resolution #2): blind
coords are supplied by behaviours as explicit params, labelled debt — never
masquerading as perception.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal, TypedDict

from core import detect
from core.detect import Found


class Affordance(TypedDict):
    """One decision option with how to act on it, decoupled from any page name.

    BLIND targets never appear as an Affordance (resolution #2) — only anchored
    (`kind="anchor"`, coords off the frame) and key (`kind="key"`, a hotkey)
    affordances are real perception.
    """
    intent: str           # an app decision id (the app owns the closed Literal)
    kind: Literal["anchor", "key"]
    nx: float             # click target, NORMALIZED [0,1] (anchor only; 0 for key)
    ny: float
    key: str | None    # the hotkey when one exists ("l","F11","Escape"); else None
    score: float          # detection confidence; 1.0 for a key affordance
    source: str           # provenance: "anchor:<name>" | "key:<k>"


class Situation(TypedDict):
    tag: str                       # derive_phase() label — ADVISORY (guards/termination)
    score: float
    affordances: list[Affordance]  # the move-set: anchored (score desc) then key
    raw: Found                     # underlying anchor dict — debug / escape hatch
    state: dict[str, float]        # named SCALAR sensings (e.g. an ability icon's
                                   # cooldown brightness) — empty for pure perception;
                                   # filled by a state-augmenting Sensor when a flow
                                   # declares regions (see behaviour.StateRegions).


class KeySpec(TypedDict):
    """A key affordance that exists independent of a detected button — emitted
    only on perceived evidence (its `gate_anchor` present, or `tag` in
    `gate_tags`). The app supplies the list (apps/wc3/intents.py KEY_AFFORDANCES)."""
    intent: str
    key: str
    gate_anchor: str | None   # emit only when this anchor is PRESENT (perceived evidence)
    gate_tags: tuple[str, ...]   # ...or when tag is one of these (menu-domain debt)


def read_situation(found: Found, screen: tuple[int, int], tag: str,
                   score: float, *,
                   intent_map: Mapping[str, str],
                   hotkeys: Mapping[str, str],
                   key_specs: Sequence[KeySpec],
                   action_threshold: float = detect.ACTION_THRESHOLD) -> Situation:
    """Map one capture's anchor dict + advisory tag -> the Situation move-set.

    Pure (resolution #10): everything is passed IN — `found` =
    detect.find_anchors(...), `tag`/`score` = detect.derive_phase(found),
    `screen` = control.screen(), and the app data tables `intent_map`/`hotkeys`/
    `key_specs`/`action_threshold` (apps/wc3/intents.py).

    Construction (no page table):
      1. Anchored — every `found` entry with score >= `action_threshold` and a
         mapping in `intent_map` becomes kind="anchor", intent = intent_map[name],
         key = hotkeys.get(intent). The engine carries NO anchor-naming
         convention: an anchor is a decision target IFF the app's `intent_map`
         names it; anything unmapped (phase-title evidence, hud strips, ...) is
         skipped (the app decides what is a decision vs mere evidence).
      2. Key — `key_specs` gated on perceived evidence (anchor present, or menu
         tag as documented debt). kind="key", score=1.0, nx=ny=0.
    Order: anchored (score desc) then key. `screen` is accepted for signature
    symmetry with the design (denormalizing blind coords lives in behaviours)."""
    _ = screen  # accepted but unused here: blind denormalization lives in behaviour.py
    anchored: list[Affordance] = []
    for name, a in found.items():
        if a["score"] < action_threshold:
            continue
        intent = intent_map.get(name)
        if intent is None:                 # unmapped anchor (phase title / evidence) — not a target
            continue
        anchored.append({
            "intent": intent,
            "kind": "anchor",
            "nx": a["nx"],
            "ny": a["ny"],
            "key": hotkeys.get(intent),
            "score": a["score"],
            "source": f"anchor:{name}",
        })
    anchored.sort(key=lambda af: -af["score"])

    keys: list[Affordance] = []
    for spec in key_specs:
        present = spec["gate_anchor"] is not None and spec["gate_anchor"] in found
        tagged = tag in spec["gate_tags"]
        if not (present or tagged):
            continue
        keys.append({
            "intent": spec["intent"],
            "kind": "key",
            "nx": 0.0,
            "ny": 0.0,
            "key": spec["key"],
            "score": 1.0,
            "source": f"key:{spec['key']}",
        })

    return {"tag": tag, "score": round(score, 4),
            "affordances": anchored + keys, "raw": found, "state": {}}


def by_intent(s: Situation, intent: str) -> Affordance | None:
    """First affordance matching `intent`, else None. Pure first-match — because
    `affordances` is ordered anchored(score desc) then key, this returns the
    highest-confidence way to satisfy the intent (the two share rows are DISTINCT
    intents, so first-match stays unambiguous — resolution #6)."""
    for a in s["affordances"]:
        if a["intent"] == intent:
            return a
    return None
