"""Steps that ask Helm for a command, and wait for what comes of it.

Helm decides. Dispatch asks once, with the task's id as the key, so that a restart or a lost answer never asks for a second
command. A person approves or rejects it in Helm, like any other. The step is done when Helm saw the command take effect. When
it didn't, the case goes to the step's ``otherwise``, or the step stays for a person to do by hand, with who said no and why. A
command that still waits when its step ends some other way is withdrawn.

Nothing here asks inside a transaction. Every answer is kept in one that reads the task again first.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from .db import dumps, iso, now
from .helm import HelmDown, HelmRefused, HelmSilent
from .models import Case, CaseState, Step, Task, TaskCommand, TaskState
from .paging import site_of

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.commands")

EVERY_S = 2.0
# How long a request that got no answer may still reach Helm. After that, one Helm doesn't know was never heard.
LOST = timedelta(minutes=1)
WORKED = ("confirmed", "succeeded")
SENT = ("running", "confirming")  # on its way, and Helm doesn't know yet what came of it
SILENT = "Helm hasn't answered yet, so nothing has been switched as far as Dispatch knows. It keeps asking."
STALE = "Helm doesn't answer now, so what became of the command isn't known. Dispatch keeps looking."
BACK = "Helm answers again."
WHY = {
    "blocked": "Helm refused it",
    "cancelled": "it was withdrawn in Helm",
    "expired": "nobody approved it in time",
    "failed": "it failed",
    "unconfirmed": "it was sent, and Helm never saw it take effect",
}


def stage(got: dict[str, Any]) -> str:
    """How far a command is, in one word: Helm's state, and once that is ``succeeded``, whether it was seen to work."""
    state = str(got.get("state"))
    seen = (got.get("confirmation") or {}).get("state") if state == "succeeded" else None
    return "confirming" if seen == "waiting" else str(seen or state)


def why_not(got: dict[str, Any], state: str) -> str:
    """Who or what said no, in Helm's own words where it has some."""
    said = "; ".join(str(r) for r in got.get("reasons") or []) or str((got.get("confirmation") or {}).get("why") or "")
    if state == "rejected":
        return said or "it was rejected"
    known = WHY.get(state, f"Helm says it is {state}")
    return f"{known}: {said}" if said else known


