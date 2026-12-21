#!/usr/bin/env bash
# Runs once when the dev container is created. Written by relay/tools/sync_devkit.py; change it there, not here.
#
# The container mounts the folder that holds this repo at /workspaces, so the other Ops OS repos cloned beside it
# are there too. In a codespace nothing is beside it, so this clones the other six.
set -euo pipefail
sudo chown -R vscode:vscode /home/vscode/.claude 2>/dev/null || true

if [ "${CODESPACES:-}" = "true" ]; then
  for piece in lattice relay sigint dispatch helm seer conn; do
    [ -d "/workspaces/$piece" ] || git clone --quiet "https://github.com/areed145/$piece.git" "/workspaces/$piece" || true
  done
fi

make install
if grep -q '^\[tool\.ruff' pyproject.toml; then
  pre-commit install --install-hooks || echo "pre-commit hooks not installed; run 'pre-commit install' later"
else
  echo "pyproject.toml doesn't configure ruff yet, so pre-commit hooks are not installed."
fi
echo
echo "Ready: 'make check' runs lint, types, tests and docs; 'claude' starts Claude Code."
if [ -f /workspaces/relay/tools/sync_devkit.py ]; then
  python3 /workspaces/relay/tools/sync_devkit.py --workspace >/dev/null && echo "All seven repos at once: open /workspaces/ops-os.code-workspace."
fi
