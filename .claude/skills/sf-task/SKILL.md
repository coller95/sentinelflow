---
name: sf-task
description: >-
  Delegate a SentinelFlow instance-driving or testing task to the sonnet sf-driver
  subagent, keeping the screenshot/crop/phase-walk churn out of the main context. Use
  when the user asks to drive/test a WC3 instance, recapture or verify anchors, walk
  phases, live-test the behaviour driver, or any repetitive multi-step instance work in
  /home/ubuntu/sentinelflow. Triggers: "test the driver", "recapture anchors", "drive
  sf1 to in_game", "verify detection", "run the recon".
---

# sf-task — delegate SentinelFlow dirty work to sonnet

The user runs an expensive main model and wants the repetitive, context-heavy
SentinelFlow work (booting instances, screenshots, crop/verify loops, phase walks,
driver tests) pushed to a cheaper model so the main context stays lean. **Do not run
these loops inline.**

## How to run

1. Do any cheap inline scoping first if it sharpens the delegation (e.g. confirm which
   instance/anchor/goal the user means) — but keep it to a couple of tool calls.
2. Spawn the **`sf-driver`** subagent (Agent tool, `subagent_type: "sf-driver"`). It is
   pinned to sonnet; pass `model: "haiku"` only for trivial mechanical runs. Give it a
   self-contained task: exact `sf` commands to run, what counts as success, what to
   capture on failure, and "tear down when done."
3. For independent instances (e.g. host on sf1 + join on sf2 each driven separately),
   spawn multiple sf-driver agents in one message **only if they drive different
   instances** — never two agents on the same instance (they fight over it).
4. Relay only the subagent's terse summary to the user. Do not re-dump its logs.

## What the subagent already knows

`sf-driver`'s definition carries the `sf` command surface, the anchor-recapture recipe,
detection model, and the gotchas (`sf key` does named keys + ASCII, F-keys/Escape
included; LAN list needs a main-menu bounce; survival map wipes idle in ~1 min; single
hosted instance reaches in_game via the computer slot). So the task prompt can be short —
state the goal and the pass/fail bar, not the whole playbook.
