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
    * The deliveries in metering.db only ever grow: a delivery is a new
      document, nothing is overwritten or deleted. A later copy therefore
      contains everything an earlier copy of shareomat.db refers to (backup
      order, concept 15.2). Only the derived day table (sdat_day_values,
      ADR-0033) is rewritten; it can be built again from the deliveries.
      Its tables are additive (CREATE … IF NOT EXISTS), so the schema
      version stays 1 and an older Shareomat keeps working with the file.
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
    # Day table (ADR-0033): derived from the series above, rebuilt from them at any time. One row per
    # CommunityID, metering point (upper case), local day and direction. Energy in whole Wh (exact, every
    # delivered value has at most 3 decimals in kWh). The masks have one bit per quarter hour of the local
    # day (bit 0 = first): all three values of the direction there, any value there, total differs from
    # LEG + grid by more than 1 Wh, by 1 Wh at most. `documents`: ids of sdat_documents whose values count.
    # A day that can't be stored exactly has one row with direction '' and the reason in `problem`.
    """
    CREATE TABLE IF NOT EXISTS sdat_day_values (
        community_id TEXT NOT NULL,
        metering_point_id TEXT NOT NULL,
        day TEXT NOT NULL,
        direction TEXT NOT NULL,
        rule_version INTEGER NOT NULL,
        total_wh INTEGER,
        local_wh INTEGER,
        residual_wh INTEGER,
        temporary INTEGER NOT NULL DEFAULT 0,
        estimated INTEGER NOT NULL DEFAULT 0,
        has_all BLOB,
        has_any BLOB,
        mismatched BLOB,
        rounded BLOB,
        documents TEXT NOT NULL DEFAULT '',
        problem TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (community_id, day, metering_point_id, direction)
    )
    """,
    # What the day table still has to compute: filled by the trigger below in the same transaction as
    # the stored series (also by an older Shareomat that doesn't know the day table yet).
    """
    CREATE TABLE IF NOT EXISTS sdat_day_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        community_id TEXT NOT NULL,
        metering_point_id TEXT NOT NULL,
        range_start TEXT NOT NULL,
        range_end TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sdat_day_jobs_range ON sdat_day_jobs(community_id, range_start, range_end)",
    """
    CREATE TRIGGER IF NOT EXISTS trg_sdat_day_job_series_insert AFTER INSERT ON sdat_series
    WHEN NEW.metering_point_id != ''
    BEGIN
        INSERT INTO sdat_day_jobs (community_id, metering_point_id, range_start, range_end)
        VALUES (NEW.community_id, UPPER(TRIM(NEW.metering_point_id)), NEW.interval_start, NEW.interval_end);
    END
    """,
    # rule_version of the day table; a different version means: build everything again.
    """
    CREATE TABLE IF NOT EXISTS sdat_day_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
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
