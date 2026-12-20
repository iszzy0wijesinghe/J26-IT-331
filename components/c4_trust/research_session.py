"""Database sessions restricted to the local research schema."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from components.c4_trust.research_db import (
    require_local_engine,
    verify_research_schema,
)
from shared.config.settings import get_settings

SessionFactory = Callable[[], AbstractContextManager[Session]]


def open_research_engine() -> Engine:
    engine = create_engine(
        get_settings().database_url,
        poolclass=NullPool,
    )

    require_local_engine(engine)

    return engine


def build_research_session_factory(
    engine: Engine,
) -> SessionFactory:
    require_local_engine(engine)

    if not isinstance(engine.pool, NullPool):
        raise RuntimeError("Dedicated research connections required")

    @contextmanager
    def open_session() -> Iterator[Session]:
        with engine.connect() as connection:
            connection.exec_driver_sql(
                'SET search_path TO "c4_research_local", pg_catalog'
            )

            verify_research_schema(connection)
            connection.commit()

            with Session(bind=connection) as session:
                yield session

    return open_session
