"""A SQLite store that is dropped without ``close()`` must still release its connection.

Python 3.13 reports an unclosed connection as a ``ResourceWarning`` when it is collected. Stores
that callers build and forget, such as the default stores inside ``AuditLog`` and
``ApprovalQueue``, would otherwise raise it, and ``filterwarnings = error`` turns it into a failure.
"""

from __future__ import annotations

import gc
import sqlite3
import warnings
from typing import TYPE_CHECKING, Any

import pytest

from keelgate.approvals import ApprovalQueue
from keelgate.audit import AuditLog
from tests.test_sqlite_setup import STORES, assert_closed, watch_connections

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("store", STORES)
def test_a_dropped_store_closes_its_connection(
    store: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = watch_connections(monkeypatch)
    instance = store(":memory:")
    [connection] = opened
    connection.execute("SELECT 1")  # open and usable while the store lives

    del instance
    gc.collect()

    assert_closed(connection)


@pytest.mark.parametrize("store", STORES)
def test_closing_a_store_and_then_dropping_it_is_quiet(
    store: type[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = watch_connections(monkeypatch)
    instance = store(tmp_path / "store.db")
    instance.close()
    [connection] = opened
    assert_closed(connection)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        del instance
        gc.collect()


@pytest.mark.parametrize("make", [AuditLog, ApprovalQueue])
def test_the_default_store_inside_a_log_or_queue_is_released_with_it(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = watch_connections(monkeypatch)
    # ApprovalQueue needs an audit log; build one the queue owns alone
    instance = make() if make is AuditLog else make(audit=AuditLog())
    assert opened
    connections = list(opened)

    del instance
    gc.collect()

    for connection in connections:
        assert_closed(connection)


def test_a_dropped_langgraph_sqlite_store_closes_its_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("langgraph.checkpoint.sqlite")
    from keelgate.loop.langgraph_store import LangGraphCheckpointStore

    opened = watch_connections(monkeypatch)
    instance = LangGraphCheckpointStore.sqlite()
    [connection] = opened

    del instance
    gc.collect()

    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        connection.cursor()
