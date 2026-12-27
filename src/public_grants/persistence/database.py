"""Creación de motores, sesiones y transacciones SQLite."""

from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker


def make_engine(database):
    path = Path(database)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)

    @event.listens_for(engine, "connect")
    def set_sqlite_pragmas(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


@contextmanager
def session_scope(factory):
    session = factory()
    try:
        with session.begin():
            yield session
    finally:
        session.close()


def session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def initialize_application(database, storage):
    """Inicializa el esquema Alembic y los directorios sin tocar otros almacenes."""
    from alembic.config import Config

    from alembic import command

    root = Path(__file__).resolve().parents[3]
    database_path = Path(database)
    if not database_path.is_absolute():
        database_path = Path.cwd() / database_path
    database_path.parent.mkdir(parents=True, exist_ok=True)
    storage_path = Path(storage)
    if not storage_path.is_absolute():
        storage_path = Path.cwd() / storage_path
    from ..documents.storage import DocumentStorage

    DocumentStorage(storage_path).initialize()
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    cfg.set_main_option(
        "sqlalchemy.url", "sqlite:///" + database_path.resolve().as_posix()
    )
    command.upgrade(cfg, "head")
    engine = make_engine(database_path)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            missing = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if missing:
                raise RuntimeError(f"La base de datos contiene violaciones FK: {missing!r}")
    finally:
        engine.dispose()
    return database_path.resolve()
