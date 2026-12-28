# HTTP API

`dispatch serve` serves the API and the [consoles](console.md) on port 8100. With any [kind of token](configuration.md#who-is-calling)
set, every route except `/healthz`, `/`, `/web` and `/terminal/*` needs `Authorization: Bearer <token>`. A running node serves its OpenAPI page at `/docs`.

`person`, `by` and `actor` below say who is asking. Leave them out when the token says so: a caller's own token or a
person's sign-in. A name that isn't the token's is refused with `403`.

| Route | Does |
|---|---|
| `GET /` | The [terminal console](console.md), or a redirect to `/web` when it is off or not installed |
| `GET /web` | The [web page](console.md#the-web-page) |
| `GET`, `POST /terminal/session`, `/terminal/ws` | How the console's page signs in and runs; not for other callers |
| `POST /cases` | Start a case: `process`, `title`, `entities`, `data`, `priority`, `key`, `queue`, `assignee` |
| `GET /api/projects` | The projects this Dispatch has work of, its own first: `name` (the namespace in Lattice), `sites`, whether it is an `exercise`, `own`, how many cases are `open` (not those put off or shelved), and how many of those are `urgent`: of the highest priority, or still in triage. `/cases`, `/work`, `/queues`, `/handovers`, `/api/on-call` and `/api/processes` take `?project=` to give one project's |
| `GET /cases?state=&process=&entity=&triage=&decision_owed_by=&retrospective_owed_by=&site=&project=&limit=` | Cases, newest first, with the copies a hub has of [other sites' cases](../explanation/sites.md) (`copied`: the `site`, whether it is `reachable`, when it was last `heard`); an open one's `loss` is what its open alerts are losing now, a `value` and a `unit`; `triage=pending` for the triage queue. `entity` finds cases about it, and cases that hold an alert about it. `decision_owed_by` finds those that closed by themselves before that person said what they decided, and `retrospective_owed_by` the big ones that person hasn't looked back on |
| `GET /cases/{id}` | One case with its `tasks`, all the `steps` it goes through and what its process is `about`, `history`, `alerts` (each with its `title`, `entities`, `state` and how it `joined`: `opened`, `repeated`, `grouped`, `same` (one alarm, seen two ways) or `merged`), `impact` (what Lattice says is downstream), `impact_truncated` (whether there is more than it lists) and `pages` (why each went out, who was `paged`, and how it ended), and its `decisions`. A task's `decision` is set while the task can't be done without one, with the `options` to choose from. A task's `mark` is something its holder should know, such as a command that wasn't approved in time. `aside`, on the case and on each open task, is set while nobody is paged about it: its `kind` (`shelved` or `deferred`), `until`, `by`, `reason`, `limits` and `case_id` (none when a person shelved the alarm itself). `deferral` is its repair that is put off, also while another alarm makes the case loud, with the alarms that `still_ring`. `retired` lists what it is about that Lattice no longer has: `id`, `name`, `kind`, `at`, and `by` and `why` when a person retired it |
| `PATCH /cases/{id}` | Change priority, `close` with an outcome, or `cancel`. With `decision` it says what was decided at the same time; 409 when the process requires one and the case has none |
| `POST /cases/{id}/decisions` | `{"by": ..., "decided": ..., "why": ..., "options": [...], "evidence": [{"kind", "source", "ref", "text"}]}`: say what was [decided](../explanation/cases.md#decisions), also on a case that has ended. `why` is needed unless `decided` is one of the open step's options. 409 for an agent |
| `GET /decisions?entity=&case_id=&process=&limit=` | What was decided before, newest first |
| `POST /cases/{id}/retrospective` | `{"by": ..., "lesson": ..., "why": ..., "follow_ups": [...]}`: [look back](../explanation/cases.md#retrospectives) on a case that has ended. Only `lesson` is needed. Each follow-up opens a case for who wrote it. Answers the case, with its `retrospective` and the `facts`. 409 while the case is open, and for an agent |
| `POST /cases/{id}/retrospective/skip` | `{"by": ..., "reason": ...}`: say that a big case has nothing to teach. 409 when nobody is asked about it |
| `GET /retrospectives?entity=&case_id=&process=&limit=` | What was learned before, newest first, one for each case |
| `GET /api/measures?days=` | [How well](../explanation/measures.md) alarms and cases were handled in the last `days` (7, up to 90) |
| `GET /api/retrospective-rule` | Which cases are big: the `rule` in use, the config file's `own`, whether it was `changed`, `at`, `by`, and the `version` to send back |
| `PUT /api/retrospective-rule?version=&dry_run=&by=` | `{"priority", "lasted", "alerts", "unconfirmed"}`: say which cases are big, in place of the config file. `{}` asks about none. 409 when someone changed it since, and for an agent |
| `DELETE /api/retrospective-rule?version=&by=` | Go by the config file again |
| `POST /cases/{id}/accept` | `{"person": ...}`: take a case out of [triage](../explanation/cases.md#triage); 409 if it isn't in triage. A triage step that waits for a decision stays open, claimed by them |
| `POST /cases/{id}/decline` | `{"by": ..., "reason": ...}`: close a case in triage as not a real problem |
| `POST /cases/{id}/merge` | `{"by": ..., "into": <case id>}`: close a case in triage into another open case. When that one's repair is deferred, this one's alarms are out of service with it only if `by` holds `deferral.approve_by` |
| `POST /cases/{id}/shelve` | `{"by": ..., "until": ..., "reason": ...}`: [shelve](../explanation/shelving.md) the alarms that opened a case, so that nobody is paged about it until then. 409 for longer than `shelving.longest`, for an alarm that is never shelved, when no alarm with a name opened the case, and for an agent |
| `POST /cases/{id}/defer` | `{"by": ..., "due": ..., "reason": ..., "limits": [...]}`: [put its repair off](../explanation/shelving.md#deferring-a-repair). Again: change that. 409 while it is in triage, for longer than `deferral.longest`, for anyone without the role `deferral.approve_by`, and for an agent |
| `POST /cases/{id}/resume` | `{"person": ...}`: take a deferred or shelved case up again now |
| `GET /shelved?ended=` | The alarms that are shelved, the first to come back first: `alarm`, `entity`, `title`, `reason`, `by`, `until`, how many `times` it went off meanwhile and how many of those are still `on`, the `case_id` it was shelved from, the `deferral_id` it is out of service for, and the `site` it is shelved at (none for every site worked here). `ended` adds those that are back, with `why` |
| `POST /shelved` | `{"by": ..., "alarm": ..., "until": ..., "reason": ..., "entity": ..., "title": ..., "site": ...}`: shelve one alarm by its name, only on `entity` and only at `site` when given. 409 as for a case, and when another Dispatch works the `site` |
| `POST /shelved/{id}/return` | `{"person": ...}`: return it to service now. 409 for one that is out of service for a deferral |
| `GET /deferrals?ended=` | The repairs that are put off, the first due first: `case_id`, `title`, `reason`, `limits`, `by`, `due`, the `alarms` out of service for it, and those that `still_ring` |
| `POST /cases/{id}/message` | Send a named message into a running case, such as `cleared` |
| `GET /work?for=<person>&roles=` | What's waiting on someone (or `agent:<name>`); the caller when `for` is left out |
| `GET /api/me` | Who this request is from: `name` (null if the token doesn't say), `kind`, `roles` held now, `may` |
| `GET /api/on-call?role=&at=` | Who holds each role now (or at `at`): `role`, `people`, `source` (`override`, `rota` or `role`), `until` and `next`. See [On call](../explanation/paging.md) |
| `GET /api/on-call/overrides` | Overrides that haven't ended |
| `POST /api/on-call/overrides` | `{"role": ..., "person": ..., "by": ..., "ends": ..., "starts": ...}`: put someone on for a while, from now unless `starts` is given. Times carry their offset |
| `DELETE /api/on-call/overrides/{id}?by=` | Take an override away |
| `GET /api/setups`, `GET /api/setups/{site}` | What each site adds to this node: `site`, `at`, `by` and the `setup` as it was sent, with the `namespace` of its [project](../how-to/set-up-a-site.md#several-projects-on-one-node) if it names one |
| `PUT /api/setups/{site}?dry_run=&by=` | Set a site up, or change it, without a restart. See [Set up a site](../how-to/set-up-a-site.md). Answers `{"site", "changed", "names", "warnings"}`; `dry_run=true` only checks. 409 when a name is taken or open cases need what it drops, 422 when it doesn't load |
| `DELETE /api/setups/{site}?by=` | Take everything a site added away. 409 while open cases run its processes |
| `GET /api/triggers?subject=` | The triggers a recipient rule can name, or those that open a case on `subject` (`sigint.lake.alert.opened`): `name`, `open`, `when`, `process`, and `to`, whose queue its case goes to when no rule says otherwise (null when its first step names a `person`). `alarms` says the same of each alarm with a [process of its own](../explanation/triggers.md), and `areas` lists each `place` whose alarms go `to` [a role of its own](../explanation/triggers.md#who-hears-by-where-it-is) |
| `GET /api/recipients`, `GET /api/recipients/{alarm}` | [Who hears about single alarms](../explanation/triggers.md#who-hears-about-one-alarm): `alarm`, `version`, `at`, `by` and the `rule` |
| `PUT /api/recipients/{alarm}?version=&dry_run=&by=` | Say who hears about one alarm: `{"trigger", "to", "quiet"}`. Without `version` it only adds; a change names the version it changes. Answers `{"alarm", "changed", "version", "warnings"}`. 409 when someone changed it since, 409 for an agent too. 422 when nobody would hear |
| `DELETE /api/recipients/{alarm}?version=&by=` | Take a rule away: the trigger and its process say who hears again |
| `GET /api/standing-rules`, `GET /api/standing-rules/{id}` | The page rules and triggers of the config file and the setups, by `page:<name>` or `trigger:<name>`: [what each says now](../explanation/triggers.md#changing-a-rule-from-a-file-or-a-setup) (`on`, `to`, `quiet`, `title`, `message`), its `own` words, the `site` that brings it (null for the file), what it starts on (`match`, `when`), `named`, the event's field that says who hears before `to` does (null for most), for a trigger its `process` and the `alarms` with one of their own, what a change `can` say, the `change`, `version`, `at` and `by` |
| `PUT /api/standing-rules/{id}?version=&dry_run=&by=` | Change one: `{"on", "to", "quiet", "title", "message"}`, in place of the change before. What is left out stays the site's. `version` is needed, 0 when nobody ever changed it. Answers `{"changed", "rule", "warnings"}`. 409 when someone changed it since or for an agent, 422 when nobody would hear or it can't be changed that way |
| `DELETE /api/standing-rules/{id}?version=&by=` | Put one back as the site has it |
| `GET /queues` | Unclaimed tasks per queue |
| `GET /api/sites` | At a hub, each site whose own Dispatch works its cases: `site`, `reachable`, when it was last `heard`, and `problems` with what the hub sent. A change to such a case goes to that site, and is `503` when it can't be reached (nothing was changed) or `504` when it stopped answering (it may have been done) |
| `POST /tasks/{id}/claim` | `{"person": ...}` |
| `POST /tasks/{id}/release` | `{"person": ...}` |
| `POST /tasks/{id}/handoff` | `{"by": ..., "person" \| "queue" \| "agent": ..., "note": ...}`. A queue or an agent has it at once, and a queue that no role, process, trigger or escalation here names is refused (`404`), unless people [sign in](../how-to/sign-in.md); a person is offered it (the task's `offer`) and accepts by claiming it. See [Handover](../explanation/handover.md) |
| `GET /handovers?for=&state=&limit=` | Handovers, newest first. `for` keeps those someone offered, was offered or accepted. `state` is `offered`, `accepted`, `declined`, `withdrawn` or `lapsed` |
| `GET /handovers/draft?for=` | What someone would hand over now: `cases`, `tasks`, `commands`, a first `note`, who is `next`, what is `queued` for their roles, and what is [set `aside`](../explanation/shelving.md). Nothing is stored |
| `POST /handovers` | `{"by": ..., "person" \| "role": ..., "note": {"summary", "watch", "unusual"}, "scope": {"cases", "tasks", "commands"}}`: offer it. Everything they have, without a `scope` |
| `GET /handovers/{id}` | One handover, with each command's `state` (`waiting`, `moved` or `refused`), what was `skipped`, and any `problems` |
| `POST /handovers/{id}/accept` | `{"person": ...}`: take it. 409 unless it is offered to them |
| `POST /handovers/{id}/decline` | `{"by": ..., "reason": ...}` |
| `POST /handovers/{id}/withdraw` | `{"person": ...}`: take your own offer back |
| `POST /tasks/{id}/complete` | `{"by": ..., "result": {...}}`; the result must fit the task's form. An agent or a service gets a `409` for a step a person has. `decision` (`decided`, `why`, `options`, `evidence`) is needed while the task's own is set |
| `GET /api/processes`, `GET /api/processes/{name}` | A process with the `steps` that new cases follow, its `version`, whether a person `can_change` it, and the triggers it is `started_by` (each with the only `alarms` it starts it for, or null for every alarm without a process of its own). `changed` says who [changed it on a screen](../explanation/processes.md#changing-one-on-a-screen), with the site's own steps; `draft` has steps nobody follows yet, and the `problems` that keep them from being turned on |
| `PUT /api/processes/{name}?version=&dry_run=&by=` | Change its steps: `{"steps": [...], "stage": "draft" \| "on"}`, all of them, naming the version it changes (0 for one nobody has changed). Answers `{"process", "changed", "version", "problems", "warnings"}`; `dry_run=true` only checks. An agent may keep a draft and nothing more, and not in place of a person's. 403 for an agent's own token with `on`, and for a person or service without `setup`. 409 when someone changed it since, when a person's draft is in an agent's way, and for a process that is built in or a plug-in's. 422 when they aren't steps, or when `on` would leave a case waiting for no one |
| `DELETE /api/processes/{name}?version=&draft=&by=` | Go back to the site's steps for the next case, and drop any draft. `draft=true` drops only the draft |
| `GET /api/info` | Site, Relay connection, unsent and refused events, processes and triggers |
| `GET /healthz` | Liveness: 200 while it can answer. `ok` is false, with a `detail`, while an event is refused by its check |

Errors: `404` for an unknown case or task, `409` for work that can't be done as asked (a task someone else
claimed, a closed case, a result that doesn't fit the form), `422` for a malformed request.
