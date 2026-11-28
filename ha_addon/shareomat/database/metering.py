# -*- coding: utf-8 -*-
"""
File: shareomat/database/metering.py

Purpose:
    metering.db: the official SDAT-CH documents and series as delivered by
    the grid operator (ADR-0012 pt. 4), in their own file next to
    shareomat.db, and the revision counter per LEG that the billing release
    checks.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * metering.db only ever grows: a delivery is a new document, nothing is
      overwritten or deleted. A later copy therefore contains everything an
      earlier copy of shareomat.db refers to (backup order, concept 15.2).
    * It holds the identifiers as delivered (CommunityID, metering point id)
      and no reference into shareomat.db; billing joins them in code.
      SQLite can't check foreign keys across files: missing_released_sources()
      is the reference check (at startup and in every backup).
    * metering_revisions counts, per CommunityID, every stored document
      (triggers). A billing release compares it before and after its
      recomputation (ADR-0012 pt. 7).
    * Functions take the path of shareomat.db; the metering file is found
      next to it (metering_db_path).
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from shareomat.database.sqlite import connect, now_iso

METERING_FILENAME = "metering.db"
METERING_SCHEMA_VERSION = 1

METERING_STATEMENTS: tuple[str, ...] = (
    # One row per received SDAT file (imported or not, with the reason). Only the series of this
    # installation's LEGs are kept; the raw file stays in the receive archive.
    """
    CREATE TABLE IF NOT EXISTS sdat_documents (
        id INTEGER PRIMARY KEY,
        sha256 TEXT NOT NULL UNIQUE,
        file_name TEXT NOT NULL,
        origin TEXT NOT NULL DEFAULT '',
        document_type TEXT NOT NULL DEFAULT '',
        document_id TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT '',
        source_created_at TEXT,
        sender_eic TEXT NOT NULL DEFAULT '',
        sender_role TEXT NOT NULL DEFAULT '',
        report_start TEXT,
        report_end TEXT,
        acknowledgement_requested INTEGER NOT NULL DEFAULT 0,
        community_id TEXT NOT NULL DEFAULT '',
        outcome TEXT NOT NULL,
        reason_code TEXT NOT NULL DEFAULT '',
        message TEXT NOT NULL DEFAULT '',
        series_count INTEGER NOT NULL DEFAULT 0,
        foreign_series_count INTEGER NOT NULL DEFAULT 0,
        first_checked_at TEXT NOT NULL,
        checked_at TEXT NOT NULL
    )
    """,
    # One flow of one metering point (E66) or of the LEG per grid area (E31). observations:
    # "value;condition" per quarter hour from interval_start, joined by "|", values as delivered.
    """
    CREATE TABLE IF NOT EXISTS sdat_series (
        id INTEGER PRIMARY KEY,
        document_ref INTEGER NOT NULL REFERENCES sdat_documents(id),
        block_id TEXT NOT NULL DEFAULT '',
        metering_point_id TEXT NOT NULL DEFAULT '',
        grid_area_eic TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL,
        energy_type TEXT NOT NULL,
        product_id TEXT NOT NULL,
        community_id TEXT NOT NULL,
        interval_start TEXT NOT NULL,
        interval_end TEXT NOT NULL,
        observations TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sdat_series_period ON sdat_series(interval_start, interval_end)",
    "CREATE INDEX IF NOT EXISTS idx_sdat_series_document ON sdat_series(document_ref)",
    "CREATE INDEX IF NOT EXISTS idx_sdat_series_point ON sdat_series(community_id, metering_point_id, interval_start)",
    """
    CREATE TABLE IF NOT EXISTS metering_revisions (
        community_ref TEXT PRIMARY KEY,
        revision INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_metering_revision_document_insert AFTER INSERT ON sdat_documents
    BEGIN
        INSERT OR IGNORE INTO metering_revisions (community_ref, revision) VALUES (NEW.community_id, 0);
        UPDATE metering_revisions SET revision = revision + 1 WHERE community_ref = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_metering_revision_document_update AFTER UPDATE ON sdat_documents
    BEGIN
        INSERT OR IGNORE INTO metering_revisions (community_ref, revision) VALUES (NEW.community_id, 0);
        UPDATE metering_revisions SET revision = revision + 1 WHERE community_ref = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_metering_revision_series_insert AFTER INSERT ON sdat_series
    BEGIN
        INSERT OR IGNORE INTO metering_revisions (community_ref, revision) VALUES (NEW.community_id, 0);
        UPDATE metering_revisions SET revision = revision + 1 WHERE community_ref = NEW.community_id;
    END
    """,
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    )
    """,
)

_READY: set[str] = set()
_READY_LOCK = threading.Lock()


class MeteringSchemaError(RuntimeError):
    """metering.db comes from a newer Shareomat version."""


# ── Public functions ─────────────────────────────────────────────────────────


def metering_db_path(db_path: Path) -> Path:
    """metering.db lives next to shareomat.db; never the same file, even if the main database is named so."""
    db_path = Path(db_path)
    name = METERING_FILENAME if db_path.name.casefold() != METERING_FILENAME else "metering-data.db"
    return db_path.with_name(name)


def init_metering_db(path: Path) -> None:
    """Create the tables if missing and record the version. Idempotent; refuses a newer file."""
    with connect(path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "schema_migrations" in tables:
            stored = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] or 0
            if stored > METERING_SCHEMA_VERSION:
                raise MeteringSchemaError(f"{path} has metering schema {stored}, newer than {METERING_SCHEMA_VERSION}")
        with conn:
            for statement in METERING_STATEMENTS:
                conn.execute(statement)
            if conn.execute("SELECT 1 FROM schema_migrations WHERE version = ?",
                            (METERING_SCHEMA_VERSION,)).fetchone() is None:
                conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                             (METERING_SCHEMA_VERSION, now_iso()))


@contextmanager
def connect_metering(db_path: Path) -> Iterator[sqlite3.Connection]:
    """A connection to the metering.db next to `db_path` (shareomat.db), created on first use."""
    path = metering_db_path(db_path)
    key = str(path.resolve()) if path.exists() else str(path)
    if key not in _READY or not path.exists():
        with _READY_LOCK:
            init_metering_db(path)
            _READY.add(str(path.resolve()))
    with connect(path) as conn:
        yield conn


def metering_revision(db_path: Path, community_ref: str) -> int:
    """How many SDAT documents/series of this CommunityID were stored so far (0 if none)."""
    with connect_metering(db_path) as conn:
        row = conn.execute("SELECT revision FROM metering_revisions WHERE community_ref = ?",
                           (community_ref,)).fetchone()
    return row["revision"] if row else 0


def total_metering_revision(db_path: Path) -> int:
    """Sum of the revisions of every CommunityID (one LEG per installation until P8)."""
    with connect_metering(db_path) as conn:
        return conn.execute("SELECT COALESCE(SUM(revision), 0) FROM metering_revisions").fetchone()[0]


def missing_released_sources(db_path: Path) -> list[str]:
    """SHA-256 of source files of released runs that are not in metering.db (the cross-file reference check)."""
    with connect(db_path) as conn:
        wanted = {r["sha256"] for r in conn.execute(
            "SELECT DISTINCT s.sha256 FROM billing_sources s JOIN billing_runs r ON r.id = s.billing_run_id "
            "WHERE r.status = 'released'")}
    if not wanted:
        return []
    with connect_metering(db_path) as conn:
        present = {r["sha256"] for r in conn.execute("SELECT sha256 FROM sdat_documents")}
    return sorted(wanted - present)
