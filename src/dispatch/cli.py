"""``dispatch``: run the service, its MCP server, a local demo, or check a configuration."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import __version__
from .config import Config, load_config


def _serve(cfg: Config, a: argparse.Namespace) -> None:
    import uvicorn

    from .app import create_app

    uvicorn.run(create_app(cfg), host=a.host or cfg.http.host, port=a.port or cfg.http.port, log_level="info")


def _mcp(cfg: Config, a: argparse.Namespace) -> None:
    from .app import build_service
    from .mcp_server import build_server

    mcp = build_server(build_service(cfg))
    if a.transport == "http":
        mcp.run(transport="http", host="127.0.0.1", port=a.port or cfg.http.port + 1)
    else:
        mcp.run()


def _demo(cfg: Config, a: argparse.Namespace) -> None:
    """Start a case, work its task and close it, in memory, and print what happened."""
    from relay import Envelope, Source

    from .bus import MemoryBus
    from .db import Database
    from .service import DispatchService

    async def go() -> None:
        cfg.triggers = cfg.triggers or [{"name": "alerts", "open": "sigint.*.alert.opened",
                                          "close": "sigint.*.alert.closed", "key": ["data.alert_id"],
                                          "title": "Triage {data[monitor]}"}]
        bus = MemoryBus("dispatch", cfg.site)
        svc = DispatchService(cfg, Database("memory"), bus)
        await svc.connect()
        src = Source(service="sigint", site=cfg.site)
        await bus.deliver(Envelope(source=src, kind="sigint.alert.opened", entities=["ent_BOILER"],
                                   data={"alert_id": "a-1", "monitor": "boiler pressure", "severity": "warning"}))
        case = svc.cases()[0]
        print(f"opened  {case.id}  {case.title!r}  queue={svc.case_detail(case.id)['tasks'][0]['queue']}")
        await bus.deliver(Envelope(source=src, kind="sigint.alert.closed", entities=["ent_BOILER"],
                                   data={"alert_id": "a-1"}))
        detail = svc.case_detail(case.id)
        print(f"closed  {case.id}  outcome={detail['outcome']}")
        for h in detail["history"]:
            print(f"  {h['at']}  {h['kind']:<22} {h['actor']}")
        await svc.outbox.flush()
        print(f"published {len(bus.published) - 2} events on work.{cfg.site}.*")

    asyncio.run(go())


def _check(cfg: Config, a: argparse.Namespace) -> None:
    from .db import now
    from .oncall import on_call
    from .processes import Processes
    from .triggers import build

    procs = Processes(cfg.processes)
    trig = [build(t) for t in cfg.triggers]
    on = {r: on_call(r, now(), cfg.on_call, cfg.roles, []).people for r in cfg.on_call.rotas}
    pages = sorted(cfg.paging.escalation) if cfg.paging else []
    print(json.dumps({"site": cfg.site, "store": cfg.store.split("@")[-1], "relay": cfg.relay.enabled,
                      "processes": [p.name for p in procs.all()], "triggers": [t.name for t in trig],
                      "on_call": on, "pages": pages}, indent=2))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="dispatch", description="Dispatch: who does what about it, and by when.")
    p.add_argument("--version", action="version", version=f"dispatch {__version__}")
    p.add_argument("-c", "--config", help="YAML config (default $DISPATCH_CONFIG)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the API, the console and the triggers")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    m = sub.add_parser("mcp", help="run the MCP server")
    m.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    m.add_argument("--port", type=int)
    sub.add_parser("demo", help="open and close a case from a fake alert, in memory")
    sub.add_parser("check", help="load the config and list processes and triggers")
    a = p.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except Exception as e:  # a bad config is the commonest first-run problem: say what's wrong, plainly
        sys.exit(f"dispatch: {e}")
    {"serve": _serve, "mcp": _mcp, "demo": _demo, "check": _check}[a.cmd](cfg, a)
