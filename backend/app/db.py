"""Database engine/session management.

SQLite is the default (single-replica deployment with a PVC).  Any SQLAlchemy
URL can be supplied via ``TM_DATABASE_URL`` -- e.g. PostgreSQL once the
``psycopg`` driver is installed.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .models import Base

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, settings: Settings) -> None:
        url = settings.resolved_database_url
        if url.startswith("sqlite:///"):
            db_path = Path(url[len("sqlite:///") :])
            if str(db_path) and str(db_path) != ":memory:":
                db_path.parent.mkdir(parents=True, exist_ok=True)
        connect_args = {}
        if url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
            connect_args["timeout"] = 30

        self.engine: Engine = create_engine(
            url,
            echo=settings.db_echo,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
        if url.startswith("sqlite"):
            self._configure_sqlite(self.engine)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            class_=Session,
        )

    @staticmethod
    def _configure_sqlite(engine: Engine) -> None:
        @event.listens_for(engine, "connect")
        def _set_pragmas(dbapi_connection, _connection_record):  # noqa: ANN001
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=30000")
            finally:
                cursor.close()

    def create_all(self) -> None:
        Base.metadata.create_all(self.engine)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        """Additive migrations for databases created by older releases."""
        from sqlalchemy import inspect, text

        inspector = inspect(self.engine)
        if "api_credentials" not in inspector.get_table_names():
            return
        columns = {column["name"] for column in inspector.get_columns("api_credentials")}
        if "model" not in columns:
            with self.engine.begin() as connection:
                connection.execute(
                    text("ALTER TABLE api_credentials ADD COLUMN model VARCHAR(128)")
                )
            logger.info("added api_credentials.model column")

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        self.engine.dispose()
