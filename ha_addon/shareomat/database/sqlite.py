# -*- coding: utf-8 -*-
"""
File: shareomat/database/sqlite.py

Purpose:
    SQLite connection handling and schema creation for the Shareomat
    administrative database. The tables are defined in
    shareomat.database.schema (schema 19); a schema-18 file is moved there
    by shareomat.database.migration19 on the first start.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Every call opens and closes its own short-lived connection — the
    database is shared between the settlement engine thread and the web
    server's request threads, and SQLite connections must not be shared
    across threads.

    Money and energy values are stored as TEXT (decimal string), never as
    REAL, so round-tripping through the database never loses precision to
    float rounding.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator

from shareomat.database.schema import COLUMN_ADDITIONS, SCHEMA_STATEMENTS, SCHEMA_VERSION

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path("data/shareomat.db")

_SCHEMA_VERSION = SCHEMA_VERSION

# Oldest schema the migration accepts; older installations update to 0.6.35 first (concept 19.2).
_OLDEST_MIGRATABLE = 18


class SchemaTooOldError(RuntimeError):
    """The database is older than schema 18: this version can't migrate it."""


class SchemaTooNewError(RuntimeError):
    """The database comes from a newer Shareomat version."""


def resolve_db_path() -> Path:
    """Return the configured database path (SHAREOMAT_DB_PATH env var, else the default)."""
    return Path(os.environ.get("SHAREOMAT_DB_PATH", str(DEFAULT_DB_PATH)))


def now_iso() -> str:
    """Return the current UTC timestamp as an ISO-8601 string for created_at/updated_at columns."""
    return datetime.now(timezone.utc).isoformat()


def date_to_str(value: date | None) -> str | None:
    """Serialize a date to 'YYYY-MM-DD' for storage, or None."""
    return value.isoformat() if value else None


def str_to_date(value: str | None) -> date | None:
    """Parse a 'YYYY-MM-DD' column value back into a date, or None."""
    return date.fromisoformat(value) if value else None


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open a short-lived connection with the project's standard pragmas and row factory."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        yield conn
    finally:
        conn.close()


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """Add any column of COLUMN_ADDITIONS missing on an existing table. Idempotent."""
    for table, columns in COLUMN_ADDITIONS.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _stored_schema_version(db_path: Path) -> int | None:
    """Highest recorded schema version; 0 for tables without a recorded version; None for a new database."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not tables - {"schema_migrations"}:
            return None
        if "schema_migrations" not in tables:
            return 0
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    finally:
        conn.close()


def init_db(db_path: Path) -> None:
    """Create the tables of a new database, or migrate a schema-18/19 one. Idempotent.

    Schema 18 and 19 go through the self-checking migrations, one after the
    other (18 → 19: shareomat.database.migration19, 19 → 20:
    shareomat.database.migration20). Each raises MigrationFailed and leaves
    the file as it was before that step when anything does not match. Older
    files are refused with SchemaTooOldError, newer ones with SchemaTooNewError.
    """
    stored = _stored_schema_version(db_path)
    if stored is not None and stored < _OLDEST_MIGRATABLE:
        raise SchemaTooOldError(
            f"{db_path} has schema {stored}; this version migrates from schema {_OLDEST_MIGRATABLE} only. "
            "Install Shareomat 0.6.35 first, start it once, then update.")
    if stored is not None and stored > SCHEMA_VERSION:
        raise SchemaTooNewError(f"{db_path} has schema {stored}, newer than {SCHEMA_VERSION} of this version")
    if stored == 18:
        from shareomat.database.migration19.runner import migrate_to_schema19
        migrate_to_schema19(db_path)
        stored = 19
    if stored == 19:
        from shareomat.database.migration20 import migrate_to_schema20
        migrate_to_schema20(db_path)
    with connect(db_path) as conn:
        with conn:
            for statement in SCHEMA_STATEMENTS:
                conn.execute(statement)
            _ensure_columns(conn)
            applied = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = ?", (SCHEMA_VERSION,)
            ).fetchone()
            if applied is None:
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (SCHEMA_VERSION, now_iso()),
                )
                logger.info("Database schema initialized at %s (version %d)", db_path, SCHEMA_VERSION)
