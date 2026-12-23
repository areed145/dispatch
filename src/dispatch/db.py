"""Storage: SQLite for local runs, Postgres at a hub. One small wrapper so the service code writes SQL once.

``Database("sqlite:///var/lib/dispatch/dispatch.db")``, ``Database("postgresql://dispatch@db/dispatch")``, ``Database("memory")``.
Write SQL with ``?`` placeholders; the wrapper turns them into ``%s`` for Postgres. In DDL, ``{serial}`` becomes the
dialect's auto-increment primary key.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def now() -> datetime:
    return datetime.now(UTC)


def iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).isoformat(timespec="milliseconds") if t else None


def parse_time(v: Any) -> datetime | None:
    if v is None or isinstance(v, datetime):
        return v
    return datetime.fromisoformat(str(v))


def dumps(v: Any) -> str:
    return json.dumps(v, sort_keys=True, default=str)


def loads(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str | bytes) else v


class Database:
    def __init__(self, url: str | None = None) -> None:
        url = url or "memory"
        self.url = url
        self._lock = threading.RLock()
        self._conn: Any
        if url.startswith(("postgres://", "postgresql://")):
            import psycopg

            self.dialect = "postgres"
            self._conn = psycopg.connect(url, autocommit=False)
        else:
            self.dialect = "sqlite"
            path = ":memory:" if url == "memory" else url.removeprefix("sqlite:///")
            if path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
        self._depth = 0
        self.tx = 0  # counts outer transactions, so the outbox knows which events were written in one step

    def _sql(self, sql: str) -> str:
        if "%" in sql:  # Postgres's driver reads it as a parameter, so a pattern goes in as one
            raise ValueError("write a pattern with % as a parameter, not in the SQL")
        return sql.replace("?", "%s") if self.dialect == "postgres" else sql

    def script(self, ddl: str) -> None:
        serial = "BIGSERIAL PRIMARY KEY" if self.dialect == "postgres" else "INTEGER PRIMARY KEY AUTOINCREMENT"
        with self.transaction() as cur:
            for stmt in ddl.replace("{serial}", serial).split(";"):
                if stmt.strip():
                    cur.execute(stmt)

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        """One transaction; nested calls join the outer one."""
        with self._lock:
            cur = self._conn.cursor()
            outer = self._depth == 0
            if outer:
                self.tx += 1
            if outer and self.dialect == "sqlite":
                cur.execute("BEGIN")
            self._depth += 1
            try:
                yield cur
            except BaseException:
                self._depth -= 1
                if outer:
                    self._conn.rollback()
                raise
            self._depth -= 1
            if outer:
                self._conn.commit()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self.transaction() as cur:
            cur.execute(self._sql(sql), tuple(params))
            return int(cur.rowcount or 0)

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self.transaction() as cur:
            cur.execute(self._sql(sql), tuple(params))
            cols = [d[0] for d in cur.description or ()]
            return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

    def one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()
