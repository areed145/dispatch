# Configuration

One YAML file per node (`-c` or `$DISPATCH_CONFIG`), then `DISPATCH_*` environment variables. Everything about the
domain lives here: processes, triggers, roles and queues. `examples/dispatch.local.yaml` is a complete example.

```yaml
site: lake                         # this node's site, as in Relay
store: "postgresql://dispatch@db/dispatch"   # or sqlite:///path, or memory
nats: {servers: ["nats://127.0.0.1:4222"], user: dispatch, password: "..."}
relay: {enabled: true, kinds: [kinds/]}       # kinds/ lets Dispatch check its own events before sending
http: {port: 8100, token: "..."}

roles:                              # who is in which role, until the shared sign-in supplies it
  adam: [ops, eng]
default_queue: default
sla: {sweep: 30s}                   # how often late tasks are looked for
lattice: {url: "http://lattice:8095", namespace: home, token: "...", timeout: 3}   # optional: see Lattice below

processes: {...}                    # see Processes
triggers: [...]                     # see Triggers
```

| Variable | Sets |
|---|---|
| `DISPATCH_CONFIG` | The config file |
| `DISPATCH_SITE` | `site` |
| `DISPATCH_STORE` | `store` |
| `DISPATCH_TOKEN` | `http.token`, the bearer token for the API |
| `DISPATCH_PORT` | `http.port` |
| `DISPATCH_NATS_URL` | `nats.servers` (comma-separated), and turns `relay.enabled` on |
| `DISPATCH_NATS_USER`, `DISPATCH_NATS_PASSWORD`, `DISPATCH_NATS_CREDS` | NATS credentials |

## Lattice

`lattice.url` turns on the question a trigger's `impact` asks: what is downstream of this entity? `namespace` is the
Lattice namespace the site's entities are in, `token` its bearer token when it has one, and `timeout` the seconds a
case waits for the answer. After a failure Dispatch leaves Lattice alone for a minute and opens cases without an impact.
