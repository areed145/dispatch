# Who is out there

A pumper works alone at a pad. A detector in a compressor building says there is gas, and its first step is to keep everyone out. Two
questions follow that no reading answers: who is in there already, and would anybody notice if the pumper went quiet?

Dispatch keeps a list of *visits*: who said they are at a place, until when, and when they check in next.

!!! warning "It is not a safety system"
    It comes on top of a site's own rules for working alone and for getting people out, and replaces neither. It knows only what somebody
    told it. **That nobody is listed never means that nobody is there.**

## A visit

A person says where they are going and when they mean to be out. Whoever hears them over the radio can say it for them, also for a contractor whom
Dispatch doesn't know. A person has one visit at a time in a project, so going somewhere else ends
the one before. Two contractors need two names.

| | What happens |
|---|---|
| The check-in is due | They are reminded on their phone. The page is about a `visit`, for [the link](https://areed145.github.io/relay/how-to/page-people/) that a tap opens |
| They check in, or somebody hears from them | The next one is due after `every`, or when they said they would be out if that is sooner |
| `grace` passes and nobody has heard from them | A case opens about the place, and pages whoever its process names |
| They are heard from after all, leave, or go elsewhere | The case gets `cleared`, which closes it when its process has that under `close_on` |
| A person closes the case and nobody has heard from them | They are asked for again after `every`, and then another case opens. *Out* is the only end |

A list shows them as late until somebody has heard from them, also between two cases. When the process would page nobody, such as while nobody
holds its role, another role of the project hears. A case about somebody missing can't be shelved or put off.

Whoever is missing isn't paged to look for themselves: when they are the one on call, the next level hears at once. Only a person can say that
somebody is safe. An agent can read the list and no more.

## Who is where a case is

`GET /cases/{id}/visits` lists who has said that they are there. A place and a case's thing are together when
Lattice has them in the same thing, below the top of the hierarchy. So somebody at a compressor is listed for the gas detector in the same station, with
the station as what is `near`. Somebody who only said the whole field is listed for everything in it. Whoever is at something the case
*affects*, by its impact, is listed after them: the ramp, when the lightning is at the weather station.

When Lattice can't be asked, or doesn't have the case's thing in anything, the answer says so in `unsure`. A screen has to show that, since a short list then proves nothing.

## Turning it on

```yaml
visits:
  process: missed-check-in    # what works a check-in that was missed
  every: 1h                   # the longest between two check-ins; null for only at the end
  grace: 10m                  # from the reminder to the case
  hierarchy: equipment        # where Lattice has several
```

It goes in a [site's setup](../how-to/set-up-a-site.md), or in the config file for the node's own site. **A site without it keeps no visits, and nobody can
record one there.** While somebody is still out, Dispatch refuses a setup that drops it.

Dispatch follows nobody: there is no position, and a phone sends none. A visit that ended is deleted after `keep`, 30 days unless the site says
otherwise, with the events Dispatch has of it. Relay keeps those it was sent for as long as its stream does.

At a site that is an exercise, a real person is on the list only on their own word, so nobody made up can have Dispatch remind them. Nobody made up is on a
real site's list, or can say anything there.

## What it leaves out

- **A site with a Dispatch of its own** keeps its visits there, and its hub doesn't have a copy.
- **Whoever is inside isn't told** when a case opens where they are. The case lists them, and a person calls them.
