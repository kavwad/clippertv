#!/bin/bash
# Run jj fix (ruff format + check --fix) after each Claude response.
# If unfixable ruff errors remain in changed files, block so Claude can address them.

INPUT=$(cat)

# This hook is jj-specific, but it ships tracked in .claude/settings.json while
# .jj/ is never committed. A collaborator on plain git — or without jj or jq
# installed — must pass through untouched. Blocking them on every response would
# be a hook they can neither satisfy nor diagnose.
if ! command -v jq >/dev/null 2>&1; then exit 0; fi
if ! command -v jj >/dev/null 2>&1 || ! jj root >/dev/null 2>&1; then exit 0; fi

STOP_HOOK_ACTIVE=$(echo "$INPUT" | jq -r '.stop_hook_active')

# Already retrying after a block — just fix and let it go to avoid loops
if [ "$STOP_HOOK_ACTIVE" = "true" ]; then
  jj fix >/dev/null 2>&1
  exit 0
fi

# `jj fix` is a SILENT no-op when no fix tools are configured: it prints
# "Config error: No `fix.tools` are configured" to stderr, changes nothing, and
# exits 1. `jj config set --repo` writes that config to
# ~/.config/jj/repos/<hash>/config.toml — machine-local and uncommitted — so a
# fresh clone gets a formatter that does nothing while looking like it works.
# Preflight it; never let a dead formatter pass for a live one.
if ! jj config get fix.tools.ruff-fmt.command >/dev/null 2>&1; then
  REASON=$(cat <<'EOF'
jj fix is unconfigured in this repo (`fix.tools` is missing), so the auto-format
step silently does nothing. Configure it (setup-python step 4d), then continue:

  jj config set --repo fix.tools.ruff-fix.command '["uv", "run", "ruff", "check", "--fix", "--stdin-filename", "$path", "-"]'
  jj config set --repo fix.tools.ruff-fix.patterns '["glob:\"**/*.py\""]'
  jj config set --repo fix.tools.ruff-fmt.command '["uv", "run", "ruff", "format", "--stdin-filename", "$path", "-"]'
  jj config set --repo fix.tools.ruff-fmt.patterns '["glob:\"**/*.py\""]'
EOF
)
  jq -n --arg reason "$REASON" '{"decision": "block", "reason": $reason}'
  exit 0
fi

# Auto-format and auto-fix via jj fix (runs ruff check --fix, then ruff format —
# jj runs fix tools in alphabetical order, so ruff-fix precedes ruff-fmt).
# Capture stderr rather than discarding it: a failing formatter must be loud.
FIX_ERR=$(jj fix 2>&1 >/dev/null)
if [ $? -ne 0 ]; then
  jq -n --arg reason "jj fix failed:
$FIX_ERR" \
    '{"decision": "block", "reason": $reason}'
  exit 0
fi

# Only check files Claude changed in the working copy, not jj fix's formatting.
# Filter to files that still exist on disk — a renamed-away or deleted path
# would make ruff fail with E902 "No such file or directory".
CHANGED=$(jj diff --name-only 2>/dev/null | grep '\.py$' | while read -r f; do
  [ -f "$f" ] && printf '%s\n' "$f"
done)
if [ -z "$CHANGED" ]; then
  exit 0
fi

# Flag any remaining unfixable errors so Claude can address them
ERRORS=$(echo "$CHANGED" | xargs uv run ruff check 2>&1)
if [ $? -ne 0 ]; then
  jq -n --arg reason "ruff check found unfixable errors in changed files:
$ERRORS" \
    '{"decision": "block", "reason": $reason}'
else
  exit 0
fi
