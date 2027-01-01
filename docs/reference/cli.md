# Command line

```
dispatch [-c CONFIG] [--url URL] [--person NAME] [--tab TAB] [--no-splash]   # the terminal console
dispatch [-c CONFIG] serve | mcp | demo | check
```

With no command, `dispatch` opens the [terminal console](console.md) on the Dispatch at `--url` (default `$DISPATCH_URL`, else
this machine's port in the config), with `DISPATCH_TOKEN` as its token. It needs the `tui` extra.

| Option | Means |
|---|---|
| `--person kate` | Who you are, when the token doesn't say (default `$DISPATCH_PERSON`) |
| `--tab cases` | Open on that tab: `home`, `work`, `cases`, `on_call` or `processes`. `triage` opens Cases with only those to triage |
| `--read-only` | Only show things: offer no actions |
| `--no-splash` | Skip the banner |

| Command | Does |
|---|---|
| `serve` | Run the triggers, the pager and the sweep, and serve the terminal console at `/`, the web page at `/web` and the [HTTP API](api.md). `--host`, `--port` |
| `mcp` | Run the [MCP server](mcp.md). `--transport stdio` or `http`, `--host`, `--port` |
| `demo` | Open and close a case from a made-up alert, in memory |
| `check` | Load the config and list its processes, triggers and routines, with when each routine opens a case next |
