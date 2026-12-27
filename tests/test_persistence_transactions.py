"""Persistencia transaccional sobre la base SQLite operativa."""

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from public_grants.persistence.database import (
    initialize_application,
    make_engine,
    session_factory,
    session_scope,
)
from public_grants.persistence.models import Conversation, Turn


def test_transaction_rolls_back_parent_when_dependent_write_fails(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    database = initialize_application("database/catalog.sqlite3", "storage")
    assert database == tmp_path / "database/catalog.sqlite3"
    assert (tmp_path / "storage").is_dir()
    engine = make_engine(database)
    sessions = session_factory(engine)
    try:
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            with session_scope(sessions) as session:
                session.add(Conversation(id="conversation", state={}))
                session.flush()
                session.add(Turn(id="turn", conversation_id="missing", sequence=1, status="running"))

        with session_scope(sessions) as session:
            assert session.get(Conversation, "conversation") is None
            assert session.get(Turn, "turn") is None
            session.add(Conversation(id="conversation", state={}))
            session.flush()
            session.add(Turn(id="turn", conversation_id="conversation", sequence=1, status="running"))

        with sessions() as session:
            turn, = session.scalars(select(Turn))
            assert turn.conversation_id == "conversation"
            assert session.get(Conversation, "conversation") is not None
    finally:
        engine.dispose()


def test_initialization_rejects_legacy_orphan_and_closes_integrity_connection(tmp_path, monkeypatch):
    from contextlib import closing
    import sqlite3

    from sqlalchemy import event

    from public_grants.persistence import database as persistence

    database = initialize_application(tmp_path / "existing.sqlite3", tmp_path / "storage")
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute(
            "INSERT INTO grants (id, source_id, official_id, deadline_original, source_metadata, created_at, updated_at) "
            "VALUES (?, ?, ?, '{}', '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            ("orphan", "missing", "123"),
        )

    engine = make_engine(database)
    closed = []
    event.listen(engine, "close", lambda connection, record: closed.append(connection))
    monkeypatch.setattr(persistence, "make_engine", lambda _: engine)
    try:
        with pytest.raises(RuntimeError, match=r"violaciones FK.*grants.*sources"):
            initialize_application(database, tmp_path / "storage")
        assert len(closed) == 1
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            closed[0].execute("SELECT 1")
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT id FROM grants").fetchall() == [("orphan",)]
    finally:
        engine.dispose()
