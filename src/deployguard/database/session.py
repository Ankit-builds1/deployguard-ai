"""Database engine and session management for local SQLite."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import event, inspect
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from deployguard.config.settings import get_settings
from deployguard.database.models import Base


def _engine_for(url: str) -> AsyncEngine:
    engine = create_async_engine(url, echo=False, pool_pre_ping=True)

    @event.listens_for(engine.sync_engine, "connect")
    def configure(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")

    return engine


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _ensure_sqlite_dir(url: str) -> None:
    if url.startswith("sqlite+aiosqlite:///"):
        raw_path = url.removeprefix("sqlite+aiosqlite:///")
        if raw_path != ":memory:":
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


def get_engine(database_url: str | None = None) -> AsyncEngine:
    """Create or return the singleton AsyncEngine."""
    global _engine
    if database_url is not None:
        _ensure_sqlite_dir(database_url)
        return _engine_for(database_url)

    if _engine is None:
        settings = get_settings()
        url = settings.active_database_url
        _ensure_sqlite_dir(url)
        _engine = _engine_for(url)
    return _engine


def get_session_factory(engine: AsyncEngine | None = None) -> async_sessionmaker[AsyncSession]:
    """Return an async session factory."""
    global _session_factory
    if engine is not None:
        return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(), expire_on_commit=False, class_=AsyncSession
        )
    return _session_factory


@asynccontextmanager
async def get_session(engine: AsyncEngine | None = None) -> AsyncIterator[AsyncSession]:
    """Async context manager yielding a database session."""
    factory = get_session_factory(engine)
    async with factory() as session:
        yield session


def baseline(conn: Connection) -> None:
    revision = "b3c08d532a11"
    ctx = MigrationContext.configure(conn)
    current = ctx.get_current_revision()
    if current == revision:
        return
    if current == "eeff289561f1":
        Base.metadata.tables["profile_options"].create(conn, checkfirst=True)
        conn.exec_driver_sql("UPDATE alembic_version SET version_num='b3c08d532a11'")
        return
    if current:
        raise RuntimeError("Unsupported database revision. Back up the profile before migrating.")
    if not (set(inspect(conn).get_table_names()) - {"alembic_version"}):
        Base.metadata.create_all(conn)
    elif compare_metadata(ctx, Base.metadata):
        raise RuntimeError("Existing schema differs from the baseline. Back up and migrate first.")
    conn.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) PRIMARY KEY)"
    )
    conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('b3c08d532a11')")


async def init_db(engine: AsyncEngine | None = None) -> None:
    """Create all tables if they do not exist."""
    target_engine = engine or get_engine()
    async with target_engine.begin() as conn:
        await conn.run_sync(baseline)
