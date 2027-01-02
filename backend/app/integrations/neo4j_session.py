"""The one way application code opens a Neo4j session (CHG-642 DEPTIME642-002, DEPLOG642-001).

Every transaction carries the dependency timeout, so Neo4j itself ends one that runs too long or waits for another's
lock, and a failure is logged once before it reaches the caller.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from neo4j import Query, unit_of_work
from neo4j.exceptions import DriverError, Neo4jError

from app.core.config import Settings, shared_neo4j_driver
from app.core.dependency_log import NEO4J, report_failure


class TimedSession:
    """The parts of a Neo4j session the application uses, each limited to `timeout` seconds."""

    def __init__(self, session, timeout: float) -> None:
        self._session, self._timeout = session, timeout

    def run(self, query: str, **parameters: Any):
        return self._session.run(Query(query, timeout=self._timeout), **parameters)

    def execute_read(self, work: Callable, *args: Any, **kwargs: Any):
        return self._session.execute_read(unit_of_work(timeout=self._timeout)(work), *args, **kwargs)

    def execute_write(self, work: Callable, *args: Any, **kwargs: Any):
        return self._session.execute_write(unit_of_work(timeout=self._timeout)(work), *args, **kwargs)


@contextmanager
def neo4j_session(settings: Settings, **options: Any) -> Iterator[TimedSession]:
    try:
        with shared_neo4j_driver(settings).session(database=settings.neo4j_database, **options) as session:
            yield TimedSession(session, settings.dependency_timeout_seconds)
    except (Neo4jError, DriverError, OSError) as exc:
        report_failure(NEO4J, "graph", exc)
        raise
