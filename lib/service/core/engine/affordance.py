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
from typing import Literal, NotRequired, TypedDict

from core.engine import detect
from core.engine.detect import Found
from core.engine.model import LobbyState


class Affordance(TypedDict):
    """One decision option with how to act on it, decoupled from any page name.

    BLIND targets never appear as an Affordance (resolution #2) — only anchored
    (`kind="anchor"`, coords off the frame) and key (`kind="key"`, a hotkey)
    affordances are real perception. `kind` widens to include "state" for the
    unified Option model (a state-gated decision — e.g. an ability whose
    availability is read off Situation["state"], NOT a detected button); no
    existing producer of a plain Affordance emits "state" (only read_options
    does), and the only two consumers branch `kind == "key"` with an else-is-click
    fallthrough (behaviour._resolve, sfctl.cmd_situation) — so widening is
    non-exhaustive-safe.
    """
    intent: str           # an app decision id (the app owns the closed Literal)
    kind: Literal["anchor", "key", "state"]
    nx: float             # click target, NORMALIZED [0,1] (anchor only; 0 for key)
    ny: float
    key: str | None    # the hotkey when one exists ("l","F11","Escape"); else None
    score: float          # detection confidence; 1.0 for a key affordance
    source: str           # provenance: "anchor:<name>" | "key:<k>"


class Option(Affordance):
    """An Affordance PLUS the can/cannot verdict — the unified DECISION-OPTION
    ("Gibson affordance"): seeing a frame you know WHAT YOU CAN DO and WHAT YOU
    CANNOT (and why). Structurally IS an Affordance (inherits all its fields), so
    any read-only consumer of Affordance fields keeps type-checking.

    An available anchor/key Option is the existing affordance dict + {available:
    True, reason: ""}. A state Option carries kind="state", nx/ny = its declared
    activate cell (so the surface shows WHERE even when it CANT), key = the select
    hotkey or None."""
    available: bool       # True = can act now; False = cannot
    reason: str           # "" when available; else "on cooldown" / "no skill
                          # point" / "not enough evidence"


class Situation(TypedDict):
    tag: str                       # derive_phase() label — ADVISORY (guards/termination)
    score: float
    affordances: list[Affordance]  # the move-set: anchored (score desc) then key.
                                   # AVAILABLE-only (anchor+key) — by_intent reads
                                   # this; a state Option NEVER enters it.
    raw: Found                     # underlying anchor dict — debug / escape hatch
    state: dict[str, float]        # named SCALAR sensings (e.g. an ability icon's
                                   # cooldown brightness) — empty for pure perception;
                                   # filled by a state-augmenting Sensor when a flow
                                   # declares regions (see behaviour.StateRegions).
    options: NotRequired[list[Option]]   # the FULL can+cannot set (the unified
                                   # Option model). NotRequired so hand-built
                                   # Situation literals (and read_situation, which
                                   # leaves it absent) stay valid; read_options
                                   # fills it. Available rows == affordances re-typed
                                   # (available=True) PLUS unavailable state Options.
    lobby: NotRequired[LobbyState | None]   # the lobby twin on a lobby frame. The
                                   # COUPLER populates it (perceive() reads the frame);
                                   # read_situation/read_options leave it absent — they
                                   # are PURE/frameless and have no lobby to read.


