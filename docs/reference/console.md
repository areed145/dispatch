# Console

`dispatch serve` serves Dispatch's terminal console in the browser at `/`: open `http://<host>:8100/` on a computer or a phone.
The same console opens in a shell with `dispatch` (see [Command line](cli.md)). It works Dispatch over its HTTP API, for one
person: whoever the token names, else `--person`, or `http.console_person` in the browser.

![Cases to triage, with the highlighted one in full](../assets/terminal-triage.png)

| Tab | Key | Shows |
|---|---|---|
| Home | `1` | What needs a look (late and escalated work, triage, handovers, Relay away), then the first rows of the lists |
| My work | `2` | What is waiting on you: your tasks, then unclaimed ones in your roles' queues |
| Triage | `3` | Cases an alert opened that nobody has accepted yet |
| Cases | `4` | The newest 200 cases, open and closed |
| Handovers | `5` | [Work offered](../explanation/handover.md) from one person to another, and how it was answered |
| Queues | `6` | Unclaimed tasks per queue |
| On call | `7` | Who holds each role now, until when, and who is next |
| Processes | `8` | Each process with its steps |

The highlighted row is shown in full below its table. For a task or a case that is the whole case: what to do and why it matters,
its steps and who has them, its alerts, who was paged, and what happened.

| Key | Does |
|---|---|
| `[` `]` | The tab before, the tab after |
| `↑` `↓`, `tab` | Move; to the detail, to scroll it, and back |
| `/`, `esc` | Show only rows with these words; clear that |
| `0` | Go to another piece of Ops OS, once `OPS_OS_LINKS` [says where they are](https://areed145.github.io/relay/reference/console/#going-to-another-piece) |
| `r`, `?`, `q` | Refresh, show the keys, quit |
| `c`, `d`, `l`, `o` | On a task: claim it, complete it with what its form asks for, release it, or hand it to a person, `queue:NAME` or `agent:NAME` |
| `a`, `x`, `m` | On a case in triage: accept it, decline it as a false alarm, or merge it into another |
| `o` | On a case: hand off its open step, whoever has it. To `queue:NAME` or `agent:NAME` it goes at once, which frees a step whose assignee is away; only who has it can offer it to a person |
| `p`, `e` | On a case: change its priority, or close it with an outcome |
| `a`, `x`, `w` | On a handover: accept it, decline it, or withdraw your own |
| `o` | On Handovers: offer everything you have to a person or `role:NAME`, with a note |

Each action asks before it is sent, and a refusal is shown in Dispatch's own words.

## In the browser

- **Addresses.** Each tab has its own (`/#triage`, `/#work`), for bookmarks and links. A reload comes back to it.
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
