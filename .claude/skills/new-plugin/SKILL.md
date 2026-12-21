---
name: new-plugin
description: Add a plug-in to an Ops OS piece under its entry-point group - a Relay bridge, Dispatch trigger or process, Helm adapter or interlock, Seer provider, Conn panel. Use when asked for a new adapter, bridge, trigger, process, interlock, provider or panel.
---

# Add a plug-in

Anything a deployment adds at the edges is a plug-in under a `<piece>.<things>` entry-point group. The core never
imports a plug-in by name, and nothing about a plant, house or kind of equipment goes in core code.

1. **Find the group and its base.** Read `[project.entry-points.*]` in `pyproject.toml` and the module that loads
   them (often `plugins.py`). Read an existing plug-in in the same group as the model to follow.
2. **Check scope.** Re-read the rules in `CLAUDE.md`. In particular: a Relay bridge translates and never writes to
   equipment; only Helm adapters touch equipment and each must implement `dry_run` without side effects; Seer
   providers never run in tests against a real model.
3. **Write it** in its own module, fully typed, configured from the piece's YAML (secrets as `${ENV_VAR}`), with a
   settings model that refuses unknown keys.
4. **Register it** under the group in `pyproject.toml`, then `make install` so the entry point is visible.
5. **Test it** with fakes: an httpx `MockTransport` for HTTP, and no real equipment, model or historian.
6. **Document it**: a how-to under `docs/how-to/` and its configuration keys in `docs/reference/`, with a sample
   config in `examples/`.
7. Run the `check` skill.
