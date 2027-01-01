"""Where the MCP server listens, and when it won't (areed145/relay#738)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from dispatch import cli, mcp_server

CALLERS = 'http: {callers: [{name: "agent:claude", token: "a-token-of-its-own"}]}\n'


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []

    class Server:
        def run(self, **kw: Any) -> None:
            got.append(kw)

    monkeypatch.setattr(mcp_server, "build_server", lambda svc: Server())
    return got


def config(tmp: Path, more: str = "") -> str:
    (tmp / "c.yaml").write_text(f"site: lake\nstore: memory\n{more}")
    return str(tmp / "c.yaml")


def test_it_answers_only_this_machine_unless_told(tmp_path: Path, ran: list[dict[str, Any]]) -> None:
    cli.main(["-c", config(tmp_path), "mcp", "--transport", "http"])
    assert [(r["host"], r["port"]) for r in ran] == [("127.0.0.1", 8101)]


def test_it_opens_to_others_once_each_agent_has_a_token(tmp_path: Path, ran: list[dict[str, Any]]) -> None:
    cli.main(["-c", config(tmp_path, CALLERS), "mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "9000"])
    assert [(r["host"], r["port"]) for r in ran] == [("0.0.0.0", 9000)]


def test_it_does_not_open_to_others_while_it_lets_anyone_in(tmp_path: Path, ran: list[dict[str, Any]]) -> None:
    with pytest.raises(SystemExit, match="http.callers"):
        cli.main(["-c", config(tmp_path), "mcp", "--transport", "http", "--host", "0.0.0.0"])
    assert ran == []
