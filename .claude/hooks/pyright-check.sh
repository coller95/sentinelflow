#!/usr/bin/env bash
# PostToolUse hook (Edit|Write|MultiEdit): run strict pyright after a Python edit.
# Exit 2 + stderr feeds the errors back to Claude so it fixes them mid-session.
# No-op for non-.py edits or if pyright/jq are missing (never block on tooling).
set -uo pipefail

ROOT="/home/ubuntu/sentinelflow"

# The edited file path from the tool-input JSON on stdin.
f="$(jq -r '.tool_input.file_path // empty' 2>/dev/null)"
case "$f" in
  *.py) ;;
  *) exit 0 ;;                       # not a Python edit — nothing to check
esac

command -v pyright >/dev/null 2>&1 || exit 0   # tooling absent — don't block

out="$(cd "$ROOT" && pyright 2>&1)"
# The summary's last "<N> error(s)" is the error count (strict config in pyrightconfig.json).
errs="$(printf '%s\n' "$out" | grep -oE '[0-9]+ errors?' | tail -1 | grep -oE '[0-9]+' || true)"
if [ "${errs:-0}" -gt 0 ]; then
  {
    echo "pyright (strict) found ${errs} error(s) — fix before continuing:"
    printf '%s\n' "$out" | grep -E ' - error:' | head -40
  } >&2
  exit 2
fi
exit 0
