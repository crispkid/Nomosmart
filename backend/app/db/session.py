from __future__ import annotations

from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.dependency_log import POSTGRESQL, report_failure


def database_session_options(statement_timeout_ms: int, idle_in_transaction_timeout_ms: int) -> str:
    options = []
    if statement_timeout_ms:
        options.append(f"-c statement_timeout={statement_timeout_ms}")
    if idle_in_transaction_timeout_ms:
        options.append(f"-c idle_in_transaction_session_timeout={idle_in_transaction_timeout_ms}")
    return " ".join(options)


def transaction_timeout_statements(statement_timeout_ms: int, idle_in_transaction_timeout_ms: int) -> list[str]:
    """CHG-614 POOLMODE614-001: the SET LOCAL statements that replace startup options behind a transaction-mode pooler."""
    statements = []
    if statement_timeout_ms:
        statements.append(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
    if idle_in_transaction_timeout_ms:
        statements.append(f"SET LOCAL idle_in_transaction_session_timeout = {int(idle_in_transaction_timeout_ms)}")
    return statements


def _connect_args(timeout_seconds: int, options: str) -> dict:
    return {"connect_timeout": timeout_seconds, **({"options": options} if options else {})}


# SQLSTATE classes that mean PostgreSQL itself failed: connection, sign-in, resources, shutdown, system and internal errors,
# and a query stopped by its time limit. Conflicts, constraints and lock refusals are part of normal work.
_DATABASE_FAILURES = ("08", "28", "53", "57", "58", "XX")


def _connection_category(message: str) -> str:
    """psycopg2 reports a failed connection as text only. The text decides the category and is never logged."""
    if "timeout expired" in message:
        return "timeout"
    if "authentication failed" in message or "pg_hba.conf" in message or "role \"" in message:
        return "authentication"
    return "unreachable"


def _report_database_failure(context) -> None:
    """DEPLOG642-001: log a lost or refused connection and a failing server; never the statement or its parameters."""
    if context.is_pre_ping:
        return  # the pool replaces the connection; the operation itself has not failed
    code = getattr(context.original_exception, "pgcode", None) or ""
    if context.connection is None or context.is_disconnect or code.startswith(_DATABASE_FAILURES):
        report_failure(POSTGRESQL, "connect" if context.connection is None else "query", context.original_exception,
                       category=None if code else _connection_category(str(context.original_exception)))


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    settings = get_settings()
    pooled = settings.db_pooler_mode == "transaction"
    options = "" if pooled else database_session_options(settings.db_statement_timeout_ms,
                                                         settings.db_idle_in_transaction_timeout_ms)
    engine = create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        connect_args=_connect_args(settings.dependency_timeout_seconds, options),
    )
    event.listen(engine, "handle_error", _report_database_failure)
    statements = transaction_timeout_statements(settings.db_statement_timeout_ms,
                                                settings.db_idle_in_transaction_timeout_ms) if pooled else []
    if statements:
        @event.listens_for(engine, "begin")
        def _set_local_timeouts(connection) -> None:
            # A raw cursor: executing through `connection` here would begin a second transaction. SET takes no
            # snapshot, so a later SET TRANSACTION ISOLATION LEVEL in the same transaction still works.
            cursor = connection.connection.cursor()
            try:
                for statement in statements:
                    cursor.execute(statement)
            finally:
                cursor.close()
    return engine


@lru_cache(maxsize=1)
def get_direct_engine() -> Engine:
    """CHG-614 DIRECT614-001: a direct PostgreSQL connection for session-level state; DATABASE_URL's engine when unset."""
    settings = get_settings()
    url = settings.database_direct_url.get_secret_value().strip()
    if not url:
        return get_engine()
    options = database_session_options(settings.db_statement_timeout_ms, settings.db_idle_in_transaction_timeout_ms)
    engine = create_engine(url, pool_pre_ping=True, pool_size=2, max_overflow=2, pool_timeout=settings.db_pool_timeout_seconds,
                           connect_args=_connect_args(settings.dependency_timeout_seconds, options))
    event.listen(engine, "handle_error", _report_database_failure)
    return engine


def get_direct_session_factory() -> sessionmaker[Session]:
    return _session_factory(get_direct_engine())


def get_session_factory() -> sessionmaker[Session]:
    # DBSESS544-001: one sessionmaker per engine; clearing the engine cache yields a new factory.
    return _session_factory(get_engine())


@lru_cache(maxsize=2)  # the application engine and the direct engine (CHG-614)
def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def get_db() -> Generator[Session, None, None]:
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def release_connection(session: Session) -> None:
    """CHG-606 ASKDB606-001: end SESSION's transaction so its pooled connection is returned before a model call.

    Question paths call this right before waiting on a provider; loaded objects stay usable (the factory
    does not expire on commit) and the next read takes a connection again for as long as it runs."""
    if session.in_transaction():
        session.commit()
