# Console

`dispatch serve` serves Dispatch's terminal console in the browser at `/`: open `http://<host>:8100/` on a computer or a phone.
The same console opens in a shell with `dispatch` (see [Command line](cli.md)). It works Dispatch over its HTTP API, for one
person: whoever the token names, else `--person`, or `http.console_person` in the browser.

![Cases, with the highlighted one in full](../assets/terminal-cases.png)

| Tab | Key | Shows |
|---|---|---|
| Home | `1` | What needs a look (late and escalated work, triage, handovers, Relay away), then the first rows of the lists |
| My work | `2` | What is waiting on you: your tasks, then unclaimed ones in your roles' queues |
| Cases | `3` | The cases an alert opened that nobody has accepted yet (`to triage`), those that closed before you said what you decided (`undecided`), the big ones you haven't [looked back on](../explanation/cases.md#retrospectives) (`look back`), then the other open ones, then the closed, from the newest 200 |
| On call | `4` | [Work offered](../explanation/handover.md) from one person to another and not answered yet, who holds each role now, until when and who is next, then the handovers already answered |
| Processes | `5` | Each process with its steps |

Queues are on Home: the unclaimed tasks in each. A click or tap on a line under **Needs a look** opens the tab that has its rows.

The highlighted row is shown in full below its table. For a task or a case that is the whole case: what to do and why it matters,
its steps and who has them, its alerts, who was paged, and what happened. A column with nothing in it isn't shown, and the keys at
the bottom are the ones the highlighted row takes.

| Key | Does |
|---|---|
| `[` `]` | The tab before, the tab after |
| `↑` `↓`, `tab` | Move; to the detail, to scroll it, and back |
| `/`, `esc` | Show only rows with these words; clear that |
| `N` | Another project, or all of them, where this Dispatch [has several](#projects) |
| `0` | Go to another piece of Ops OS, once `OPS_OS_LINKS` [says where they are](https://areed145.github.io/relay/reference/console/#going-to-another-piece) |
| `r`, `?`, `q` | Refresh, show the keys, quit |
| `c`, `d`, `l`, `o` | On a task: claim it, complete it with what its form asks for, release it, or hand it to a person, `queue:NAME` or `agent:NAME` |
| `t` | On Cases: show only those to triage, and all of them again |
| `a`, `x`, `m` | On a case in triage: accept it, decline it as a false alarm, or merge it into another |
| `o` | On a case: hand off its open step, whoever has it. To `queue:NAME` or `agent:NAME` it goes at once, which frees a step whose assignee is away; only who has it can offer it to a person |
| `.` | Write a [note](../explanation/cases.md#notes-and-reminders), with a time to be reminded if you like: on the highlighted case, or on the shift |
| `p`, `e` | On a case: change its priority, or close it with an outcome. When its alarm is [still on](../explanation/cases.md#closing-a-case-while-its-alarm-is-on), it says so first, and can set the case aside for a time instead (`4h`) or leave it closed for good, with a reason. When something it took down [isn't back](../explanation/cases.md#until-everything-is-back), it names that and asks why the case closes. `d` on a task that ends its case says the same |
| `v` | On a case, open or ended: say what was [decided](../explanation/cases.md#decisions) and why. On a task whose step asks for it, `d` (done) asks at the same time: type an option's number, or your own words |
| `b` | On a case that has ended: look back on it. It shows what happened, and asks for the lesson, why it happened, and what is left to do, with `;` between two |
| `n` | On a case that asks you to look back: say that there is nothing to learn |
| `a`, `x`, `w` | On a handover: accept it, decline it, or withdraw your own |
| `o` | On On call: offer everything you have to a person or `role:NAME`, with a note |

Each action asks before it is sent, and a refusal is shown in Dispatch's own words.

## Projects

Where one Dispatch has the work of several [projects](https://areed145.github.io/relay/ops-os/projects/), each tab shows one of them,
and the line at its top says which. `N`, or a tap on that line, lists them all with how many cases are open in each. The console
always opens on the node's own project. While you look at another, the line says so when one that is real has an open case;
an exercise doesn't call, but its count is in the list. With one project there is no line and no key.

## In the browser

- **Addresses.** Each tab has its own (`/#cases`, `/#work`), for bookmarks and links. A reload comes back to it. The tabs there used to be
  still work: `/#triage` opens Cases with only those to triage, `/#handovers` opens On call, and `/#queues` opens Home.
- **Times** are in the browser's time zone.
- **On a phone,** tap a tab, a row or a key in the footer, and swipe to scroll. The bar at the bottom has the keys a phone
  lacks. `?fontsize=11` in the address fits more on the screen.
- **Sign-in.** When Dispatch has a `DISPATCH_TOKEN`, the page asks for it once and stays signed in for 30 days.
- **Open to anyone.** `http.console_sign_in: false` skips that, for a network where everyone may look, and so does
  having no token at all. Such a console only shows things, with `http.console_person`'s work under My work. With
  `http.console_act: true` whoever opens it, a script included, also works as that person: what they accept, close or
  hand over is recorded as that person's.
- **Where people [sign in](../how-to/sign-in.md) with a provider,** the served console only reads, because the shared token may only
  read there. With `sign_in` or `callers` and no shared token it can't read either, so it isn't served and `/` goes to the web page.
- **Behind a proxy,** pass WebSockets and the `Host` header on.

![The console on a phone](../assets/terminal-phone.png){ width="320" }

`http.consoles` limits how many can be open at once, and `http.console: false` turns the served console off (see
[Configuration](configuration.md)).

## The web page

The web page is at `/web`. It asks for the token once and keeps it in the browser.
