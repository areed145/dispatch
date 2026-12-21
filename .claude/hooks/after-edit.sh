#!/usr/bin/env bash
# PostToolUse hook: after Claude edits a Python file, apply ruff's safe fixes and show Claude what is left.
# It formats the file too, but only once the rest of the repo passes `ruff format --check`, so it never reformats
# a whole file in a repo that hasn't been formatted yet. Written by relay/tools/sync_devkit.py; change it there.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0

file=$(python3 -c 'import json, sys; print(json.load(sys.stdin).get("tool_input", {}).get("file_path", ""))' 2>/dev/null)
case "$file" in *.py | *.pyi) ;; *) exit 0 ;; esac
[ -f "$file" ] || exit 0

# Only in repos that have adopted ruff in pyproject.toml, so an older repo isn't flooded with findings it never had.
grep -q '^\[tool\.ruff' pyproject.toml 2>/dev/null || exit 0

ruff=.venv/bin/ruff
[ -x "$ruff" ] || ruff=$(command -v ruff) || exit 0

"$ruff" check --fix --quiet "$file" >/dev/null 2>&1
if "$ruff" format --check --quiet --exclude "$file" . >/dev/null 2>&1; then
  "$ruff" format --quiet "$file" >/dev/null 2>&1
fi

if ! out=$("$ruff" check --output-format concise "$file" 2>&1); then
  echo "ruff still reports problems in $file after its safe fixes:" >&2
  echo "$out" >&2
  exit 2
fi
exit 0
