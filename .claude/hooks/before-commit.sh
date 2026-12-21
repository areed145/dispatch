#!/usr/bin/env bash
# PreToolUse hook on `git commit`: block the commit unless the checks CI runs pass, so Claude can't hand back red
# code. Runs ruff check and mypy where pyproject.toml configures them, then pytest. Written by relay/tools/sync_devkit.py;
# change it there, not here.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0

bin=.venv/bin
[ -x "$bin/pytest" ] || { echo "No .venv here; run 'make install' so the commit check can run." >&2; exit 2; }

fail() {
  echo "Commit blocked: $1 failed. Fix it, then commit again. Output:" >&2
  echo "$2" | tail -n 60 >&2
  exit 2
}

if grep -q '^\[tool\.ruff' pyproject.toml; then
  out=$("$bin/ruff" check . 2>&1) || fail "ruff check" "$out"
fi
if grep -q '^\[tool\.mypy\]' pyproject.toml; then
  out=$("$bin/mypy" 2>&1) || fail "mypy" "$out"
fi
out=$("$bin/pytest" -q -x 2>&1) || fail "pytest" "$out"
exit 0
