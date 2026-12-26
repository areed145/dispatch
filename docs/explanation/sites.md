# Several sites

A site can have a Dispatch of its own, beside its own Relay and Sigint. It then finds a problem, opens the case and pages its
people without the hub. The hub shows every site's cases and passes on what people answer there.

## One owner

**A case belongs to the Dispatch at the site it is about, from its first alert to its end.** That doesn't change when the link
to the hub drops, so nothing is handed over then, and nothing has to be merged when it returns.

| | The site's Dispatch | The hub's Dispatch |
|---|---|---|
| Opens cases, starts steps, counts time | For its own site | For its own site, and for what the hub says about the others, such as a site gone quiet |
| Pages | For its own cases | For its own cases |
| Shows | Its own cases | Its own, and copies of every site's |

At the hub, `sites` lists the sites that work like this. Its triggers and page rules then leave alone what those sites say. A case
that the hub opened about a site before that is still the hub's, and closes there when its alert clears. A site that isn't
listed is worked at the hub, as before.

## Copies

The hub asks each site for the cases that changed since it last asked, every 2 seconds unless told otherwise. Each answer
has whole cases, and the hub replaces its copy. After a link drop the first answers bring everything that changed meanwhile, each case
once, however often it changed. A hub that lost its store, or a site that did, starts from nothing again.

A copy has `copied`: which `site` works the case, whether it is `reachable`, and when it was last `heard`. `GET /cases`,
`/work`, `/queues`, `/decisions` and `/retrospectives` include the copies. What waits on someone at a site goes by the roles that the site says
they hold there. A very large case comes without its history, and then without its pages and alerts.

## Answering at the hub

Accepting, completing or any other change to a copy is sent to the site, which does it by its own rules and gives its own
answer, a refusal included.

**While the site can't be reached, the hub refuses, and changes nothing.** It doesn't keep the answer for later. By the
time it arrived, someone at the site may have done something else. An answer that took more than 15 seconds to arrive isn't used
either, so the sites' clocks have to agree to within that. When a site stops answering in the middle, the hub says that it can't tell whether it was done.

Where people sign in at the site, it checks the person's own sign-in, which the hub sends along. Elsewhere it goes by the
name the hub gives, as it does for its own requests.

## On call

A person who is put on call at the hub is put on call at a site too, for the roles in the site's `hub.roles`. While it is
cut off the site goes by the last it heard, and anyone there can put someone else on as well: then both are paged. What was
made at the hub is taken away at the hub. Someone the site doesn't know is left out, since they would take the rota's place and nobody
would be paged: `GET /api/sites` at the hub says so under `problems`. The people, rotas and page rules themselves come with the [site's
setup](../how-to/set-up-a-site.md), sent to the site's own Dispatch.

## Agents

Seer works at the hub and finds a site's steps through the copies. While the hub is silent for longer than
`hub.agents` (2 minutes), a step that is an agent's is passed over, so the case goes on to the next step instead of waiting for someone who
can't come. Its result says so. A step whose form needs an answer stays, and a person has to take it over.

## What it uses

Two requests over Relay, `work.copy.read` and `work.answer.pass`. The site's NATS makes the connection to the hub, so the
hub needs no way in and no address at the site. They are live only: nothing about them is stored. The site answers only what says
it comes from its `hub.site`. That stops a mistake, not an attacker: who may publish on the deployment's NATS decides who can
ask, so its accounts are the guard.

## What it doesn't do

- **A handover at the hub covers the hub's own cases.** Hand over a site's cases at the site.
- **An alarm's steps and who hears of it are changed at the site**, on its own Dispatch.
- **A page rule's `mark` is not put on a site's step.** The hub does page whoever has the step, such as when a command for it expires.
- **Which cases are big is said at each site**, for its own cases. A case asks for a [retrospective](cases.md#retrospectives) at its
  site, and it can be written at the hub.
- **A command that the hub's Helm never saw take effect may not make a site's case big.** The hub's Relay says so at the hub, and the
  site's Dispatch works the case.
- **The MCP server shows copies, and can't answer them.** Use the HTTP API, or the site's own server.
- **The hub's Relay must not deliver a site's pages as well.** Give its pager the hub's own subject, `work.lake.page.*`, once a site pages by itself.
