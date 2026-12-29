# Know who is calling

Out of the box Dispatch takes the name in a request as given. That is fine on a laptop, and not once the history of a
case has to say who really did what. Do the first step for agents and services, and the second for people. Both are
optional, and a Dispatch with neither works as before.

## Give each agent and service its own token

```yaml
http:
  token: "${DISPATCH_TOKEN}"
  callers:
    - {name: "agent:seer", token: "${SEER_DISPATCH_TOKEN}"}
```

Make a token with `openssl rand -hex 32`, put it in the environment of both sides, and restart Dispatch. Requests with it
are recorded as `agent:seer`'s whatever their body says, and it can never triage a case,
change who is on call or say who hears about an alarm.

```bash
curl -H "Authorization: Bearer $SEER_DISPATCH_TOKEN" http://localhost:8100/api/me
# {"name":"agent:seer","kind":"agent","roles":[],"may":["work"]}
```

A caller with `may: []` can only read, which suits a service that shows work and does none.
Add `cases_of: home` for one that needs only the cases of one project, such as a Seer that looks into them: it reads those and
what was decided on them, and every other route refuses it.

## Let people sign in

People sign in to Conn, and Conn passes their sign-in on to Dispatch. Dispatch checks it against the provider itself, so
it trusts the provider and not Conn.

```yaml
sign_in:
  issuer: https://id.example.net          # Pocket ID's address
  audience: ["<client id of Conn>"]
  roles: {house: [ops]}                   # members of the group "house" see the work that waits for "ops"
  setup: [ops]                            # and may say who hears about an alarm
```

1. In Pocket ID, make a group for the people who work a queue and add them to it.
2. Create the OIDC client for Conn, as Conn's docs describe, and copy its client id into `audience`.
3. Restart Dispatch.

From then on:

- a person's roles come from their groups. A role with a rota still belongs to whoever is on call;
- changing who hears about an alarm, or what a site adds, takes a role named in `setup`. Without one nobody who signs in
  can turn on an alarm that they make in Conn. The rule says who changed it last. A group that `roles` doesn't list counts as a role of the same name here too, so
  a group called `ops` would also match;
- the `roles` section of the file still says who is paged, since Dispatch pages people who aren't signed in. Use the
  same names there as in the provider;
- the shared token may only read, because a request with it can't say who is asking. Anything that changes work
  with it needs a token of its own first;
- a sign-in is good until it expires, an hour with Pocket ID, even if the person is removed from a group meanwhile.

If the provider can't be reached, sign-ins keep working with the keys Dispatch already has. A Dispatch that starts
while it is down answers `503` to people until it is back; callers with their own tokens are not affected.
