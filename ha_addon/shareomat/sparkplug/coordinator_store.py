# -*- coding: utf-8 -*-
"""
File: shareomat/sparkplug/coordinator_store.py

Purpose:
    coordinator.db: the demand forecasts and day-ahead prices that only serve
    the LEG data sent to Emsomat, kept apart from shareomat.db.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Kept in their own file since 0.6.30: until schema 20 a billing release
    refused on any commit to shareomat.db (PRAGMA data_version). Since schema
    20 the release checks revision counters per LEG instead, and these data,
    recomputable at any time, still don't belong into a backup.

    The tables are defined here (they left shareomat.db with schema 19), and
    the existing database functions are used with this path. Data here can be
    recomputed at any time, so nothing is copied over from shareomat.db.
"""

from __future__ import annotations

import os
from pathlib import Path

from shareomat.database.sqlite import connect

_COORDINATOR_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS consumption_forecasts (
        id INTEGER PRIMARY KEY,
        scope TEXT NOT NULL DEFAULT 'leg',
        participant_id TEXT NOT NULL DEFAULT '',
        slot_start TEXT NOT NULL,
        forecast_kwh REAL,
        quality TEXT NOT NULL,
        method TEXT NOT NULL,
        sample_count INTEGER NOT NULL DEFAULT 0,
        data_period_start TEXT,
        data_period_end TEXT,
        computed_at TEXT NOT NULL,
        UNIQUE(scope, participant_id, slot_start)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_consumption_forecasts_slot ON consumption_forecasts(slot_start)",
    """
    CREATE TABLE IF NOT EXISTS day_ahead_prices (
        id INTEGER PRIMARY KEY,
        slot_start TEXT NOT NULL UNIQUE,
        price_chf_kwh TEXT NOT NULL,
        computed_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_day_ahead_prices_slot ON day_ahead_prices(slot_start)",
)


class CoordinatorStoreError(RuntimeError):
    """The coordinator data would end up in the billing database."""


def coordinator_db_path(db_path: Path) -> Path:
    """coordinator.db lives next to shareomat.db, in the same persistent data directory.

    Never the same name, even if the main database is configured as coordinator.db.
    """
    name = "coordinator.db"
    if db_path.name.casefold() == name:
        name = "coordinator-data.db"
    return db_path.with_name(name)


def ensure_separate_from(db_path: Path, store: Path) -> None:
    """Refuse a store that is really the main database, for example through a link."""
    same = os.path.normcase(store.resolve()) == os.path.normcase(db_path.resolve())
    if not same and store.exists() and db_path.exists():
        same = os.path.samefile(store, db_path)
    if same:
        raise CoordinatorStoreError(f"{store} is the billing database; coordinator data is not written")


def init_coordinator_db(path: Path) -> None:
    """Create the two tables and their indexes if missing. Idempotent."""
    with connect(path) as conn:
        with conn:
            for statement in _COORDINATOR_STATEMENTS:
                conn.execute(statement)


__all__ = ["CoordinatorStoreError", "coordinator_db_path", "ensure_separate_from", "init_coordinator_db"]
