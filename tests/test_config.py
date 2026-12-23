from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from dispatch.config import load_config
from dispatch.db import Database


def test_an_empty_token_variable_is_the_same_as_an_unset_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "dispatch.yaml"
    f.write_text("http: {token: from-the-file}")
    monkeypatch.setenv("DISPATCH_TOKEN", "")
    assert load_config(f).http.token == "from-the-file"
    f.write_text('http: {token: "${DISPATCH_TOKEN}"}')
    for value in ("", None):
        monkeypatch.setenv("DISPATCH_TOKEN", value) if value is not None else monkeypatch.delenv("DISPATCH_TOKEN")
        with pytest.raises(ValidationError, match="isn't set"):
            load_config(f)
    monkeypatch.setenv("DISPATCH_TOKEN", "s3")
    assert load_config(f).http.token == "s3"


@pytest.mark.parametrize("text", ["", "http: {port: 8000}", 'http: {token: ""}'])
def test_a_file_that_asks_for_no_token_still_runs_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    f = tmp_path / "dispatch.yaml"
    f.write_text(text)
    monkeypatch.setenv("DISPATCH_TOKEN", "")
    assert not load_config(f).http.token
    monkeypatch.delenv("DISPATCH_TOKEN")
    assert not load_config(f).http.token


def test_a_pattern_in_the_sql_is_refused_on_sqlite_as_postgres_would() -> None:
    db = Database("memory")
    with pytest.raises(ValueError, match="as a parameter"):
        db.query("SELECT 1 AS n WHERE 'a' LIKE 'a%'")
    assert db.query("SELECT 1 AS n WHERE 'a' LIKE ?", ("a%",)) == [{"n": 1}]
