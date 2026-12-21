# The same targets in every Ops OS repo (https://areed145.github.io/relay/conventions/#repository).
# Written by relay/tools/sync_devkit.py; change it there, not here.
PIECE := dispatch
VENV ?= .venv
BIN := $(VENV)/bin

.PHONY: install lint fix types test docs serve-docs check demo serve mcp conventions

$(BIN)/python:
	uv venv $(VENV) 2>/dev/null || python3 -m venv $(VENV)

install: $(BIN)/python  ## editable install with the dev and docs extras, plus the shared tools
	uv pip install -p $(BIN)/python -e ".[dev,docs]" ruff mypy pip-audit 2>/dev/null \
		|| $(BIN)/python -m pip install -e ".[dev,docs]" ruff mypy pip-audit

lint:  ## ruff check and ruff format --check
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

fix:  ## apply ruff's fixes and format
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

types:  ## mypy
	$(BIN)/mypy src/dispatch

test:  ## pytest -q
	$(BIN)/pytest -q

docs:  ## mkdocs build --strict
	NO_MKDOCS_2_WARNING=1 $(BIN)/mkdocs build --strict

serve-docs:  ## the docs site with live reload on http://localhost:8001
	NO_MKDOCS_2_WARNING=1 $(BIN)/mkdocs serve -a localhost:8001

check: lint types test docs  ## everything CI checks

demo:  ## run alone with sample data
	$(BIN)/$(PIECE) demo

serve:  ## run headless on port 8100
	$(BIN)/$(PIECE) serve

mcp:  ## serve agents over MCP on stdio
	$(BIN)/$(PIECE) mcp

conventions:  ## check this repo against the Ops OS conventions
	@if [ -f ../relay/tools/check_conventions.py ]; then \
		$(BIN)/python ../relay/tools/check_conventions.py . --report; \
	else \
		curl -fsSL https://raw.githubusercontent.com/areed145/relay/main/tools/check_conventions.py \
			| $(BIN)/python - . --report; \
	fi
