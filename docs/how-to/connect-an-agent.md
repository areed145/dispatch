# Connect an agent

Agents open cases, read work and complete tasks through Dispatch's MCP server, under the same rules as people.

```bash
claude mcp add dispatch -- dispatch mcp -c /etc/dispatch/dispatch.yaml
```

To record an agent under a name it can't change, [give it its own token](sign-in.md).

The tools are listed in [MCP server](../reference/mcp.md). To have an agent work the steps of a process the way a
person would, give the step `agent: <name>`: its task goes to the `agent:<name>` queue, and the agent claims and
completes tasks from that queue. Seer does this for `agent:seer`; see
[Work Dispatch tasks](https://areed145.github.io/seer/how-to/work-dispatch-tasks/) in Seer's docs.
