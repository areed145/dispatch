# MCP server

```bash
dispatch mcp                                  # stdio, for Claude Code or Claude Desktop
dispatch mcp --transport http --port 8101     # streamable HTTP
claude mcp add dispatch -- dispatch mcp -c /etc/dispatch/dispatch.yaml
```

| Tool | Does |
|---|---|
| `list_processes` | Every process, with steps, SLAs and forms, and any draft of its steps |
| `start_case` | Start a case |
| `my_work` | What's waiting on a person or `agent:<name>` |
| `get_case` | A case with its tasks and history |
| `list_projects` | The projects this Dispatch has work of, whether each is an exercise, and how many cases are open there |
| `open_cases` | Open cases, optionally about one entity or of one project |
| `claim_task` | Take a task |
| `complete_task` | Finish a task with a result, and what a person `decided` and `why` when the task asks for it |
| `list_decisions` | What people decided on past cases, optionally about one entity: what, why, on what evidence |
| `decide_case` | Keep what a person decided on a case, open or ended. Only a person may, so it is refused; a person does it over HTTP |
| `list_retrospectives` | What people learned from past cases, optionally about one entity. Writing one is for people, over HTTP |
| `get_measures` | [How well](../explanation/measures.md) the last `days` of alarms and cases were handled |
| `hand_off_task` | Put a task in a queue or give it to an agent, whoever has it, such as when its assignee is away. Offering it to a person is for people, over HTTP |
| `send_message` | Send a named message into a running case |
| `who_is_on_call` | Who holds each role now, until when, and who is next. Overrides are a person's to make, over HTTP |
| `draft_handover` | What a person would hand over now, and who is on next |
| `list_set_aside` | The alarms that are [shelved and the repairs that are deferred](../explanation/shelving.md), with their limits, and the `changes` that wait for [a second person](../explanation/shelving.md#a-second-person). Doing either is for people |
| `list_routines` | [What starts by the clock](../explanation/routines.md): when each opens a case next, and whether the last one is still open |
| `list_visits` | [Who has said that they are out at a place](../explanation/visits.md), and whose check-in is late. Saying that somebody is safe is for people |
| `who_is_at_case` | Who has said that they are where a case is, and why somebody may be missing from that |
| `list_handovers` | [Handovers](../explanation/handover.md) with their notes. Offering and accepting are for people, over HTTP |
| `list_notes` | What people [noted](../explanation/cases.md#notes-and-reminders) on a case, on a thing or on the shift and isn't done, all or one person's. Writing them is for people |
| `triage_queue` | Open cases waiting in triage, oldest first |
| `accept_case`, `decline_case`, `merge_case` | Triage a case. Only a person may, so these are refused; a person does it over HTTP |

Over HTTP, once [`http.callers`](configuration.md#who-is-calling) is set, each agent needs its own token and is recorded
under that token's name. Without callers it takes no token at all, so it listens on this machine only, with or without
`sign_in`. Then, and over stdio, a caller is recorded as an agent whatever name it gives: `kim` becomes `agent:kim`. What only
a person may do is refused.

At a hub, `get_case`, `open_cases`, `my_work`, `triage_queue` and `list_decisions` include the copies of [other sites'
cases](../explanation/sites.md). Changing one takes the HTTP API, which passes it on, or the site's own server.

An agent that works tasks, such as Seer, polls `my_work("agent:<name>")`, claims a task, and completes it with its
answer as the result.

## From another machine

Over HTTP it answers only this machine, unless `--host` says otherwise. It doesn't start on another address without `http.callers`, because it would let anyone in who reaches it:

```bash
dispatch mcp --transport http --host 0.0.0.0 --port 8101
```

Each agent sends its own token from `http.callers`. A site with a [gateway](https://areed145.github.io/relay/how-to/a-name-for-each-piece/) can give the server a name there.
