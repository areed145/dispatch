# Changelog

All notable changes to Dispatch. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- What takes two people to put out of service (areed145/relay#748): `second_person` in the config file or a site's setup lists alarms, standing rules and
  processes. Shelving or putting off a listed alarm, turning its rule off or making it quiet, other steps, and a setup that does so wait until somebody else
  agrees. What was agreed says who, why and until when, and ends by itself. `GET /waiting-changes` with `agree` and `turn-down`, `work.change.*` and the fields
  `agreed_by`, `second_person`, `longest` and `weakened` are new. Without such a list nothing changes.
- `GET /api/cards?entity=<id>` has the open and past cases about a thing, and with `inside` those about what is in it, as cards that any screen can draw
  (areed145/relay#32).
- `dispatch rebuilt --stopped <when>` after the store was put back from a backup (#211): for an hour nobody is paged about what began before the old
  Dispatch stopped, and it lists those cases to go through.
- A real person can take a seat in an exercise (#209, areed145/relay#745): whoever puts themselves on call for one of its roles hears its pages for as long as that
  lasts. Nobody else can turn that on for them. A caller for exercises can end an override of a role that is only its sites'.
- The console's project picker shows a project's label where there is one, and its name where there isn't (areed145/relay#798). The file is Relay's, the same in every piece.
- This node's own site can go by Badge's list too (areed145/relay#752), which has the real people who can sign in. Somebody whose account is off or gone is no
  longer paged or given work, and a step can't be handed to a name that nobody has, also with `sign_in` (#192).
- A bad reading on a round opens a case of its own (areed145/relay#786): `findings` on a step says what a field of its form must not be, by `low`, `high` or
  `bad`, and the case to open. The same one on the next round is counted on that case while it is open. A case's detail has `found`. Where a hub shows another
  site's work, update the hub first.
- Work that starts by the clock (areed145/relay#784): `routines` in the config file or a site's setup open a case at a time of day, on days of the week or
  every so many days, weeks, months or years, by the site's own clock. `GET /routines` and `list_routines` in MCP say what comes next. Nothing starts by the
  clock without one.
- The things of a routine or a finding can be named by a reference, such as `element=northfield/NCS-A` (#200), as a site's setup doesn't know Lattice's ids.
- A routine with `each: true` opens a case of its own every time, as for a daily report, also while the last one is open (areed145/relay#789). `{date}` in a
  routine's title is the day it is for.
- The lake's config says when the air filters at both homes are due (#198), and a routine in a config file can be for another `site` that the node works.
- A site can go by Badge's list of who acts there (areed145/relay#755): `badge.url` and `badge.sites`. A setup or a hand-off can't name somebody who isn't on
  it. Somebody switched off gets no work or pages, and their steps go back in the queue. Dispatch keeps a copy, so nothing waits on Badge.
- `dispatch mcp --transport http` takes `--host` (areed145/relay#738), so that agents on other machines can reach it. It doesn't start on an address open to
  others without `http.callers`.
- Several teams can work one case at the same time (areed145/relay#579): a `branch` on a step. Branches that stand together open together, each step with its own
  queue, time limit, page and escalation, and the step after them waits for all of them. An open task says which other teams' steps the case waits for (`beside`).
  Where a hub shows another site's work, update the hub first.
- An option can be unsafe while an alarm is on (areed145/relay#671): `unsafe_while` on a step's decision names the alarms and why. The open task then has
  `unsafe`, and such an option is only taken with a reason. Where a hub shows another site's work, update the hub first.
- A caller can read one project's cases and nothing else (#173): `cases_of: home` on an entry of `http.callers`. It gets that project's cases, what was
  decided on them, and steps given to it there. Any other route is refused, and another project's case isn't there for it.
  A `cases_of` or `exercises` with nothing after it is refused when Dispatch starts, since it would be no limit at all.
- A caller can be for exercises only (#174): `exercises: [site, ...]` on an entry of `http.callers`. It sees and works what is at those sites, and may
  set up only those. A command that a case of an exercise asks for says `exercise: true`, which needs Helm's #103, so update Helm first.
  An exercise isn't taken away while its cases are open. What an exercise's site says on Relay about another project opens, clears and pages nothing.
- An alarm that has no case can be put off until a day (areed145/relay#580): `POST /shelved` with an `entity` takes an `until` past `shelving.longest`, up to
  `deferral.longest`, from whoever may defer a repair. Its reason is a note on that thing, which reminds them when the time is up.
- Notes and reminders (areed145/relay#580). A person keeps a note on a case, on a thing that has no case or on the shift, and can say when to be reminded: `20m`, `15:00`, `Friday`, or a date. A page
  reminds them, or whoever took their shift over: a handover lists the notes, and accepting it takes them. `.` in the console, `/notes` and
  `/cases/{id}/notes` in the API, `list_notes` in MCP. A page about a note on the shift has `about: note`. Load Dispatch's kinds at the hub first.
- With `notes.night` (such as `22:00-07:00`) a reminder waits for the morning, unless its person chose the time (#178).
- A case can stay open until what it took down is back (areed145/relay#578). A power dip's alarm cleared in seconds, its case closed, and the wells it
  shut were nobody's case. With `back_for: 15m` on a trigger and `sigint.url`, Dispatch asks Sigint how things are, says on the case how many are back and
  names the rest (`recovery`), closes it once all have been back that long, and puts an alarm of one of them on the same case. A person can close it
  sooner and says why (`close_anyway`). After `back_within` with nobody on it, a step opens. Off unless a trigger asks. Needs Sigint's `POST /ops/recovery`.
- A step that asks for a decision can say what each option takes, costs and how often it works (`estimates`, with `worth` for what the loss is worth), so
  that Seer can compare them (areed145/relay#635). `opens` names the later step that an option opens, in place of the next one.
  Where a hub shows another site's work, update the hub first: an older one can't read a step with these.
- Who is out at a place, and who is late to check in (areed145/relay#577). A person says where they are and until when, or somebody who hears them does.
  They are reminded when a check-in is due, and one that is missed opens a case that pages somebody else. `GET /cases/{id}/visits` lists who has said that they are
  where a case is. `GET /visits`, `/visits/sites`, `POST /visits`, `/visits/{id}/check-in` and `/end`, the MCP tools `list_visits` and `who_is_at_case`, and
  `visits` in the config or a site's setup, without which a site keeps none.
  At a site that is an exercise, nobody else can say that a real person is out, so no reminder about it rings their phone.
- An alarm that is still on when a person closes its case is heard again (#153). After `again` on its trigger, an hour unless the site says
  otherwise, it opens a case and pages, and the two cases name each other (`again_of`, `again_as`). `still_on` on a case, and on the task whose end closes
  it, says so beforehand, and the console offers to set the case aside instead. `stay_closed` with a reason closes it for good.
- A page rule can leave out who can't answer it (#146): `not_to: {person: data.requested_by, unless: {data.own_approval: true}}` on a page to
  approve a command. It rang the supervisor on shift about the command they had asked for themselves, which Helm lets nobody approve. Now it
  goes to somebody else on call, else to those who have the role and are off, else it tells them that nobody can. Needs Helm's #99.
- One project at a time (areed145/relay#552). Where one Dispatch has several, `N` in the console picks one, or all of them, from a line at the top of each
  tab. It opens on the node's own, and says when another that is real has an open case. `GET /api/projects` and the MCP tool `list_projects`
  list them, and cases, work, queues, handovers, on-call roles and processes take `project=`.
- Each message about a case says the `site` the case is at (areed145/relay#559), so that Relay shows it in that site's project. Its subject has only the site
  whose Dispatch says so.
- A late knock-on of a failure that is just over needn't open a second case (areed145/relay#542). With `settle: 15m` on a trigger that has
  `group_by`, it waits until that long after its root's case closed, and opens a case only if it is still on. Off unless a trigger asks.
- Somebody made up for an exercise can't act on what is real (areed145/relay#493). Dispatch refuses them a real project's cases, steps,
  handovers, shelving, on-call overrides, rules and processes, and says why. Those whom the config file or a real site names may do both,
  and `taking_part` makes nobody real. Follow-ups of an exercise's case are part of the exercise.
- A setup can say that its project isn't real (areed145/relay#455): `exercise: true`. Its cases and pages say so, and its pages make no sound
  except for the people in `taking_part`. It needs a namespace that nothing real is in. Load Dispatch's kinds at the hub first.
- A site's setup says which project the site is part of (areed145/relay#451): `namespace`, the Lattice namespace with its things, the
  node's own when left out. A trigger or page rule hears only what is about a site of its own project, so an alarm at one opens no case
  and pages nobody in another. Areas, impact and `{thing}` are asked for in that namespace. A node whose setups name none works as before.
- A case says when a thing it is about is retired in Lattice, by whom and why (areed145/relay#381): `retired` in `GET /cases/{id}`, a line on the
  case, and a `case.message` in its history. A person closes such a case. The end of its last alarm no longer does, since Sigint ends the alarms of what is retired. The note
  goes away when the thing is back.
- A case says what is being lost while its alerts are open (areed145/relay#350): `loss`, a `value` and a `unit`, added up over the things
  they are about. It comes from `data.loss` on the event, or where the trigger's `loss` says. It never changes the priority.
- One alarm that two systems raise is one case (areed145/relay#347). With `group_by`, an alert that names another in `same_as` joins the
  case that one is in, with no `window` and also when the alarm is `apart`. It is listed there as `joined: same`, isn't counted as a
  knock-on on the page, and doesn't get a case again when a person declines the first. `same_as` on the trigger says where the event
  has it, by default `data.same_as`.
- A person can shelve one alarm for a while with a reason, or defer a case's repair until a date with the limits that hold meanwhile
  (areed145/relay#54, areed145/relay#68). Neither pages nor runs late until then, and both end by themselves: an alarm that is still on
  opens its case, and a deferred repair escalates. `POST /cases/{id}/shelve`, `/defer` and `/resume`, `/shelved`, `/deferrals`, the MCP
  tool `list_set_aside`, and `shelving` and `deferral` in the config. A handover lists both.
- `GET /api/measures` and the MCP tool `get_measures` say how well the last days of alarms and cases were handled: the time to accept
  and to decide, what ended with nobody accepting it, late steps, pages and handovers (#113).
- A page rule can say `{thing}`: the name Lattice has for what the event is about, so a page to approve a command says which equipment
  (#120). It is the id when Lattice has no name for it or can't be asked. It needs `lattice.url`.
- A step can ask Helm for a command and wait for it (areed145/relay#225): `command` on a step, with its `action`, `params`, `target`, `reason`,
  `otherwise` and `close`. Helm decides as always. The case moves on once Helm saw the command take effect, and otherwise goes to another step
  or stays with a person, saying who said no and why. Update Helm first: one that doesn't know
  `key` yet is never asked, because asking again could switch something twice.
- A page rule can page the person an event names: `person: data.placed_by`, such as whose hold for work on equipment someone else lifted
  (#100). Its `to` hears when that names nobody here. `GET /api/standing-rules` gives the field as `named`.

### Fixed

- A case can't be started for a person that nobody here has (#192). `assignee` in `POST /cases` took any name, and the work then waited for nobody.
- The terminal console no longer fails when an answer comes after its panes are gone, as when it is closed while it still reads (#177).
- A step that opens while nobody has its case, and names no role, goes to a role that somebody holds and pages them (#189). It opened in the queue `default`, where
  nobody was paged. So does a command's step that comes back to people.
- A step that is handed back reaches somebody who can be paged (#188). One that names no role went to the queue `default`, and where nobody holds that nobody was paged. It now goes to a
  role that somebody holds, first one that the case's steps went to before, and pages them. So does a step that is put in `default` by name.
- An alarm about something that came back less than `back_for` ago joins the case that waits for it, rather than opening its own, and that
  case doesn't close while it is on (#182).
- The lake's cold-kitchen steps no longer write out the alarm's limit, which is set in Sigint (#160).
- A page about a made-up shift handover is marked as an exercise's, like the page about its case (#147), and a late one goes to `escalate_to` only
  when the exercise has that role itself. A handover with any real work in it is a real one.
- `{site}` in a page rule's words is the site the event is about (#148). On a node that works for several, the page about a command at an
  airport named the node's own site.
- The automatic review of a pull request waits for the agents it starts, and no longer ends with nothing reviewed (areed145/relay#427).
- A page that told someone about a step of theirs, new or late, is taken off their phone without a sound once the step is done, released
  or handed on, or its case is over (#82). It stayed there. A page about several late steps says which are left.
- After a restart, a page that Relay refused rings again by itself (#82). Another about the same case that had already arrived rang with it.
- A case that a person shelved or deferred stays quiet when another system sees an alarm that is on in it too (`same_as`, #130). It got
  loud and paged. The second way still rings when its own alarm is under `shelving.never`, or when it is more urgent. When a person
  declines a shelved case, a second way that waits on the shelf is declined with it, and otherwise it comes back to the case that has its
  alarm, not to the one it was shelved from.
- A case that affects more than the 500 things Lattice lists says so, as `impact_truncated` on the case and in `work.case.opened`
  (areed145/relay#349). It said 500, as if that were the count.
- A page about another site, such as one that went quiet or is running out of room, says "At" that site. It said "At" the hub that
  noticed (#59).
- Accepting a case whose first step waits for a decision gives that step to whoever accepted, also when somebody else had claimed it to
  have a look (#121). It stayed with them. Somebody the process or the case names still keeps it.
- When Dispatch refuses its config, the error names the setting and no longer repeats its value, which can be a token (#122).
- Dispatch doesn't start when the config file it was given isn't there (areed145/relay#422). It ran on its defaults, without the token the
  file asks for. The image names `/etc/dispatch/dispatch.yaml`: to run it without a file, set `DISPATCH_CONFIG` to nothing.
- A step keeps what became of its command, also when the alarm cleared and closed the case first (#124). Dispatch looked at Helm once more
  and stopped, so the step could say `confirming` for good, whether the command then worked or not.
- Over MCP a caller without a token is an agent, whatever name it gives (#117). One that gave a person's name could accept, decline or merge a
  case, or make a decision, as that person.
- What was learned from a big case is asked of whoever had it as it closed (#114). It went to who had an earlier step, or to who was on call
  when nothing was done yet.
- The step after an agent's late one goes to whom the alarm's recipient rule names (#74). An agent's step that ran late and moved to
  people counted as their first, so the next one went where the process says. A step that people hand to an agent still counts as theirs.
- Dispatch no longer loses a request to Helm or Lattice now and then (#106). It lets an idle connection go before the
  other piece does, so a request can't go out just as that one hangs up.
- Accepting a case no longer gets around the decision it needs (#90). A triage step that waits for one stays open with whoever
  accepted, where it was finished, and closed a case with only that step. Such a step doesn't reach an agent either: one can't
  claim it, a case started for an agent puts it in the default queue, and `escalate_to` doesn't move it to one.
- Dispatch won't start with a secret such as `"p-${NAME}"` or `"${NAME:-}"` (areed145/relay#231). A variable has to be the whole
  value: with anything around it, the text in the file was taken as the secret. `nats.password` and `nats.token` read
  the environment too (areed145/relay#227), and one whose variable isn't set is an error. So does `lattice.token`, which was
  sent to Lattice as that text.
- An alarm more urgent than the open case it joins rings whoever has the case's step, else whoever was paged for it, else a role
  of the case that someone holds. It only raised the case, so once somebody had accepted it nobody heard (areed145/relay#340).

### Changed

- The roadmap page leaves what runs at the lake to Relay's roadmap, which keeps it for every piece (areed145/relay#653).
- What checks a person's sign-in is now `id_token.py`, the same file in every piece, copied from Relay's developer kit (areed145/relay#416).
  Who gets in, and what they may do, is as before.
- The review check on a pull request fails when nothing was reviewed and warns when it was only skimmed, and the drills job runs every drill in Relay's `drill/`
  (areed145/relay#406). It prints how
  the review ended, in the review's own words (areed145/relay#419).
- An agent or a service can no longer finish a step that a person has (#34). Any person still can, and can hand it off, so that work
  goes on while its holder is away. `work.task.completed` and `work.task.handed_off` then say who had it (`assignee`).
- What a decision says about the steps it came under is labeled *steps*, in the terminal console, where it said *playbook* (#102).
- The files every piece's terminal console shares are Relay's latest: a console can open with a person's own sign-in
  (areed145/relay#368). Nothing here uses it yet.
- The files every piece's terminal console shares are Relay's latest: a console can have the browser keep a line of text
  (areed145/relay#339). Nothing here uses it yet.
- The project pages say what is built and what is on at the lake house (areed145/relay#290).
- The terminal console's Home starts with what needs a look, without the banner, and a click or tap on a line opens the tab that has its
  rows. The footer has only the keys the highlighted row takes, and a column with nothing in it isn't shown (#85).
- The terminal console has 5 tabs instead of 8: Home, My work, Cases, On call and Processes. Cases lists what waits for triage first,
  and `t` shows only that. On call has the handovers. Queues are on Home. `--tab` and addresses with the old names open the tab
  that has their rows now (#79).
- A step given to an agent can't be turned on from a screen without a time limit of its own and someone it goes to when that
  runs out, so that a person gets it. It was a warning (areed145/relay#226). A step like that in a site's own setup, or in a
  change that already runs, goes on working, and has to be given both when the process is next changed on a screen.
- A case keeps the steps it opened with. A setup or a config file with other steps for a process reached the cases that were
  already open (areed145/relay#224).
- An agent can't change who hears about an alarm or what a site adds, by its own token or as a name it gives. A request that
  names nobody is still let in with the shared token until `sign_in` is on. A config that gives an agent `may: [setup]` no
  longer starts (areed145/relay#222).

### Added

- A trigger can send an alarm to whoever has the place it is in, such as a pumper's route: `areas` names places in a Lattice
  hierarchy and the role that has each. An alarm in none of them, or that Lattice doesn't answer for, goes where the process says
  (areed145/relay#343).
- A big case asks for a short retrospective once it is over (areed145/relay#59): Dispatch writes what happened, and whoever worked it adds
  the lesson, why, and what is left to do, each of which opens a case. `retrospectives` in the config file says which cases are big, and a
  person can change it on a screen; without it nothing changes. `POST /cases/{id}/retrospective` and `/skip`, `GET /retrospectives`,
  `GET`, `PUT` and `DELETE /api/retrospective-rule`, `retrospective_owed_by` on `GET /cases`, an MCP tool, and `b` and `n` in the
  console. New events `work.retrospective.asked`, `.written`, `.skipped` and `.rule_changed`: register the kinds at the hub first. The
  lake's file asks about high-priority cases that lasted an hour, cases with three alerts, and commands that weren't seen to work.
- `apart` on a trigger with `group_by`: alarms that always open a case of their own, such as gas, whatever is failing upstream
  (areed145/relay#340).
- A site can have a Dispatch of its own that works its cases with or without the hub (areed145/relay#351). The hub lists it under
  `sites`, opens no cases and pages nobody for it, keeps a copy of each of its cases (`copied`), and passes answers on. While the site
  can't be reached the hub refuses them. The site names its `hub`, takes the on-call overrides made there for the roles it lists, and passes over an
  agent's step while the hub is silent. New `GET /api/sites` and `site` on `GET /cases`. Before a hub lists a site, give its Relay's
  pager the hub's own `work.<hub>.page.*`, or that site's pages arrive twice.
- What a person decided on a case is kept, with why, the options, the evidence and the playbook step it came under (areed145/relay#52).
  A step can ask for it (`decision`, with `options`), and a process can need one before anyone closes its case
  (`requires_decision`); the lake's alarms do. A case whose alarm clears still closes, and says who has yet to say what they decided.
  Declining and merging are kept as decisions too. `POST /cases/{id}/decisions`, `GET /decisions?entity=`, `decision_owed_by` on
  `GET /cases`, two MCP tools, and `v` in the console. New event `work.decision.made`; register the kind at the hub before this
  Dispatch sends it, and update Conn first or with it: an older Conn can't finish a step that asks for a decision. Steps that a person
  changed on a screen so that they end with an agent are set aside for a process that needs a decision.
- The lake's six common alarms open cases with steps of their own (#87): a cold kitchen, wall power out, the UPS on battery, a door left
  open, a silent kitchen sensor and a house that went quiet. A change that a person made to the steps of `alarm` on a screen
  doesn't reach them.
- The lake's file opens a case, and pages whoever is on call, when a piece of Ops OS stops: the trigger `stopped-pieces` hears
  Relay's `relay.*.piece.stopped` and `.back` (areed145/relay#37). It needs a build with a Relay client that knows those kinds:
  an older one refuses them. Relay pages by itself when Dispatch is what stopped.
- An alarm can start a process of its own (#72): `processes` on a trigger maps an alarm's record to a process, and the rest start
  `process`. `GET /api/triggers`, `/api/standing-rules` and `/api/processes` say which alarms start which, and `GET /cases/{id}`
  has all the `steps` the case will go through and what the process is `about`.
- `GET /api/standing-rules` lists every page rule and trigger that the config file or a site's setup brings. `PUT` turns one off or
  on, and gives a page rule another role or other words, or makes it quiet; `DELETE` puts the site's back. Until now they paged
  people with nowhere to see or stop them. New events `work.rule.changed` and `work.rule.restored`; register the kinds at the
  hub before this Dispatch sends them (#68).
- An agent may keep a draft of a process's steps, so that Seer can write one for a person to check. It can't turn one on, put
  the site's steps back, or replace or drop a draft a person made (#66).
- `PUT /api/processes/{name}` changes a process's steps without the site's setup, as a draft or for the next case, and
  `DELETE` puts the site's back. Steps that would leave a case waiting for no one can't be turned on. `GET /api/processes`
  says who changed what. New events `work.process.changed` and `work.process.restored`; register the kinds at the hub before
  this Dispatch sends them (areed145/relay#224).
- `sign_in.setup` names the roles whose people may say who hears about an alarm and change what a site adds. Nobody who
  signed in could (areed145/relay#222).
- `GET /api/triggers?subject=` lists the triggers that a recipient rule can name, and whose queue each one's case goes to
  without one, so a screen can offer them (areed145/relay#200).
- The lake's config opens a case when a site is running out of room for messages (`relay.*.space.low`) and closes it when it has
  room again. Rebuild the image with `--no-cache` for it, or Docker keeps the `relay-bus` it has, which doesn't know these
  kinds (#58, areed145/relay#235).
- `PUT /api/recipients/{alarm}` says who hears about one alarm, without sending the site's setup (areed145/relay#199). The
  rule belongs to a trigger, so the alarm still opens one case; its first step goes to another role's queue, or with
  `quiet` there is one page without a sound and no case. A change names the version it changes and is refused when someone
  else changed it first. New events `work.recipient.changed` and `work.recipient.removed`.
- `quiet: true` on a page rule, for something to know and not to answer, such as a door that opened: one page without a
  sound and without a case, to the first level only, and none when it is more than 10 minutes old (#47).
- `0` in the terminal console goes to another piece's, in the same browser tab, once `OPS_OS_LINKS` says where the pieces are
  (areed145/relay#193, #45). A phone's key bar has a button for it.
- A site is set up over the API, without a restart (areed145/relay#115). `PUT /api/setups/{site}` takes its processes,
  triggers, roles, rotas and paging in the config file's own shape and replaces what it had; the same one again changes
  nothing, `dry_run` only checks, and `warnings` say what would reach nobody. A shift can name its own `timezone`, so
  two sites' rotas each go by their own clock. A caller needs `may: [setup]`, which is never given unless named. New
  events `work.setup.changed` and `work.setup.removed`.
- A step whose assignee is away can be freed without the HTTP API (#36). `o` on a case in the terminal console hands off
  its open step, whoever has it, and `hand_off_task` puts one in a queue or gives it to an agent over MCP.
  A hand-off to a queue that no role, process, trigger or escalation here names is refused, where a misspelled one lost the step.

### Changed

- A page says what is wrong instead of the case's priority (#48). "Normal at lake since 06:05. Tap to triage." read as if
  all was well; it is now "57 °F at lake, below 60 since 05:50. Tap to respond." when the alert carries a `reading`
  with a unit, and "At lake since 06:05. Tap to respond." when it doesn't. Only a high or urgent priority is named.
  Templates can use `{situation}` and `{urgency}`; `{priority}` still works.
- A trigger or page rule that can't subscribe no longer stops the others and the outbox. It turns `ok` false in
  `/healthz`, says which subject it can't hear, and is tried again with each SLA sweep.

### Fixed

- A site that went quiet, or ran out of room, again within 15 minutes of coming back could open a case that was closed at once, with
  nobody paged. It happened when a person had already ended the first case. An alert's close now belongs to the case it was in, for
  every trigger, and the lake's `quiet-sites` and `low-space` hold a close without a case for only a second (#78).
- A person is paged when a step opens as theirs, unless what they just did opened it. A step after one that was handed on, or after
  an agent's brief, went back to whoever accepted the case, and a step that names a person went to them, with no page until it was
  overdue. The new page template `step` has the words (#76).
- A case's step no longer opens for a role that nobody holds any more because of a recipient rule. The rule's role is looked up
  again when the step opens, such as after an agent's brief, and the process decides when nobody would hear. A node with no
  `paging` section pages nobody, so there the step still waits for the rule's role. A step in an agent's queue by its `role` or
  its trigger's `queue` stays the agent's (#56).
- On Postgres, an alarm with a recipient rule opened no case, so nobody was paged (#63). SQLite, which the lake runs, was fine. A
  pattern written into the SQL is now refused on both, so a test finds the next one.
- A step still open when its case closes, or is cancelled, declined or merged, gets an event of its own,
  `work.task.cancelled`, with who had it and why it ended (areed145/relay#211). Its last event said it was still waiting,
  so a skipped step couldn't be told from an open one. The console's history names the step. Steps cancelled by an older
  Dispatch still have none. Give the hub the new `work.yaml` before starting this version, or it dead-letters these events.
- An empty `DISPATCH_TOKEN`, such as a blank line in an env file, no longer turns off the `http.token` in the config file and leaves the API open (areed145/relay#220). With no token in the file, Dispatch runs open as before.
- A trigger or page rule copied from a site's setup into the config file while Dispatch is stopped handles what arrived
  in between (#40). It got a consumer of its own that began with what is new, because the setup's was kept for the setup.
- Page rules that share a name all page (#41). Only the first did: events for the others were dropped, and the health
  check stayed green.
- A trigger or page rule taken out of the config file, or moved to another domain, and later put back starts with what is new (#33). Its consumer stayed in NATS, so putting it back opened cases for every alarm in between. Dispatch now writes down the consumers it has in `dispatch_consumers` and removes the ones nothing uses. The first start with this version keeps every trigger's place; a trigger that an older Dispatch left behind can still catch up once if it is put back in that same start.
- A trigger whose `open` or `close` changed in the config file reads the new pattern after a restart (#22). Its durable
  consumer kept the old one, so alarms on the new subjects opened no case and nothing said so. The fix is in Relay's
  client (areed145/relay#178), so it needs that version of `relay-bus`.
- A step that waits for someone can be claimed only by them, or by whoever it is offered to on its own (#27). Anyone could take it before its assignee had claimed it. When the assignee is away, hand the step to a queue first (`POST /tasks/{id}/handoff`).
- A page can't be lost silently to an old kinds folder (#24). Dispatch's own kinds ship in the package
  (`src/dispatch/kinds/work.yaml`, moved from `examples/kinds/`) and win over the same ones in `relay.kinds`, so the lake
  no longer mounts them. An event its check refuses is counted as `refused_events` in `/api/info`, turns `ok` false in
  `/healthz`, and is tried again at the next start; a page rings again only if nobody has answered it since.
- A missed deadline reaches someone who can act and says what it is about (areed145/relay#113). `work.task.escalated`
  carries the case's title, the step, its priority and who has it now, and a command that expired marks the step of
  whoever holds it.

- A case's time limit comes from its alarm (relay#112). A trigger's `sla_from` reads the alarm's time to respond (`data.respond_within_s` from Sigint), keeps it on the case as `data._respond`, and makes the steps it names due that long after the case opens, instead of after the process's SLA. `scale` compresses it for drills.
- VS Code picks this folder's own `.venv`: the dev kit no longer sets `python.defaultInterpreterPath` to `${workspaceFolder}/...`, which reported an invalid interpreter in the multi-root workspace, and the dev container writes `/workspaces/ops-os.code-workspace` (areed145/relay#133).
- One ordered life per case (relay#120). A trigger reads its open and close through one durable consumer,
  `dispatch-<trigger>`, in the order Relay stored them, so after a backlog a close no longer overtakes its open and
  leaves the case open forever; a close that still arrives first is held (`hold`, default 15m) and applied when the
  case opens (relay#108). The old consumers' names came from Python's per-process `hash()`, so each restart made new
  ones; the new names are stable. A case holds the set of its alerts (`member`, default `feedback`) and clears when the
  last one clears: a repeat or a merged case's alert keeps it open, and a merged alert's close reaches the case it was
  merged into (relay#99). `work.<site>.case.closed` and `case.message` list the alerts' states.

### Added

- Handovers (areed145/relay#50): a person offers their open cases, steps and waiting Helm commands with a written note,
  and nothing moves until the next person accepts. `/handovers`, the `draft_handover` and `list_handovers` MCP tools,
  `work.handover.*` events, and the `handover` and `helm` config sections.
- Dispatch knows who is calling. `http.callers` gives each agent and service its own token, and `sign_in` accepts a
  person's OpenID Connect sign-in, such as Pocket ID's, with roles from their groups. A verified caller can't act as
  anyone else, `GET /work` and `GET /api/me` answer for whoever is asking, and only a person may triage or change the
  rota. `http.token` reads `${NAME}`, and Dispatch won't start if it isn't set. Off by default (areed145/relay#35).
- On-call rotas (areed145/relay#49): `on_call` in the config gives a role shifts, a rotation or both, on the site's
  clock. `GET /api/on-call` and the `who_is_on_call` MCP tool say who holds each role now and who is next, and
  `POST /api/on-call/overrides` puts someone else on for a while. A role with a rota belongs to whoever is on call, in
  `GET /work` too.
- Paging (areed145/relay#121, areed145/relay#100): with a `paging` section, Dispatch decides who is told that work
  waits and publishes it as `work.<site>.page.*`, addressed to people and already worded, for Relay's notify bridge to
  deliver. Levels climb until someone answers, a burst goes as one page, a knock-on quietly updates its root's page,
  and an alarm that clears before anyone answers becomes a short note (or nothing, with `cleared: drop`).
- One failure, one case (areed145/relay#72). A trigger's `group_by: data.root_entity` folds an alert that names its
  root into that root's open case, within `window`, with no triage, task or page of its own; declining the root gives
  the knock-ons still open a case again. `impact` asks Lattice (`lattice.url`) what a new case affects, keeps it on the
  case and can raise the priority by entity kind. `GET /cases/{id}` lists `alerts` and `impact`, and `GET /cases?entity=`
  also finds the case that holds an alert about the entity.
- The lake's config opens a case when a site goes quiet (`relay.*.site.quiet`) and closes it when the site is back, with how to add it in *Start cases from events* (areed145/relay#110). Needs a Relay hub and relay-bus with site liveness.
- The shared developer kit's work tracking: bug and gap issue forms, a pull request template that links its issue, a Triage workflow that keeps the `needs triage` label honest, a Drills workflow that runs the five drills in `relay/drill/` against each change, and a shorter "Working here" section in `CLAUDE.md`.
- Triage: a trigger with `triage: true` opens cases in triage. A person accepts (it goes live and `accepted` is
  stamped), declines (cancelled as `declined`) or merges it into another open case, over HTTP
  (`POST /cases/{id}/accept`, `/decline`, `/merge`) and MCP. Each decision publishes `work.<site>.case.triaged` with
  a label for the source (`true`, `false`, `consequential`) and what started the case, so Sigint learns from it (#84).
- Trigger filters (`when`) and `feedback`, the source's own id for what started a case.
- `work.task.created` carries the case's title and priority, for pages.
- Causation: every event names the message that directly caused it (the Relay message a trigger handled, or the
  first event of the same step), stored in a new `causation` column of `dispatch_events` and sent in the envelope
  once relay-bus has the field. Published envelopes take the outbox row's id.
- The home deploy config runs the Release 1 `alarm` process: triage by whoever is on call, then respond (#15).
- A terminal console: `dispatch` with no command, and in the browser at `/` with textual-serve, on a computer or a phone. It shows what is waiting on you, triage, cases, handovers, queues, who is on call and the processes, and works them. The web page moves to `/web`. `http.console`, `http.console_sign_in`, `http.console_person`, `http.console_act` and `http.consoles` set how it is served. Opened without a sign-in, as at the lake, it only shows things (#29).

### Changed

- A step handed to a person is offered to them, and stays with whoever has it until they accept by claiming it
  (areed145/relay#51). Both see it in their work, and an unanswered offer escalates after `handover.accept_within`.
  `POST /tasks/{id}/handoff` takes a `note`, and returns the task with its `offer`.
- The scope page names Pocket ID as the shared sign-in at home, not Authentik or Keycloak (relay#35).
- Older stores gain the `triage` and `accepted` columns on start.

### Fixed

- The person who accepts a case in triage is kept on it, so a step after an agent's brief goes to them and not to
  the default queue.