class Commands:
    def __init__(self, svc: DispatchService) -> None:
        self.svc = svc
        self.db = svc.db
        self._new = asyncio.Event()
        self._trouble: dict[str, str] = {}  # what was last logged about a step's command, so that it is said once

    # -- in the caller's transaction -------------------------------------------------------------------------
    def opened(self, task: Task, case: Case, step: Step, cause: str | None) -> None:
        """A step that asks for a command has opened. It waits while its case is in triage: nothing is asked for before a
        person accepted the case."""
        if (c := step.command) is None:
            return
        task.command = TaskCommand(
            **c.model_dump() | {"target": c.target or (case.entities[0] if case.entities else None)},
            why=(c.reason or f"{step.title or step.name}: {case.title}")[:500],
            cause=cause,
        )
        self._keep(task)
        if case.triage is None or case.accepted:
            self.ask(task.id)

    def ask(self, task_id: str) -> None:
        self.db.execute("UPDATE dispatch_tasks SET asking = 1 WHERE id = ?", (task_id,))
        self._new.set()

    def _keep(self, task: Task) -> None:
        kept = dumps(task.command.model_dump(mode="json")) if task.command else None
        self.db.execute("UPDATE dispatch_tasks SET command = ? WHERE id = ?", (kept, task.id))

    def _settled(self, task_id: str) -> bool:
        """Nothing more to do with Helm."""
        return bool(self.db.execute("UPDATE dispatch_tasks SET asking = 0 WHERE id = ? AND asking = 1", (task_id,)))

    def _ours(self, task_id: str) -> bool:
        """Take an open step to finish it. False when a person, or another process of this node, has just ended it: what comes
        next then opened already, and mustn't open twice."""
        return bool(
            self.db.execute(
                "UPDATE dispatch_tasks SET asking = 0 WHERE id = ? AND asking = 1 AND state IN ('ready', 'claimed')", (task_id,)
            )
        )

    @staticmethod
    def came_of(task: Task) -> dict[str, Any]:
        """What a command that worked puts in its step's result, whoever finishes the step."""
        c = task.command
        if c is None or c.state not in WORKED:
            return {}
        return {"command_id": c.id, "command": c.state} | ({"close": c.close} if c.close else {})

    # -- the loop --------------------------------------------------------------------------------------------
    async def follow(self) -> None:
        while True:
            self._new.clear()
            try:
                await self.tick()
            except Exception:
                log.exception("following the commands of steps failed")
            try:
                await asyncio.wait_for(self._new.wait(), EVERY_S)
            except TimeoutError:
                continue

    async def tick(self) -> None:
        """Ask for what hasn't been asked for, look at what was, and withdraw what nobody waits for any more."""
        silent = False
        for r in self.db.query("SELECT id FROM dispatch_tasks WHERE asking = 1 ORDER BY created, id"):
            try:
                if not silent:
                    await self._one(r["id"])
                    self._trouble.pop(r["id"], None)
                    continue
            except (HelmDown, HelmRefused) as e:
                if self._trouble.get(r["id"]) != str(e):
                    log.warning("the command of step %s, which is asked about again: %s", r["id"], e)
                self._trouble[r["id"]] = str(e)
                silent = isinstance(e, HelmSilent)
            except Exception:
                log.exception("the command of step %s", r["id"])
                continue
            self._unheard(r["id"])

    def _unheard(self, task_id: str) -> None:
        task = self.svc.task(task_id)
        text = STALE if task.command and task.command.id else SILENT
        if task.open and task.mark != text:
            with self.db.transaction():
                self.svc.mark_task(task, self.svc.case(task.case_id), text, self.svc.cfg.helm.name)

    async def _one(self, task_id: str) -> None:
        helm, task = self.svc.helm, self.svc.task(task_id)
        case, c = self.svc.case(task.case_id), task.command
        if c is None:
            self._settled(task_id)
        elif not task.open or case.state is not CaseState.OPEN:
            await self._withdraw(task, c)
        elif not helm.configured:
            self._refused(task_id, "Helm isn't set up on this node")
        elif not c.target:
            self._refused(task_id, "the case doesn't say which thing it is about")
        else:
            try:
                got = await (helm.command(c.id) if c.id else self._ask(task, case, c))
            except HelmRefused as e:
                if c.id and e.status != 404:  # it is there, and may still wait for approval
                    raise HelmDown(f"Helm won't show it: {e}") from e
                found = None if c.id else await helm.asked_for(task_id)  # an earlier ask may have been heard
                if found is None:
                    self._refused(task_id, f"Helm refused it: {e}")
                    return
                got = found
            self._heard(task_id, got)

    async def _ask(self, task: Task, case: Case, c: TaskCommand) -> dict[str, Any]:
        exercise = {"exercise": True} if self.svc.exercise(site_of(case)) is not None else {}
        if not await self.svc.helm.takes("key"):
            raise HelmRefused("this Helm is too old to be asked safely, because asking again could switch it twice: update it")
        if not await self.svc.helm.takes("key", *exercise):
            raise HelmRefused("this Helm is too old to keep an exercise's commands from what is real: update it")
        c.asked = now()  # kept first, each time: from here on Helm may have it, whether or not its answer arrives
        self._keep(task)
        return await self.svc.helm.request(
            target=c.target, action=c.action, params=c.params, reason=c.why, case_id=case.id,
            correlation=case.correlation, causation=c.cause, key=task.id, **exercise,
        )  # fmt: skip

    def _heard(self, task_id: str, got: dict[str, Any]) -> None:
        with self.db.transaction():
            task = self.svc.task(task_id)
            assert task.command is not None
            now_is = stage(got)
            if (task.command.id, task.command.state) != (got["id"], now_is):
                task.command.id, task.command.state = str(got["id"]), now_is
                self._keep(task)
            if not task.open:
                return  # it ended while Helm answered: the next look withdraws the command
            if task.mark in (SILENT, STALE):
                self.svc.mark_task(task, self.svc.case(task.case_id), BACK, self.svc.cfg.helm.name)
            if now_is in WORKED:
                self._worked(task)
            elif now_is not in ("pending", *SENT):
                self._refused(task_id, why_not(got, now_is))
        self.svc.page()

    def _worked(self, task: Task) -> None:
        """Finish the step, unless the case would close before a person said what was decided: then it is theirs to finish."""
        c, svc = task.command, self.svc
        if c is None or not self._ours(task.id):
            return
        case, by, result = svc.case(task.case_id), svc.cfg.helm.name, self.came_of(task)
        if svc.advance(svc.process_of(case), case, task, result).close is not None and svc.lacks_decision(case):
            svc.mark_task(task, case, f"{c.action} is done. Say what was decided, to close the case.", by)
            self._page_again(task.id, case)
            return
        svc.finish(task, case, by, result)

    def _refused(self, task_id: str, why: str) -> None:
        """It wasn't done. The case goes to the step for that, or the step stays for a person, and either says why."""
        svc, by = self.svc, self.svc.cfg.helm.name
        with self.db.transaction():
            task = svc.task(task_id)
            if task.command is None or not self._ours(task_id):
                return
            task.command.said = why
            if task.command.state in ("new", "pending"):
                task.command.state = "blocked"
            self._keep(task)
            case = svc.case(task.case_id)
            said = f"{task.title}: {task.command.action} wasn't done, because {why}"
            step = svc.step_named(case, task.command.otherwise) if task.command.otherwise else None
            if step is None:
                svc.mark_task(task, case, f"{said}. Do it by hand, or finish the step.", by)
                self._page_again(task_id, case)
            else:
                self.db.execute(
                    "UPDATE dispatch_tasks SET state = ?, updated = ? WHERE id = ?",
                    (TaskState.CANCELLED.value, iso(now()), task_id),
                )
                svc.event("cancelled", task, case, by, step=task.step, assignee=task.assignee, queue=task.queue, reason=why)
                svc.answered(task, by)
                svc.mark_task(svc.open_named(case, step, by), case, said, by)
        svc.page()

    def _page_again(self, task_id: str, case: Case) -> None:
        """What was a step to watch is one to do now, so whoever it waits for hears of it again."""
        if self.svc.paging:
            task, by = self.svc.task(task_id), self.svc.cfg.helm.name
            self.svc.paging.answer(task_id, by)
            self.svc.paging.waiting(task, case, ring=self.svc.chose(case, task))
            self.svc.paging.given(task, case, by)

    async def _withdraw(self, task: Task, c: TaskCommand) -> None:
        """The step ended some other way: take back a command that still waits for approval. One already sent stays Helm's, and is
        looked at until Helm knows what came of it, because what it did may be what ended the step."""
        helm = self.svc.helm
        if c.id is None and c.asked is not None and helm.configured:
            if found := await helm.asked_for(task.id):
                c.id = str(found["id"])
            elif now() - c.asked < LOST:
                return
        if c.id is not None and helm.configured:
            try:
                c.state = stage(await (helm.command(c.id) if c.state in SENT else helm.cancel(c.id)))
            except HelmRefused as no:  # it may not be waiting any more
                try:
                    c.state = stage(await helm.command(c.id))
                except HelmRefused as e:
                    if e.status != 404:
                        raise
                    c.state = "cancelled"  # Helm has no such command, so none can run
                if c.state == "pending":  # someone could still approve it, so this isn't over
                    raise HelmDown(f"it still waits for approval, and Helm won't withdraw it: {no}") from no
        self._keep(task)
        if c.state not in SENT or not helm.configured:
            self._settled(task.id)
