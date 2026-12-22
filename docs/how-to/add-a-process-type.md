# Add a process type

A process says what happens to a case, step by step. Processes are configuration; **process types** are plug-ins.
This guide adds a type without changing Dispatch.

## 1. Write the class

A process type takes `(name, description=..., **options)`, where the options are the rest of the process's entry
under `processes:`. It has `name` and `description`, and four methods. Each of the first three returns a `NextSteps`:
the steps to open next and, optionally, the outcome to close the case with.

| Method | Called when |
|---|---|
| `start(case)` | A case is opened |
| `advance(case, task, result)` | A task of the case is completed, with its result |
| `message(case, name, data)` | A named message reaches the case, such as `cleared` from a trigger |
| `describe()` | The API or MCP server lists processes, or a step is handed to a queue: `steps` names each `role` and `escalate_to` it uses, or people can't hand a step to one nobody holds |

```python
from typing import Any

from dispatch.models import Case, Step, Task
from dispatch.processes import NextSteps


class Checklist:
    """One role works a list of checks in order; the case closes after the last."""

    type = "checklist"

    def __init__(self, name: str, role: str, checks: list[str], description: str = "") -> None:
        self.name, self.description = name, description
        self.steps = [Step(name=f"check-{i}", title=c, role=role) for i, c in enumerate(checks, 1)]

    def start(self, case: Case) -> NextSteps:
        return NextSteps(steps=self.steps[:1])

    def advance(self, case: Case, task: Task, result: dict[str, Any]) -> NextSteps:
        i = [s.name for s in self.steps].index(task.step)
        return NextSteps(steps=[self.steps[i + 1]]) if i + 1 < len(self.steps) else NextSteps(close="done")

    def message(self, case: Case, name: str, data: dict[str, Any]) -> NextSteps:
        return NextSteps(close=name) if name == "cancelled" else NextSteps()

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.type, "description": self.description,
                "steps": [s.model_dump(exclude_none=True) for s in self.steps]}
```

Look at `StepsProcess` in `src/dispatch/processes.py` for a complete type, and at `dispatch.models` for the fields of
`Case`, `Task` and `Step`.

## 2. Register it

```toml
[project.entry-points."dispatch.processes"]
checklist = "mypkg.processes:Checklist"
```

## 3. Use it

```yaml
processes:
  isolation:
    type: checklist
    role: ops
    checks: [Confirm the valve is closed, Confirm the lock is on, Sign the permit]
```

`dispatch check` loads it and lists it with the others.