class OptionSpec(TypedDict):
    """An app-declared availability rule (the data the engine needs to surface a
    decision as available/unavailable). The engine knows only the generic
    `detector` KINDS; ALL data (anchors, thresholds, regions, coords, reasons)
    lives in the app layer (apps/wc3). Detector-discriminated via NotRequired
    fields:

      - detector=="anchor": available iff found[anchor].score >= action_threshold.
        Plain anchored decisions need NO OptionSpec (they flow off intent_map); an
        anchor-detector spec exists ONLY to surface a NEGATIVE (absent -> CANT).
      - detector=="key": reuses the KeySpec gate (gate_anchor present OR tag in
        gate_tags). Satisfied specs already flow via _available; unsatisfied are
        simply not emitted (today's zero-churn behaviour).
      - detector=="state": v = state.get(state_key, 0.0); available iff v >
        threshold. gate_anchor (if set) must be PRESENT or the option is OMITTED
        (menus never show ability options). Emits an Option EITHER way otherwise.
    """
    intent: str
    detector: Literal["anchor", "key", "state"]
    anchor: NotRequired[str]                  # detector=="anchor": the gate anchor
    key: NotRequired[KeySpec]                 # detector=="key": the KeySpec gate
    state_key: NotRequired[str]               # detector=="state": Situation["state"] name
    threshold: NotRequired[float]             #   available iff state[state_key] > threshold
    gate_anchor: NotRequired[str]             #   omit entirely unless this anchor present
    activate: NotRequired[tuple[float, float]]  # the (nx,ny) click target when castable
    select_key: NotRequired[str]              # hotkey shown alongside (e.g. "F1")
    unavailable_reason: NotRequired[str]      # why-not text below threshold ("on cooldown")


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
    symmetry with the design (denormalizing blind coords lives in behaviours).

    NOTE: the affordance construction is factored into the shared `_available`
    helper so read_situation and read_options build those rows from ONE code path
    (they cannot drift). read_situation leaves `options` absent (the unified Option
    model is the additive read_options sibling) — so its output is bit-identical to
    before and every current caller/test sees no change."""
    _ = screen  # accepted but unused here: blind denormalization lives in behaviour.py
    return {"tag": tag, "score": round(score, 4),
            "affordances": _available(found, tag, intent_map=intent_map,
                                      hotkeys=hotkeys, key_specs=key_specs,
                                      action_threshold=action_threshold),
            "raw": found, "state": {}}


def _available(found: Found, tag: str, *,
               intent_map: Mapping[str, str],
               hotkeys: Mapping[str, str],
               key_specs: Sequence[KeySpec],
               action_threshold: float) -> list[Affordance]:
    """The AVAILABLE anchor+key affordance rows — the SINGLE source of truth shared
    by read_situation and read_options (they cannot drift). Anchored (every found
    entry >= action_threshold mapped in intent_map) sorted score-desc, then the
    gated key affordances. Identical construction/order to the original
    read_situation body."""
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
    return anchored + keys


def read_options(found: Found, screen: tuple[int, int], tag: str,
                 score: float, state: Mapping[str, float], *,
                 intent_map: Mapping[str, str],
                 hotkeys: Mapping[str, str],
                 key_specs: Sequence[KeySpec],
                 option_specs: Sequence[OptionSpec],
                 action_threshold: float = detect.ACTION_THRESHOLD,
                 ) -> tuple[list[Affordance], list[Option]]:
    """ONE predicate over THREE evidence sources -> (available_affordances,
    full_options). The unified can/cannot move-set (the "Gibson affordance"): from
    one frame, WHAT YOU CAN DO and WHAT YOU CANNOT (and why).

    PURE (resolution #10): `state` is passed IN (the service samples it); the
    engine never touches a device. Shares the `_available` helper with
    read_situation so the AVAILABLE rows are byte-identical.

    Returns:
      - available_affordances: == _available(...) == read_situation's affordances
        (a genuine list[Affordance]; never aliased to options — list invariance).
      - full_options: the available anchor+key rows re-typed to Option
        (available=True, reason="") PLUS the state Options (available or not).

    Detectors (apps declare specs in option_specs; the engine knows only kinds):
      ANCHOR — present>=action_threshold flows off intent_map untouched (no spec
        needed). An anchor-detector spec surfaces only a NEGATIVE: anchor absent ->
        an unavailable Option, reason "not enough evidence".
      KEY — satisfied KeySpec gates already come from _available; an unsatisfied
        key spec emits nothing (today's zero-churn behaviour).
      STATE — the NEW can/cannot proof: gate_anchor absent -> OMIT (menus show no
        ability options); else v=state.get(state_key,0.0), available = v>threshold,
        emit an Option EITHER way (reason "" / unavailable_reason)."""
    _ = screen  # accepted for signature symmetry (blind denorm lives in behaviour)
    affs = _available(found, tag, intent_map=intent_map, hotkeys=hotkeys,
                      key_specs=key_specs, action_threshold=action_threshold)
    options: list[Option] = [{**a, "available": True, "reason": ""} for a in affs]
    present = {a["intent"] for a in affs}

    for spec in option_specs:
        det = spec["detector"]
        if det == "anchor":
            name = spec.get("anchor")
            a = found.get(name) if name is not None else None
            ok = a is not None and a["score"] >= action_threshold
            if ok:
                continue                    # available — already emitted by _available
            if spec["intent"] in present:   # already available via another path — skip the negative
                continue
            options.append(_state_option(spec, available=False,
                                          reason=spec.get("unavailable_reason",
                                                          "not enough evidence")))
        elif det == "state":
            gate = spec.get("gate_anchor")
            if gate is not None and gate not in found:
                continue                    # menus never show ability options
            v = state.get(spec.get("state_key", ""), 0.0)
            avail = v > spec.get("threshold", 0.0)
            options.append(_state_option(
                spec, available=avail,
                reason="" if avail else spec.get("unavailable_reason", "")))
        # det == "key": satisfied specs already flow via _available; unsatisfied
        # emit nothing (zero-churn). No work here.
    return affs, options


def _state_option(spec: OptionSpec, *, available: bool, reason: str) -> Option:
    """Build a kind="state" Option from a spec: nx/ny = the declared activate cell
    (shows WHERE even when CANT), key = the select hotkey (or None), score = 1.0
    available else 0.0 (a surface hint), source from the state_key/anchor."""
    nx, ny = spec.get("activate", (0.0, 0.0))
    src = spec.get("state_key") or spec.get("anchor") or spec["intent"]
    return {
        "intent": spec["intent"],
        "kind": "state",
        "nx": nx,
        "ny": ny,
        "key": spec.get("select_key"),
        "score": 1.0 if available else 0.0,
        "source": f"state:{src}",
        "available": available,
        "reason": reason,
    }


def by_intent(s: Situation, intent: str) -> Affordance | None:
    """First affordance matching `intent`, else None. Pure first-match — because
    `affordances` is ordered anchored(score desc) then key, this returns the
    highest-confidence way to satisfy the intent (the two share rows are DISTINCT
    intents, so first-match stays unambiguous — resolution #6)."""
    for a in s["affordances"]:
        if a["intent"] == intent:
            return a
    return None
