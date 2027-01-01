"""``dispatch``: open the terminal console, run the service, its MCP server or a local demo, or check a configuration."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

from . import __version__
from .config import Config, load_config


def _console(cfg: Config, a: argparse.Namespace) -> None:
    try:
        from .console import Server
        from .tui import MOVED, TABS, DispatchConsole
    except ImportError as e:
        sys.exit(f"dispatch: the console needs the tui extra: pip install 'dispatch-work[tui]' ({e})")
    if a.tab not in (*TABS, *MOVED):
        sys.exit(f"dispatch: no tab {a.tab!r}: one of {', '.join(TABS)}")
    url = a.url or os.environ.get("DISPATCH_URL") or f"http://127.0.0.1:{cfg.http.port}"
    person = a.person or os.environ.get("DISPATCH_PERSON")
    app = DispatchConsole(Server(url, cfg.http.token), person=person, tab=a.tab, read_only=a.read_only,
                          splash=not a.no_splash and "NO_COLOR" not in os.environ)  # fmt: skip
    app.run()
    sys.exit(app.return_code or 0)


def _serve(cfg: Config, a: argparse.Namespace) -> None:
    import uvicorn

    from .app import create_app

    cfg.http.host, cfg.http.port = a.host or cfg.http.host, a.port or cfg.http.port  # the served console reads them
    uvicorn.run(create_app(cfg), host=cfg.http.host, port=cfg.http.port, log_level="info")


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _mcp(cfg: Config, a: argparse.Namespace) -> None:
    from .app import build_service
    from .mcp_server import build_server

    if a.transport == "http" and a.host not in LOOPBACK and not cfg.http.callers:
        raise SystemExit(f"{a.host} is open to other machines, and without http.callers the MCP server lets anyone in")
    mcp = build_server(build_service(cfg))
    if a.transport == "http":
        mcp.run(transport="http", host=a.host, port=a.port or cfg.http.port + 1)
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
                      "routines": {n: r.next(now(), cfg.on_call.tz) for n, r in cfg.routines.items()},
                      "on_call": on, "pages": pages}, indent=2, default=str))


def _rebuilt(cfg: Config, a: argparse.Namespace) -> None:
    """Nobody is paged for a while about what began before the old Dispatch stopped, and here is what that is."""
    from .app import build_service
    from .db import iso, now, parse_time
    from .models import CaseState
    from .paging import site_of
    from .rebuilt import began
    from .settings import parse_duration

    svc = build_service(cfg)
    if a.done:
        svc.rebuilt.over()
        return
    try:
        stopped, wait = parse_time(a.stopped), parse_duration(a.wait)
    except ValueError as e:
        sys.exit(f"dispatch: {e}")
    if stopped is None or stopped.tzinfo is None:
        sys.exit("dispatch: say with --stopped when the old Dispatch stopped, with its time zone: 2027-01-01T14:05-06:00")
    if stopped > now():
        sys.exit(f"dispatch: {a.stopped} is still to come, and alarms until then would page nobody")
    svc.rebuilt.wait(stopped, until := now() + wait)
    look = [c for c in svc.cases(state=CaseState.OPEN, limit=10_000) if c.copied is None and began(c) <= stopped]
    print(json.dumps({"stopped": iso(stopped), "until": iso(until), "cases": [
        {"id": c.id, "title": c.title, "site": site_of(c), "opened": iso(c.opened),
         "quiet": c.aside.kind if c.aside else None,
         "steps": [{"title": t["title"], "assignee": t["assignee"], "queue": t["queue"]}
                   for t in svc.case_detail(c.id)["tasks"] if t["state"] in ("ready", "claimed")]}
        for c in look]}, indent=2))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="dispatch", description="Dispatch: who does what about it, and by when. "
                                "With no command, opens the terminal console on a running Dispatch.")
    p.add_argument("--version", action="version", version=f"dispatch {__version__}")
    p.add_argument("-c", "--config", help="YAML config (default $DISPATCH_CONFIG)")
    c = p.add_argument_group("console (the default)")
    c.add_argument("--url", help="the Dispatch to open (default $DISPATCH_URL, else this machine's)")
    c.add_argument("--person", help="who you are, when the token doesn't say (default $DISPATCH_PERSON)")
    c.add_argument("--tab", default="home", help="the tab to open on, such as work or cases")
    c.add_argument("--read-only", action="store_true", help="only show things: offer no actions")
    c.add_argument("--no-splash", action="store_true", help="skip the banner")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="run the API, the terminal console, the web page and the triggers")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    m = sub.add_parser("mcp", help="run the MCP server")
    m.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    m.add_argument("--host", default="127.0.0.1", help="for http: another than this machine only with http.callers set")
    m.add_argument("--port", type=int)
    sub.add_parser("demo", help="open and close a case from a fake alert, in memory")
    sub.add_parser("check", help="load the config and list its processes, triggers and routines")
    r = sub.add_parser("rebuilt", help="after the store was put back from a backup, and before serving: page nobody for a "
                                       "while about what began before the old Dispatch stopped, and list it")
    r.add_argument("--stopped", help="when the old Dispatch stopped, such as 2027-01-01T14:05-06:00")
    r.add_argument("--wait", default="1h", help="how long there is to go through the list (1h)")
    r.add_argument("--done", action="store_true", help="it was gone through: what is left pages now")
    a = p.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except Exception as e:  # a bad config is the commonest first-run problem: say what's wrong, plainly
        sys.exit(f"dispatch: {e}")
    {None: _console, "serve": _serve, "mcp": _mcp, "demo": _demo, "check": _check, "rebuilt": _rebuilt}[a.cmd](cfg, a)
