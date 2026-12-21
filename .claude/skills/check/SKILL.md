---
name: check
description: Run every check CI runs on this Ops OS repo, plus the Ops OS conventions checker, and report what fails and why. Use before committing, before opening a pull request, or when asked whether the repo is green.
---

# Check the repo

1. Run `make check` (ruff check, ruff format --check, mypy, pytest -q, mkdocs build --strict). If `.venv` is missing,
   run `make install` first.
2. Run `make conventions`. It runs Relay's `tools/check_conventions.py` against this repo (from `../relay` when
   it is cloned beside this one, otherwise from GitHub) and lists what this repo is missing from
   https://areed145.github.io/relay/conventions/.
3. Report in this order: what failed in `make check` (with the first error of each), then the conventions findings
   that this change touched or could have fixed. Leave old gaps the change didn't touch as a one-line count.

A failing `ruff format --check` in a repo that has never been formatted is a known gap, not something this change
broke: say so instead of formatting the whole repo, unless that is the task.
