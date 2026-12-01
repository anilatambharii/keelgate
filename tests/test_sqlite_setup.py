"""A SQLite store whose setup fails must close the connection it opened."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

import pytest

from keelgate.approvals import SqliteApprovalStore
from keelgate.audit import SqliteAuditStore
from keelgate.capabilities import SqliteBudgetLedger, SqliteRevocationList
from keelgate.loop import SqliteCheckpointStore
from keelgate.memory import SqliteMemoryBackend
from keelgate.tools import SqliteIdempotencyStore

if TYPE_CHECKING:
    from pathlib import Path

STORES = [
    SqliteAuditStore,
    SqliteApprovalStore,
    SqliteBudgetLedger,
    SqliteRevocationList,
    SqliteCheckpointStore,
    SqliteMemoryBackend,
    SqliteIdempotencyStore,
]


def watch_connections(
    monkeypatch: pytest.MonkeyPatch, factory: type[sqlite3.Connection] = sqlite3.Connection
) -> list[sqlite3.Connection]:
    """Record every connection opened from here on."""
    opened: list[sqlite3.Connection] = []
    connect = sqlite3.connect

    def recording(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection: sqlite3.Connection = connect(*args, **{**kwargs, "factory": factory})
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", recording)
    return opened


def assert_closed(connection: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        connection.cursor()


@pytest.mark.parametrize("store", STORES)
def test_a_file_that_is_not_a_database_leaves_no_open_connection(
    store: type[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "not-a-database.db"
    path.write_bytes(b"this is not a database" * 100)
    opened = watch_connections(monkeypatch)

    with pytest.raises(sqlite3.DatabaseError, match="not a database"):
        store(path)

    [connection] = opened
    assert_closed(connection)
    path.unlink()  # Windows refuses this while a handle to the file is open


class Interrupted(BaseException):
    """Not an ``Exception``: stands for an interrupt or a cancellation during setup."""


@pytest.mark.parametrize("error", [sqlite3.OperationalError, Interrupted])
@pytest.mark.parametrize("step", ["execute", "executescript"])
@pytest.mark.parametrize("store", STORES)
def test_any_setup_failure_closes_the_connection_and_raises_the_original_error(
    store: type[Any],
    step: str,
    error: type[BaseException],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = error("injected")

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise original

    factory = type("Failing", (sqlite3.Connection,), {step: fail})
    opened = watch_connections(monkeypatch, factory)

    with pytest.raises(error) as caught:
        store(tmp_path / "store.db")

    assert caught.value is original
    [connection] = opened
    assert_closed(connection)
