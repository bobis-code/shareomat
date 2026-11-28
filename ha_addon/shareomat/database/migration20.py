# -*- coding: utf-8 -*-
"""
File: shareomat/database/migration20.py

Purpose:
    Schema 19 → 20: the SDAT documents and series move from shareomat.db
    into metering.db (ADR-0012 pt. 4, step P5), self-checking like the
    schema-19 migration (concept 15.4).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    1. A verified copy of shareomat.db is made next to it.
    2. The new metering.db is built in migration/<time>/ from that copy;
       every row is compared column by column, plus integrity_check.
    3. Only when everything matches: the new file is put in place (a
       leftover metering.db of a start that broke off is moved aside), and
       then the SDAT tables are dropped from shareomat.db, which records
       schema 20 and is rebuilt (VACUUM).
    4. Otherwise nothing is switched, the copies are removed and
       MigrationFailed is raised (maintenance mode).
    A start that breaks off between 3a and 3b finds schema 19 with its SDAT
    tables again and repeats the migration.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from shareomat.database.metering import METERING_STATEMENTS, metering_db_path
from shareomat.database.migration19.report import HARD, MigrationReport, finding, write_report
from shareomat.database.migration19.runner import MIGRATION_DIRNAME, MigrationFailed

logger = logging.getLogger(__name__)

FROM_VERSION = 19
TO_VERSION = 20
_TABLES = ("sdat_documents", "sdat_series")


# ── Private helpers ──────────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def _backup_copy(db_path: Path, stamp: str) -> Path:
    target = db_path.with_name(f"{db_path.stem}.before-schema-{TO_VERSION}-from-{FROM_VERSION}-{stamp}.db")
    source = sqlite3.connect(db_path, timeout=30)
    copy = sqlite3.connect(target)
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()
    check = _read_only(target)
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
        version = check.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    finally:
        check.close()
    if integrity != "ok" or version != FROM_VERSION:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"Backup {target.name} could not be verified ({integrity}, version {version}); not migrating")
    return target


def _build_metering(new_path: Path, old_path: Path) -> None:
    conn = sqlite3.connect(f"file:{new_path.as_posix()}?mode=rwc", uri=True, isolation_level=None)
    try:
        conn.execute("ATTACH DATABASE ? AS old", (f"file:{old_path.as_posix()}?mode=ro",))
        conn.execute("BEGIN")
        for statement in METERING_STATEMENTS:
            conn.execute(statement)
        for table in _TABLES:
            cols = ", ".join(r[1] for r in conn.execute(f"PRAGMA main.table_info({table})"))
            conn.execute(f"INSERT INTO main.{table} ({cols}) SELECT {cols} FROM old.{table} ORDER BY id")
        from shareomat.database.metering import METERING_SCHEMA_VERSION
        conn.execute("INSERT INTO main.schema_migrations (version, applied_at) VALUES (?, ?)",
                     (METERING_SCHEMA_VERSION, _now()))
        conn.execute("COMMIT")
        conn.execute("DETACH DATABASE old")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def _verify(old_path: Path, new_path: Path, report: MigrationReport) -> None:
    old, new = _read_only(old_path), _read_only(new_path)
    try:
        if new.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            report.findings.append(finding("new_integrity", HARD, "metering.db besteht die Integritätsprüfung nicht."))
        for table in _TABLES:
            cols = [r[1] for r in new.execute(f"PRAGMA table_info({table})")]
            select = f"SELECT {', '.join(cols)} FROM {table} ORDER BY id"
            a, b = old.execute(select), new.execute(select)
            differing, missing, extra = [], [], []
            while True:
                ra, rb = a.fetchmany(5000), b.fetchmany(5000)
                if not ra and not rb:
                    break
                for x, y in zip(ra, rb):
                    if tuple(x) != tuple(y):
                        differing.append(x[0])
                missing.extend(r[0] for r in ra[len(rb):])
                extra.extend(r[0] for r in rb[len(ra):])
                if missing or extra:
                    break
            counts = (old.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                      new.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            report.counts[table] = {"old": counts[0], "new": counts[1]}
            if differing:
                report.findings.append(finding("value_differs", HARD, "Werte weichen ab.", table=table, ids=differing))
            if missing or counts[0] != counts[1]:
                report.findings.append(finding("row_missing", HARD, "Zeilen fehlen in metering.db.", table=table,
                                               ids=missing))
            if extra:
                report.findings.append(finding("row_extra", HARD, "Zeilen in metering.db ohne Gegenstück.",
                                               table=table, ids=extra))
    finally:
        old.close()
        new.close()


def _move_aside(path: Path, stamp: str) -> None:
    """A metering.db left by a start that broke off: kept, under another name, never used."""
    for suffix in ("", "-wal", "-shm"):
        item = Path(f"{path}{suffix}")
        if item.exists():
            os.replace(item, Path(f"{path}{suffix}.leftover-{stamp}"))


def _drop_sdat_tables(db_path: Path) -> None:
    conn = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DROP TABLE IF EXISTS sdat_series")
        conn.execute("DROP TABLE IF EXISTS sdat_documents")
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", (TO_VERSION, _now()))
        conn.execute("INSERT INTO audit_events (community_id, occurred_at, entity, entity_id, action, detail, actor) "
                     "VALUES (NULL, ?, 'system', 'schema', 'migrated', ?, 'system')",
                     (_now(), f"Schema {FROM_VERSION} → {TO_VERSION}: SDAT-Daten in metering.db"))
        conn.execute("COMMIT")
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()


# ── Public interface ─────────────────────────────────────────────────────────


def migrate_to_schema20(db_path: Path) -> Path:
    """Move the SDAT data of a schema-19 shareomat.db into metering.db; returns the report. MigrationFailed if not green."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = db_path.parent / MIGRATION_DIRNAME / f"{stamp}-schema20"
    report_dir.mkdir(parents=True, exist_ok=True)
    report = MigrationReport(started_at=_now(), from_version=FROM_VERSION, to_version=TO_VERSION)
    logger.info("Migrating %s from schema %d to %d (SDAT data to metering.db)", db_path, FROM_VERSION, TO_VERSION)

    backup = _backup_copy(db_path, stamp)
    report.backup_file = backup.name
    new_path = report_dir / "metering.db"
    try:
        _build_metering(new_path, backup)
    except sqlite3.Error as exc:
        logger.error("metering.db copy failed: %s", exc)
        report.findings.append(finding("copy_failed", HARD, f"Übernahme abgebrochen ({type(exc).__name__})."))
    if not report.hard:
        _verify(backup, new_path, report)

    report.finished_at = _now()
    if report.hard:
        report.result = "failed"
        json_path = write_report(report, report_dir)
        new_path.unlink(missing_ok=True)
        backup.unlink(missing_ok=True)
        raise MigrationFailed(json_path)

    target = metering_db_path(db_path)
    _move_aside(target, stamp)
    os.replace(new_path, target)
    _drop_sdat_tables(db_path)
    report.result = "ok"
    json_path = write_report(report, report_dir)
    logger.info("Migrated to schema %d; SDAT data in %s. Report: %s", TO_VERSION, target.name, json_path)
    return json_path
