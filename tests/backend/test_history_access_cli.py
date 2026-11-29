import getpass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
import sys
from unittest.mock import Mock
from uuid import UUID
import warnings

import pytest
from sqlalchemy import text

from scripts import manage_history_access as cli
from test_phase42_migrations import migration_database, upgrade


TOKEN = "synthetic-token-for-history-input-regression-42"


class Terminal(StringIO):
    def __init__(self, interactive):
        super().__init__(TOKEN + "\n")
        self.interactive = interactive
        self.reads = 0

    def isatty(self):
        return self.interactive

    def readline(self, *args, **kwargs):
        self.reads += 1
        return super().readline(*args, **kwargs)


@pytest.fixture
def issue_cli(migration_database, monkeypatch):
    engine = migration_database
    upgrade(engine, "0005_history_read_grants")
    monkeypatch.setattr(engine, "begin", Mock(wraps=engine.begin))
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(sys, "argv", [
        "manage_history_access", "--database", engine.url.database, "issue",
        "--role", "HISTORY_READER", "--label", "synthetic CLI test",
        "--starts-at", now.isoformat(), "--expires-at", (now + timedelta(hours=1)).isoformat(),
    ])
    monkeypatch.setattr(cli, "engine_from_env", lambda: engine)
    return engine


def assert_no_writes(engine):
    engine.begin.assert_not_called()
    with engine.connect() as conn:
        for table in ("actors", "access_tokens", "history_read_grants"):
            assert conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0


def assert_safe_exit(capsys, error, code, message):
    output = capsys.readouterr()
    assert error.code == code
    assert error.__context__ is None
    assert output.out == ""
    assert message in output.err
    assert TOKEN not in (output.out + output.err + str(error))


@pytest.mark.parametrize("interactive", [True, False], ids=["echo-unavailable", "redirected-stdin"])
def test_issue_never_reads_unsafe_stdin(issue_cli, monkeypatch, capsys, interactive):
    terminal = Terminal(interactive)
    monkeypatch.setattr(sys, "stdin", terminal)
    fallback = Mock(side_effect=getpass.fallback_getpass)
    monkeypatch.setattr(cli, "getpass", fallback)
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert terminal.reads == 0
    assert fallback.call_count == int(interactive)
    assert_no_writes(issue_cli)
    assert_safe_exit(capsys, error.value, 2, "hidden input" if interactive else "interactive terminal")


@pytest.mark.parametrize(
    ("reason", "attempt", "code", "message"),
    [
        ("warning", 1, 2, "hidden input"),
        ("warning", 2, 2, "hidden input"),
        ("eof", 1, 2, "hidden input"),
        ("terminal-error", 2, 2, "hidden input"),
        ("cancel", 1, 130, "cancelled"),
        ("cancel", 2, 130, "cancelled"),
    ],
)
def test_issue_interruption_discards_pending_token(issue_cli, monkeypatch, capsys, reason, attempt, code, message):
    terminal = Terminal(True)
    monkeypatch.setattr(sys, "stdin", terminal)
    calls = 0

    def prompt(_message):
        nonlocal calls
        calls += 1
        if calls < attempt:
            return TOKEN
        if reason == "warning":
            warnings.warn(TOKEN, getpass.GetPassWarning)
            pytest.fail("getpass continued past its warning")
        if reason == "eof":
            raise EOFError(TOKEN)
        if reason == "terminal-error":
            raise OSError(TOKEN)
        raise KeyboardInterrupt(TOKEN)

    monkeypatch.setattr(cli, "getpass", prompt)
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert calls == attempt
    assert terminal.reads == 0
    assert_no_writes(issue_cli)
    assert_safe_exit(capsys, error.value, code, message)


def test_issue_succeeds_with_hidden_prompt_and_stores_only_digest(issue_cli, monkeypatch, capsys):
    terminal = Terminal(True)
    monkeypatch.setattr(sys, "stdin", terminal)
    prompt = Mock(return_value=TOKEN)
    monkeypatch.setattr(cli, "getpass", prompt)
    cli.main()
    output = capsys.readouterr()
    token_id = UUID(output.out.strip())
    assert not output.err
    assert TOKEN not in output.out
    assert prompt.call_count == 2
    assert terminal.reads == 0
    with issue_cli.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM actors")) == 1
        row = conn.execute(text("""
            SELECT a.roles,t.token_sha256 FROM actors a JOIN access_tokens t ON t.actor_id=a.id
            WHERE t.id=:id
        """), {"id": token_id}).one()
    assert row.roles == ["HISTORY_READER"]
    assert row.token_sha256 == sha256(TOKEN.encode()).hexdigest()
