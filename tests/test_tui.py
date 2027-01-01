"""The terminal console, on a real Dispatch in memory."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from textual import events
from textual.pilot import Pilot
from textual.widgets import DataTable, Input, Static

from dispatch import cli
from dispatch import console as C
from dispatch.app import create_app
from dispatch.console import Server
from dispatch.models import Priority
from dispatch.service import DispatchService
from dispatch.tui import LISTS, TABS, Ask, DispatchConsole, Help, _form, _typed

from .conftest import config

Make = Callable[..., DispatchConsole]


@pytest.fixture
async def svc() -> AsyncIterator[DispatchService]:
    from dispatch.bus import MemoryBus
    from dispatch.db import Database

    began = (datetime.now(UTC) - timedelta(days=1)).isoformat()  # adam's week, whatever day the tests run
    rota = {"people": ["adam", "kate"], "every": "7d", "since": began}
    on_call = {"timezone": "America/Chicago", "rotas": {"ops": [rota]}}
    s = DispatchService(config(roles={"adam": ["ops"], "kate": ["ops"]}, on_call=on_call), Database("memory"),
                        MemoryBus("dispatch", "lake"))
    await s.connect()
    alarm = {"response": "Check the door", "consequence": "The food spoils", "respond_within_s": 7200}
    await s.start_case("triage", "Freezer is warm", entities=["lt-1"], data=alarm, triage=True, priority=Priority.HIGH)
    await asyncio.sleep(0.005)  # cases are listed by when they opened, to the millisecond
    await s.start_case("triage", "Loop pressure is low", entities=["lt-2"])
    yield s
    await s.outbox.stop()


@pytest.fixture
def console(svc: DispatchService) -> Make:
    def make(person: str | None = "adam", **kw: Any) -> DispatchConsole:
        app = create_app(svc.cfg, svc, start=False)
        return DispatchConsole(Server("http://dispatch", None, httpx.ASGITransport(app=app)), person=person, splash=False, **kw)

    return make


def shown(app: DispatchConsole, selector: str) -> str:
    """The text a Static holds, as drawn 100 columns wide."""
    from rich.console import Console

    con = Console(width=100)
    with con.capture() as got:
        con.print(app.screen_stack[0].query_one(selector, Static).content)
    return got.get()


async def settle(app: DispatchConsole, p: Pilot[Any]) -> None:
    """Let what a key or the start set off finish, on a slow machine too."""
    await p.pause(0.2)
    for _ in range(200):
        if app.info and not any(w.group in ("detail", "act") and not w.is_finished for w in app.workers):
            break
        await p.pause(0.05)
    await p.pause(0.2)


async def pick(app: DispatchConsole, p: Pilot[Any], tab: str, key: str) -> None:
    app.query_one(f"#{tab}-rows", DataTable).move_cursor(row=[r["id"] for r in app.rows[tab]].index(key))
    await settle(app, p)


def offered_keys(app: DispatchConsole) -> set[str]:
    """The keys in the footer that act on the highlighted row."""
    return {k for k, b in app.active_bindings.items() if b.binding.action.startswith("app.act")}


async def test_a_line_on_home_opens_the_tab_that_has_it(console: Make, svc: DispatchService) -> None:
    app = console(tab="cases")
    async with app.run_test(size=(120, 50)) as p:
        await settle(app, p)
        app._summary("home")
        assert "asking Dispatch" in shown(app, "#status")  # not that nothing needs you: Home wasn't read yet
        app.filters["cases"] = "no such case"
        await p.press("1")
        await settle(app, p)
        lines = ["".join(s.text for s in strip) for strip in app.screen._compositor.render_strips()]
        row = next(i for i, line in enumerate(lines) if "case waits for triage" in line)
        assert row < 6  # the news is at the top, with no banner over it
        await p.click(offset=(lines[row].index("waits"), row))
        await settle(app, p)
        assert app.tab == "cases" and app.only_triage
        assert app._visible("cases")  # the filter that hid them is gone


async def test_home_says_what_needs_a_person(console: Make, svc: DispatchService) -> None:
    svc.sweep(datetime.now(UTC) + timedelta(days=1))
    app = console()
    async with app.run_test(size=(120, 50)) as p:
        await settle(app, p)
        home = shown(app, "#home-view")
        for words in ("1 case waits for triage", "escalated task", "Freezer is warm", "On call", "kate"):
            assert words in home, words


async def test_home_lists_every_queue(console: Make, svc: DispatchService, monkeypatch: pytest.MonkeyPatch) -> None:
    queues = [{"queue": f"crew-{i}", "waiting": 1, "escalated": 0} for i in range(7)]
    monkeypatch.setattr(svc, "queues", lambda: queues)
    app = console()
    async with app.run_test(size=(120, 50)) as p:
        await settle(app, p)
        assert all(f"crew-{i}" in shown(app, "#home-view") for i in range(7))


@pytest.mark.parametrize("size", [(140, 45), (48, 34)])
async def test_every_tab_draws_its_rows_and_the_first_in_full(console: Make, svc: DispatchService, size: tuple[int, int]) -> None:
    await svc.handoff(svc.work_for("adam")[0].id, "adam", person="kate", note="The valve sticks")
    app = console()
    async with app.run_test(size=size) as p:
        for i, tab in enumerate(LISTS, 2):
            await p.press(str(i))
            await settle(app, p)
            table = app.query_one(f"#{tab}-rows", DataTable)
            assert app.tab == tab and table.row_count == len(app.rows[tab]) > 0, tab
            columns = LISTS[tab].narrow if size[0] < 70 else LISTS[tab].columns
            assert [str(c.label) for c in table.ordered_columns] == [C.label(c) for c in C.with_something(columns, app.rows[tab])]
            assert len(shown(app, f"#{tab}-detail")) > 40, tab
        assert "The valve sticks" in shown(app, "#on_call-detail")


async def test_a_case_is_triaged_after_a_question(console: Make, svc: DispatchService) -> None:
    app = console(tab="triage")
    async with app.run_test(size=(48, 34)) as p:
        await settle(app, p)
        for words in ("Check the door", "The food spoils", "2 h", "case opened"):
            assert words in shown(app, "#cases-detail"), words
        await p.press("a")
        assert isinstance(app.screen, Ask) and svc.triage_queue()
        await p.press("escape", "x", *"door", "enter")
        await settle(app, p)
        assert not svc.triage_queue()
        [case] = [c for c in svc.cases() if c.title == "Freezer is warm"]
        assert case.triage == "declined"
        assert "adam" in [h["actor"] for h in svc.case_detail(case.id)["history"]]


async def test_what_waits_for_triage_comes_first_in_cases_or_alone(console: Make, svc: DispatchService) -> None:
    [done] = [c for c in svc.cases() if c.title == "Loop pressure is low"]
    await svc.update_case(done.id, "adam", close="fixed")
    await asyncio.sleep(0.005)
    await svc.start_case("task", "Read the meter", assignee="kate")
    app = console(tab="cases")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        table = app.query_one("#cases-rows", DataTable)
        assert [(r["title"], r["state"]) for r in app.rows["cases"]] == [
            ("Freezer is warm", "to triage"), ("Read the meter", "open"), ("Loop pressure is low", "closed")]
        await p.press("t")
        assert table.row_count == 1 and "1 to triage, of 3" in shown(app, "#status")
        await p.press("a", "enter")
        await settle(app, p)
        assert table.row_count == 0 and "t shows every case" in shown(app, "#cases-detail")
        await p.press("t")
        assert table.row_count == 3


@pytest.mark.parametrize(("old", "now"), [("triage", "cases"), ("handovers", "on_call"), ("queues", "home")])
async def test_an_old_tab_opens_the_one_that_has_its_rows_now(console: Make, old: str, now: str) -> None:
    app = console(tab=old)
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        assert app.tab == now and app.only_triage == (old == "triage")


async def test_a_task_is_claimed_handed_off_and_done(console: Make, svc: DispatchService) -> None:
    app = console(tab="work")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        assert app.rows["work"][0]["case"] == "Freezer is warm"
        await p.press("c", "enter")
        await settle(app, p)
        [task] = [t for t in svc.work_for("adam") if t.assignee == "adam"]
        await p.press("o", *"queue:eng", "enter")
        await settle(app, p)
        assert svc.queues()[0]["queue"] == "eng"
        await svc.claim(task.id, "adam")
        await p.press("r")
        await settle(app, p)
        app.query_one("#work-rows", DataTable).move_cursor(row=[r["id"] for r in app.rows["work"]].index(task.id))
        await p.press("d", "enter")
        await settle(app, p)
        assert svc.task(task.id).state == "done"
        fix = next(t for t in svc.case_detail(task.case_id)["tasks"] if t["step"] == "fix")
        await svc.claim(fix["id"], "adam")
        await p.press("r")
        await settle(app, p)
        app.query_one("#work-rows", DataTable).move_cursor(row=[r["id"] for r in app.rows["work"]].index(fix["id"]))
        await p.press("d", "enter")
        assert isinstance(app.screen, Ask)  # its form needs a note
        await p.press(*"new valve", "enter")
        await settle(app, p)
        assert svc.task(fix["id"]).result == {"note": "new valve"}


async def test_a_step_someone_else_has_is_freed_from_its_case(console: Make, svc: DispatchService) -> None:
    await asyncio.sleep(0.005)  # so that it is listed first
    case = await svc.start_case("task", "Read the meter", assignee="kate")
    [task] = svc.case_detail(case.id)["tasks"]
    app = console(tab="cases")
    async with app.run_test(size=(120, 40), notifications=True) as p:
        await settle(app, p)
        await pick(app, p, "cases", case.id)
        await p.press("o")
        await settle(app, p)
        assert isinstance(app.screen, Ask) and "kate" in str(app.screen.query_one("#what", Static).render())
        assert "queue:ops" in app.screen.query_one("#field-0", Input).placeholder  # a queue somebody looks at
        await p.press(*"adam", "enter")  # only kate may offer it to a person
        await settle(app, p)
        assert "kate's to hand over" in list(app._notifications)[-1].message
        await p.press("o")
        await settle(app, p)
        await p.press(*"queue:ops", "tab", *"kate is ill", "enter")
        await settle(app, p)
        freed = svc.task(task["id"])
        assert (freed.state, freed.assignee, freed.queue) == ("ready", None, "ops")
        assert [h["data"].get("summary") for h in svc.case_detail(case.id)["history"]][-1] == "kate is ill"
        await svc.claim(freed.id, "adam")
        await svc.complete(freed.id, "adam")
        await p.press("o")
        await settle(app, p)
        assert not isinstance(app.screen, Ask) and "no open step" in list(app._notifications)[-1].message


async def test_a_step_claimed_during_the_question_stays_with_its_new_holder(console: Make, svc: DispatchService) -> None:
    await asyncio.sleep(0.005)  # so that it is listed first
    case = await svc.start_case("task", "Read the meter", assignee="kate")
    [task] = svc.case_detail(case.id)["tasks"]
    app = console(tab="cases")
    async with app.run_test(size=(120, 40), notifications=True) as p:
        await settle(app, p)
        await pick(app, p, "cases", case.id)
        await p.press("o")
        await settle(app, p)
        await svc.handoff(task["id"], "adam", queue="ops")
        await svc.claim(task["id"], "bob")
        await p.press(*"queue:ops", "enter")
        await settle(app, p)
        assert svc.task(task["id"]).assignee == "bob" and "now bob" in list(app._notifications)[-1].message


async def test_a_case_with_two_open_steps_asks_which(console: Make, svc: DispatchService,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    await asyncio.sleep(0.005)  # so that it is listed first
    case = await svc.start_case("task", "Read the meters", assignee="kate")
    [first] = svc.case_detail(case.id)["tasks"]
    detail, second = svc.case_detail, svc.cases(limit=2)[1]
    [other] = detail(second.id)["tasks"]
    monkeypatch.setattr(svc, "case_detail", lambda i: detail(i) | {"tasks": [first, other]})
    app = console(tab="cases")
    async with app.run_test(size=(120, 40), notifications=True) as p:
        await settle(app, p)
        for typed in ("3", "2"):
            await p.press("o")
            await settle(app, p)
            await p.press(typed, "tab", *"queue:eng", "enter")
            await settle(app, p)
        assert svc.task(first["id"]).assignee == "kate" and svc.task(other["id"]).queue == "eng"


async def test_a_shift_is_offered_and_accepted(console: Make, svc: DispatchService) -> None:
    await svc.claim(svc.work_for("adam")[0].id, "adam")
    app = console(tab="on_call")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        await p.press("o", *"kate", "enter")
        await settle(app, p)
        offered = app.rows["on_call"][0]
        assert (offered["what"], offered["who"], offered["state"]) == ("handover from adam", "kate", "offered")
    app = console("kate", tab="on_call")
    async with app.run_test(size=(120, 40), notifications=True) as p:
        await settle(app, p)
        await p.press("a", "enter")
        await settle(app, p)
        assert [r["state"] for r in app.rows["on_call"]] == ["on call", "accepted"]  # answered ones come last
        await pick(app, p, "on_call", "role:ops")
        await p.press("a")
        assert not isinstance(app.screen, Ask) and offered_keys(app) == {"o"}  # a role has nothing to accept
        assert "adam" in shown(app, "#on_call-detail")


async def test_priority_and_a_refusal_in_dispatchs_words(console: Make, svc: DispatchService) -> None:
    app = console(tab="cases")
    async with app.run_test(size=(120, 40), notifications=True) as p:
        await settle(app, p)
        row = app.rows["cases"][1]
        assert row["title"] == "Loop pressure is low"
        await pick(app, p, "cases", row["id"])
        await p.press("p", *"urgent", "enter")
        await settle(app, p)
        assert "urgent" in {c.priority for c in svc.cases()}
        assert offered_keys(app) == {"o", "p", "v", "e"}  # it isn't in triage
        [waits] = svc.triage_queue()
        await pick(app, p, "cases", waits.id)
        await svc.accept(waits.id, "kate")  # after it was read
        await p.press("a", "enter")
        await settle(app, p)
        said = list(app._notifications)[-1]
        assert said.title == "not done: accept" and "triage" in said.message


async def test_without_a_person_it_reads_and_asks_who(console: Make, svc: DispatchService) -> None:
    app = console(None, tab="work")
    async with app.run_test(size=(120, 40), notifications=True) as p:
        await settle(app, p)
        assert "dispatch --person" in shown(app, "#work-detail")
        await p.press("3")
        await settle(app, p)
        await p.press("a")
        assert not isinstance(app.screen, Ask) and "say who you are" in list(app._notifications)[-1].message


async def test_a_read_only_console_offers_no_actions(console: Make, svc: DispatchService) -> None:
    app = console(tab="work", read_only=True)
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        assert app.rows["work"] and "read only" in shown(app, "#status")
        for tab, keys in (("2", "cdlo"), ("3", "axmope"), ("4", "axwo")):
            await p.press(tab, *keys)
            await settle(app, p)  # a case's steps are read before its question
            assert not isinstance(app.screen, Ask) and not offered_keys(app), tab
        await p.press("question_mark")
        assert "hand off" not in str(app.screen.query_one(Static).render())


def test_form_values_take_the_type_the_form_names() -> None:
    form = {"n": {"type": "number"}, "any": True, "s": {"type": ["string", "null"]}, "i": {"type": ["integer", "null"]},
            "pick": {"enum": [1, 2]}, "x": {"type": "number"}}
    task = {"form": {"properties": form}}
    assert [f.name for f in _form(task)] == list(form)
    got = _typed(task, {"n": "1.5", "any": "a", "s": "12", "i": "3", "pick": "2", "x": "NaN"})
    assert got == {"n": 1.5, "any": "a", "s": "12", "i": 3, "pick": 2, "x": "NaN"}
    assert _typed(task, {"x": "1e999"}) == {"x": "1e999"}  # can't be sent as a number


async def test_terminal_commands_in_other_peoples_text_do_nothing(console: Make, svc: DispatchService) -> None:
    await svc.start_case("triage", "P\x1b[2J\x1b]52;c;aGk=\x07ump\x9b", triage=True, data={"k\x1b": "\x1b[H"})
    app = console(tab="triage")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        assert app.rows["cases"][0]["title"] == "P[2J]52;c;aGk=ump"
        assert "\x1b[2J" not in shown(app, "#cases-detail") and "\x07" not in shown(app, "#cases-detail")


async def test_double_keys_moves_and_turning_the_screen_keep_the_row(console: Make, svc: DispatchService) -> None:
    app = console(tab="cases")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        for opened in ("question_mark", "a"):
            await p.press(opened)
            assert isinstance(app.screen, Help | Ask)
            for _ in range(2):
                app.post_message(events.Key("escape", None))
            await settle(app, p)
            assert len(app.screen_stack) == 1
        table = app.query_one("#cases-rows", DataTable)
        table.move_cursor(row=1)
        app.action_act("priority")
        await p.pause(0.1)
        assert "Loop pressure is low" in str(app.screen.query_one("#what", Static).render())
        await p.press("escape")
        await svc.start_case("triage", "New", entities=["lt-3"])
        await p.press("r")
        await p.resize_terminal(48, 34)
        await settle(app, p)
        assert table.cursor_row == 2 and len(table.columns) == 2 and app.shown["cases"] == app.rows["cases"][2]["id"]
        await p.press("slash", *"freezer", "enter")
        assert table.row_count == 1
        await p.press("escape")
        assert table.row_count == 3


async def test_brackets_in_other_peoples_text_are_only_text(console: Make, svc: DispatchService) -> None:
    odd = "[/x] pump [red]"
    await svc.start_case("triage", odd, entities=[odd], data={"response": odd, odd: odd}, triage=True)
    app = console(tab="triage")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        assert odd in shown(app, "#cases-detail")
        await p.press("a")
        assert odd in str(app.screen.query_one("#what", Static).render())


@pytest.mark.parametrize("answer", [
    httpx.ConnectError("refused"), httpx.Response(401), httpx.Response(302, headers={"location": "https://x"}),
    httpx.Response(200, text="<html>"), httpx.Response(200, json={}),
])
async def test_a_dispatch_that_is_not_there_is_said_not_a_crash(answer: Any) -> None:
    def reply(r: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer  # type: ignore[no-any-return]

    app = DispatchConsole(Server("http://dispatch", transport=httpx.MockTransport(reply)), person="adam", splash=False)
    async with app.run_test(size=(120, 40)) as p:
        await p.pause(0.3)
        status = shown(app, "#status")
        assert "no answer from" in status or "DISPATCH_TOKEN" in status or "open that" in status or "isn't" in status \
            or "not as Dispatch does" in status, status


def test_dispatch_with_no_command_opens_the_console(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[DispatchConsole] = []
    monkeypatch.setattr(DispatchConsole, "run", lambda self: seen.append(self))
    monkeypatch.setenv("DISPATCH_URL", "http://lake:8100")
    monkeypatch.setenv("DISPATCH_TOKEN", "t")
    with pytest.raises(SystemExit) as ended:
        cli.main(["--tab", "triage", "--person", "adam", "--no-splash"])
    assert ended.value.code == 0
    app = seen[0]
    assert (app.server.url, app.person, app.first_tab) == ("http://lake:8100", "adam", "cases")
    assert app.server.http.headers["authorization"] == "Bearer t"
    with pytest.raises(SystemExit, match="no tab 'x'"):
        cli.main(["--tab", "x"])
    assert TABS == ["home", "work", "cases", "on_call", "processes"]


async def test_a_key_goes_to_another_piece(console: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_OS_LINKS", "conn=:8110,dispatch=:8100")
    opened: list[str] = []
    monkeypatch.setattr(DispatchConsole, "open_url", lambda self, url, new_tab=True: opened.append(url))
    app = console(tab="triage")
    async with app.run_test(size=(48, 34)) as p:
        await settle(app, p)
        await p.press("0", "2", "1")  # 2 is this one
        await p.pause()
        assert [url.rpartition(":")[2] for url in opened] == ["8110"]


async def test_a_step_someone_hands_you_is_yours_to_claim_and_not_to_release(console: Make, svc: DispatchService) -> None:
    step = svc.work_for("adam")[0]
    await svc.claim(step.id, "kate")
    await svc.handoff(step.id, "kate", person="adam")
    app = console(tab="on_call")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        await pick(app, p, "on_call", next(r["id"] for r in app.rows["on_call"] if r["state"] == "offered"))
        assert offered_keys(app) == {"a", "x", "o"}  # only kate can withdraw it
        await p.press("2")
        await settle(app, p)
        await pick(app, p, "work", step.id)
        assert "c" in offered_keys(app) and "l" not in offered_keys(app)
        await p.press("c", "enter")
        await settle(app, p)
        assert svc.task(step.id).assignee == "adam"
    await svc.handoff(step.id, "adam", person="kate")
    app = console(tab="on_call")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        await pick(app, p, "on_call", next(r["id"] for r in app.rows["on_call"] if r["state"] == "offered"))
        assert offered_keys(app) == {"w", "o"}  # it is adam's own offer


async def test_a_step_asks_for_the_decision_and_a_case_shows_it() -> None:
    from dispatch.bus import MemoryBus
    from dispatch.db import Database

    steps = [{"name": "go", "title": "Drive out?", "role": "ops", "decision": {"options": ["Drive out", "Stay home"]}}]
    steps.append({"name": "w"})
    cold = {"close_on": ["cleared"], "requires_decision": True, "steps": steps}
    svc = DispatchService(config(processes={"cold": cold, "triage": cold}), Database("memory"), MemoryBus("dispatch", "lake"))
    first, second = await svc.start_case("cold", "Kitchen is cold"), await svc.start_case("cold", "Bath is cold", key="k")
    server = Server("http://dispatch", None, httpx.ASGITransport(app=create_app(svc.cfg, svc, start=False)))
    app = DispatchConsole(server, person="adam", splash=False, tab="work")
    async with app.run_test(size=(120, 60)) as p:
        await settle(app, p)
        await pick(app, p, "work", svc.case_detail(first.id)["tasks"][0]["id"])
        await p.press("d")
        await p.pause(0.2)
        assert isinstance(app.screen, Ask) and "\n1 Drive out\n2 Stay home" in app.screen.about
        app.screen.query_one("#field-0", Input).value = "2"
        await p.press("enter")
        await settle(app, p)
        assert [d.decided for d in svc.decisions.of(first.id)] == ["Stay home"]
        await svc.claim(svc.case_detail(second.id)["tasks"][0]["id"], "adam")
        await svc.clear("k", "a", "cleared", {}, actor="sigint", hold=None)  # it closed by itself, so adam still has to say
        await p.press("1")
        await settle(app, p)
        assert "1 case closed before you said what you decided" in shown(app, "#home-view")
        await p.press("3")
        await settle(app, p)
        assert app.rows["cases"][0]["id"] == second.id and app.rows["cases"][0]["state"] == "undecided"
        await pick(app, p, "cases", second.id)
        assert "It closed before adam said what they decided" in shown(app, "#cases-detail")
        await p.press("v")
        await p.pause(0.2)
        app.screen.query_one("#field-0", Input).value = "Nothing"
        app.screen.query_one("#field-1", Input).value = "It warmed up"
        await p.press("enter")
        await settle(app, p)
        await pick(app, p, "cases", second.id)
        said = shown(app, "#cases-detail")
        assert "decision made: Nothing" in said and "It warmed up" in said and app.rows["cases"][0]["state"] != "undecided"


async def test_a_big_case_that_is_over_is_looked_back_on(console: Make, svc: DispatchService) -> None:
    """What happened is there to read, and the person adds the lesson (relay#59)."""
    from dispatch.retrospectives import RetrospectiveRule

    await svc.set_retrospective_rule(RetrospectiveRule(priority=Priority.HIGH), "adam", version=0)
    case = next(c for c in svc.cases() if c.title == "Freezer is warm")
    svc.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", ('{"_alerts": {"a-1": "open"}}', case.id))
    await svc.accept(case.id, "adam")
    await svc.update_case(case.id, "adam", close="fixed")
    assert svc.case(case.id).retrospective_owed_by == "adam"
    app = console(tab="cases")
    async with app.run_test(size=(120, 50)) as p:
        await settle(app, p)
        assert [r["id"] for r in app.rows["cases"] if r["state"] == "look back"] == [case.id]
        await pick(app, p, "cases", case.id)
        assert {"b", "n"} <= offered_keys(app) and "adam is asked to look back on it" in shown(app, "#cases-detail")
        await p.press("b")
        await settle(app, p)
        assert "adam accepted it after" in str(app.screen.query_one("#what", Static).content)
        app.screen.query_one("#field-0", Input).value = "Shut the lid hard"
        app.screen.query_one("#field-2", Input).value = "Buy a seal; ; Clean it"
        await p.press("enter")
        await settle(app, p)
        await pick(app, p, "cases", case.id)
        assert "Shut the lid hard" in shown(app, "#cases-detail") and "n" not in offered_keys(app)
    r = svc.retrospectives.of(case.id)
    assert r and [f.title for f in r.follow_ups] == ["Buy a seal", "Clean it"]


async def test_closing_a_case_says_what_is_still_on_and_can_set_it_aside_or_leave_it_closed() -> None:
    from .test_recipients import deliver, went_off
    from .test_shelf import node

    svc = await node()
    await deliver(svc, went_off("a-1"), went_off("a-2"), went_off("a-3"))
    cases = {c.data["alert_id"]: c.id for c in svc.cases()}
    server = Server("http://dispatch", None, httpx.ASGITransport(app=create_app(svc.cfg, svc, start=False)))
    app = DispatchConsole(server, person="adam", splash=False, tab="cases")

    async def close(alert: str, **typed: str) -> None:
        await pick(app, p, "cases", cases[alert])
        await p.press("e")
        await settle(app, p)
        assert isinstance(app.screen, Ask)
        assert "Still on: Front door open {10 min}\nIf it still is 1 h from now, a case opens again." in app.screen.about
        at = {f.name: i for i, f in enumerate(app.screen.fields)}
        for name, value in typed.items():
            app.screen.query_one(f"#field-{at[name]}", Input).value = value
        await p.press("enter")
        await settle(app, p)

    async with app.run_test(size=(120, 60)) as p:
        await settle(app, p)
        await close("a-1", close="Painting it", set_aside_for="4h")
        aside = svc.case_detail(cases["a-1"])["aside"]
        assert svc.case(cases["a-1"]).state == "open" and aside["reason"] == "Painting it"
        await close("a-2", close="done", or_stays_closed_because="We moved out")
        assert svc.case_detail(cases["a-2"])["stay_closed"] == {"by": "adam", "reason": "We moved out"}
        await close("a-3", close="done")
        assert svc.case_detail(cases["a-3"])["opens_again"]
        await pick(app, p, "cases", cases["a-3"])
        assert "a case opens again at" in shown(app, "#cases-detail")


@pytest.mark.parametrize("path", ["/cases/", "/api/projects"])
async def test_an_answer_that_comes_once_its_pane_is_gone_does_nothing(console: Make, path: str) -> None:
    app = console(tab="cases")
    asked, go_on, get = asyncio.Event(), asyncio.Event(), app.server.get

    async def slow(where: str, **params: Any) -> Any:
        if where.startswith(path):
            asked.set()
            await go_on.wait()
        return await get(where, **params)

    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        app.server.get = slow  # type: ignore[method-assign]
        app.shown.clear()
        await p.press("r")
        await asyncio.wait_for(asked.wait(), 10)
        await app.screen.query("#tabs").remove()  # as when the console closes before the answer is here
        go_on.set()
        await p.pause(0.3)
