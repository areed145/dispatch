from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.config import load_config
from dispatch.db import Database
from dispatch.service import DispatchService

from .conftest import config

H = {"Authorization": "Bearer t"}


def client() -> TestClient:
    cfg = config(http={"token": "t"})
    svc = DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "lake"))
    return TestClient(create_app(cfg, svc))


def test_api_round_trip() -> None:
    with client() as c:
        assert c.get("/healthz").json()["ok"] is True
        assert c.get("/cases").status_code == 401
        assert "<title>dispatch</title>" in c.get("/").text  # the terminal console
        assert "<title>Dispatch</title>" in c.get("/web").text
        r = c.post("/cases", headers=H, json={"process": "triage", "title": "Leak", "entities": ["ent_SINK"]})
        assert r.status_code == 201
        case = r.json()
        [task] = c.get("/work", headers=H, params={"for": "adam"}).json()
        assert task["case_id"] == case["id"]
        assert c.post(f"/tasks/{task['id']}/claim", headers=H, json={"person": "adam"}).json()["state"] == "claimed"
        assert c.post(f"/tasks/{task['id']}/claim", headers=H, json={"person": "bea"}).status_code == 409
        c.post(f"/tasks/{task['id']}/complete", headers=H, json={"by": "adam", "result": {}})
        assert c.get("/queues", headers=H).json() == [{"queue": "eng", "waiting": 1, "escalated": 0}]
        done = c.post(f"/cases/{case['id']}/message", headers=H, json={"name": "cleared"}).json()
        assert done["state"] == "closed"
        assert c.get("/cases/nope", headers=H).status_code == 404
        assert {p["name"] for p in c.get("/api/processes", headers=H).json()} >= {"task", "queue_item", "triage"}
        assert c.get("/static/logo.svg").headers["content-type"] == "image/svg+xml"


def test_mcp_tools_list() -> None:
    import asyncio

    from dispatch.mcp_server import build_server

    cfg = config()
    mcp = build_server(DispatchService(cfg, Database("memory"), MemoryBus()))
    tools = asyncio.run(mcp.list_tools()) if hasattr(mcp, "list_tools") else asyncio.run(mcp.get_tools())
    names = {t.name for t in tools} if isinstance(tools, list) else set(tools)
    assert {"start_case", "my_work", "complete_task", "triage_queue", "accept_case", "decline_case", "merge_case"} <= names


def test_a_step_is_freed_over_mcp() -> None:
    import asyncio

    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from dispatch.mcp_server import build_server

    async def go() -> None:
        svc = DispatchService(config(), Database("memory"), MemoryBus())
        await svc.connect()
        case = await svc.start_case("task", "Read the meter", assignee="kim")
        [task] = svc.case_detail(case.id)["tasks"]
        async with Client(build_server(svc)) as c:
            for to in ({}, {"queue": ""}, {"queue": "ops", "agent": "seer"}):
                with pytest.raises(ToolError, match="exactly one of queue or agent"):
                    await c.call_tool("hand_off_task", {"task_id": task["id"], "by": "agent:seer"} | to)
            await c.call_tool("hand_off_task", {"task_id": task["id"], "by": "agent:seer", "queue": "ops", "note": "Kim is away"})
            freed = svc.task(task["id"])
            await c.call_tool("hand_off_task", {"task_id": task["id"], "by": "kim", "queue": "", "agent": "agent:seer"})
            assert svc.task(task["id"]).queue == "agent:seer"
            assert svc.case_detail(case.id)["history"][-1]["actor"] == "agent:kim", "whoever it says it is, it is an agent"
            other = await svc.start_case("task", "Read the other meter", assignee="kim")
            for tool, given in (("accept_case", {}), ("decline_case", {}), ("merge_case", {"into": other.id})):
                with pytest.raises(ToolError, match="person"):
                    await c.call_tool(tool, {"case_id": case.id, "person": "kim"} | given)
        assert (freed.state, freed.assignee, freed.queue) == ("ready", None, "ops")
        assert svc.case_detail(case.id)["history"][-2]["actor"] == "agent:seer"
        await svc.outbox.stop()

    asyncio.run(go())


def test_triage_over_http() -> None:
    with client() as c:
        svc: DispatchService = c.app.state.service  # type: ignore[attr-defined]
        import asyncio

        case = asyncio.run(
            svc.start_case(
                "triage", "Freezer warm", triage=True, source={"trigger": "t", "kind": "sigint.alert.opened", "ref": "a1"}
            )
        )
        other = asyncio.run(svc.start_case("triage", "Freezer warm again", triage=True))
        pending = c.get("/cases", headers=H, params={"triage": "pending"}).json()
        assert {x["id"] for x in pending} == {other.id, case.id}  # both opened within a millisecond: order not fixed
        assert c.post(f"/cases/{case.id}/accept", headers=H, json={"person": "adam"}).json()["triage"] == "accepted"
        assert c.post(f"/cases/{case.id}/accept", headers=H, json={"person": "adam"}).status_code == 409
        r = c.post(f"/cases/{other.id}/merge", headers=H, json={"by": "adam", "into": case.id})
        assert r.json()["triage"] == "merged"
        assert c.post("/cases/nope/decline", headers=H, json={"by": "adam"}).status_code == 404


def test_the_terminal_console_can_be_off_open_or_signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    mounted: list[dict[str, Any]] = []
    monkeypatch.setattr("dispatch.terminal.mount", lambda app, **kw: mounted.append(kw))

    def served(**http: Any) -> bool:
        cfg = config(http=http)
        app = create_app(cfg, DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "lake")), start=False)
        return TestClient(app).get("/", follow_redirects=False).headers.get("location") != "web"

    assert served(token="t") and mounted[-1]["sign_in"] and "--person" not in mounted[-1]["command"]
    assert served(token="t", console_sign_in=False, console_person="adam") and not mounted[-1]["sign_in"]
    assert mounted[-1]["command"][-3:] == ["--person", "adam", "--read-only"] and mounted[-1]["env"] == {"DISPATCH_TOKEN": "t"}
    assert "t" not in mounted[-1]["command"]
    assert served(token="t", console_sign_in=False, console_person="adam", console_act=True)
    assert mounted[-1]["command"][-1] == "adam"
    assert served() and mounted[-1]["command"][-1] == "--read-only"  # with no token there's nobody to ask either
    assert not served(console=False)
    assert not served(callers=[{"name": "agent:seer", "token": "s"}])  # nothing for it to read with
    assert len(mounted) == 4
    monkeypatch.setenv("DISPATCH_CONSOLE_SIGN_IN", "")
    assert load_config().http.console_sign_in


def test_a_caller_over_mcp_without_a_token_is_an_agent() -> None:
    from dispatch.mcp_server import agent_name

    names = {"kim": "agent:kim", " agent:seer ": "agent:seer", "agent": "agent", "": "agent", "service:conn": "agent:service:conn"}
    assert {n: agent_name(n) for n in names} == names
