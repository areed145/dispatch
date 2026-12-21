from __future__ import annotations

from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.bus import MemoryBus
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
        assert "<title>Dispatch</title>" in c.get("/").text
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
    assert {"start_case", "my_work", "complete_task"} <= names
