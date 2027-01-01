# Command line

```
dispatch [-c CONFIG] [--url URL] [--person NAME] [--tab TAB] [--no-splash]   # the terminal console
dispatch [-c CONFIG] serve | mcp | demo | check | rebuilt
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
| `rebuilt` | [After the store was put back from a backup](#after-a-backup-was-put-back): page nobody for a while about what they may have answered since |

## After a backup was put back

The store is as old as the backup, so steps that somebody did since are open in it. Before `serve`, run

```
dispatch rebuilt --stopped 2027-01-01T14:05-06:00
```

with the time at which the old Dispatch stopped. For an hour (`--wait`), nothing that began before then is late or pages anyone,
also when a site sends it again. What began later pages at once, also when it joins one of those
cases, and so does the next step once somebody, or an agent, did one of theirs. Somebody who is late to check in is never kept quiet. The command prints the open cases it is about, as JSON, to go
through and close where the work is done. `dispatch rebuilt --done` ends the wait early. What is still open then pages as it
always did.
