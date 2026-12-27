# Measures

`GET /api/measures?days=7` adds up what Dispatch already keeps about its cases, pages and handovers, so a site can see whether
its alarms are handled well and whether that is getting better. Nothing new is recorded for it. Sigint counts the
[alarms themselves](https://areed145.github.io/sigint/), and Helm whether commands were seen to work.

It covers what opened, was sent or was offered in the last `days` (7, and at most 90), and what became of it by now. Only the cases
this Dispatch works are counted, not the copies a hub has of [other sites' cases](sites.md): ask each site for its own.

| Part | Says |
|---|---|
| `cases` | Every case opened, whatever opened it |
| `alarms` | The cases that opened in [triage](cases.md#triage), by what became of them: `accepted`, `declined`, `merged`, `passed` (ended before anyone accepted, such as when the alarm cleared) or still `waiting` |
| `by_priority` | The same for each priority. A case that was raised since counts under what it is now |
| `decided` | From a case opening to its first [decision](cases.md#decisions). Declining or merging a case is one |
| `undecided` | Cases that ended and still wait for somebody to say what they decided |
| `steps`, `steps_late` | Steps with a time they were due by, and those that ran past it |
| `pages` | `rings` is how often a phone was rung, and `busiest` who was rung most. `asked` is the pages that wanted an answer: `answered` by a person, `passed` (over before anyone did) or `waiting`. `unrouted` reached nobody |
| `handovers` | Shifts handed over: how many were `offered`, `accepted`, had a note that somebody wrote (`written`, not only the list Dispatch drafts) and weren't answered in time (`late`) |

A time (`accepted`, `decided`, `answered`) has a `count`, a median (`median_s`) and the longest (`longest_s`), in seconds. The count
comes first for a reason: a median of two cases says little. One that hasn't happened yet has no time, so a case that nobody
accepted for a day isn't in the median. It shows as `waiting`, or as `passed`. Read the two together.

Dispatch doesn't say what a good number is. That is for the site's
[alarm philosophy](https://areed145.github.io/relay/ops-os/).
