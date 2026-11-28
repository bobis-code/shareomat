# -*- coding: utf-8 -*-
"""
File: shareomat/database/migration19/runner.py

Purpose:
    The self-checking migration from schema 18 to schema 19 (ADR-0012
    pt. 16, concept 15.4): backup with proof, check of the old data, copy
    into a new file, comparison of every value, report, switch only when
    everything matches.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * The original file is never written. Copy and comparison read the
      verified backup copy; the switch replaces the original file by the
      new one only after the WAL of the original has been checkpointed.
    * Not green: nothing is switched, the backup copy and the new file are
      removed again (both are complete copies of personal data), the
      report stays in migration/<time>/, and MigrationFailed is raised so
      that main.py starts in maintenance mode.
    * A start that breaks off midway leaves the original as it was; the
      next start begins anew.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from shareomat.database.migration19.checks import check_schema18
from shareomat.database.migration19.copy import build_schema19
from shareomat.database.migration19.report import HARD, INFO, MigrationReport, finding, write_report
from shareomat.database.migration19.verify import verify_schema19
from shareomat.database.migration19.schema19 import SCHEMA19_VERSION as SCHEMA_VERSION

logger = logging.getLogger(__name__)

FROM_VERSION = 18
MIGRATION_DIRNAME = "migration"


class MigrationFailed(RuntimeError):
    """The migration found a deviation; the database was left unchanged. `report_path` is the JSON report."""

    def __init__(self, report_path: Path) -> None:
        super().__init__(f"Migration to schema {SCHEMA_VERSION} stopped; database unchanged. Report: {report_path}")
        self.report_path = report_path


# ── Private helpers ──────────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_only(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _backup_copy(db_path: Path, stamp: str) -> Path:
    """Consistent copy of the original (backup API, includes the WAL), proven usable before anything else."""
    target = db_path.with_name(f"{db_path.stem}.before-schema-{SCHEMA_VERSION}-from-{FROM_VERSION}-{stamp}.db")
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


def _move_secret(old: sqlite3.Connection, db_path: Path, report: MigrationReport) -> None:
    """A token still in the old settings goes to the secret store (a stored value wins), never to the new file.

    If the store can't be written the migration stops (hard finding): switching would lose the token.
    """
    from shareomat.secret_store import ENTSOE_API_TOKEN, SecretStore, SecretStoreError, store_path

    row = old.execute("SELECT setting_value FROM settings WHERE setting_key = 'entsoe_api_token'").fetchone()
    value = (row[0] or "").strip() if row else ""
    if not value:
        return
    store = SecretStore(store_path(db_path))
    try:
        if store.has(ENTSOE_API_TOKEN):
            return
        store.set(ENTSOE_API_TOKEN, value)
    except (SecretStoreError, OSError) as exc:
        logger.error("Secret store can't be written, not migrating: %s", type(exc).__name__)
        report.findings.append(finding("secret_store_failed", HARD,
                                       "Der Geheimnisspeicher lässt sich nicht schreiben; der ENTSO-E-Token ginge "
                                       "verloren. Nichts umgestellt."))
        return
    report.findings.append(finding("secret_moved", INFO, "ENTSO-E-Token in den Geheimnisspeicher übernommen."))


def _switch(db_path: Path, new_path: Path) -> None:
    """Replace the original by the new file; the original's WAL is emptied first so it can't apply to the new one."""
    conn = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    os.replace(new_path, db_path)


def _audit_migrated(db_path: Path, report: MigrationReport, stamp: str) -> None:
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO audit_events (community_id, occurred_at, entity, entity_id, action, detail, actor) "
                "VALUES (NULL, ?, 'system', 'schema', 'migrated', ?, 'system')",
                (report.finished_at, f"Schema {FROM_VERSION} → {SCHEMA_VERSION}, Bericht {MIGRATION_DIRNAME}/{stamp}"))
    finally:
        conn.close()


# ── Public interface ─────────────────────────────────────────────────────────


def migrate_to_schema19(db_path: Path) -> Path:
    """Migrate a schema-18 database to schema 19; returns the JSON report. Raises MigrationFailed if not green."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = db_path.parent / MIGRATION_DIRNAME / stamp
    report_dir.mkdir(parents=True, exist_ok=True)
    report = MigrationReport(started_at=_now(), from_version=FROM_VERSION, to_version=SCHEMA_VERSION)
    logger.info("Migrating %s from schema %d to %d", db_path, FROM_VERSION, SCHEMA_VERSION)

    backup = _backup_copy(db_path, stamp)
    report.backup_file = backup.name
    new_path = report_dir / db_path.name
    old = _read_only(backup)
    try:
        report.findings += check_schema18(old)
        if not report.hard:
            try:
                build_schema19(new_path, backup, report.started_at)
            except sqlite3.Error as exc:
                logger.error("Schema-%d copy failed: %s", SCHEMA_VERSION, exc)
                report.findings.append(finding("copy_failed", HARD,
                                               f"Übernahme abgebrochen ({type(exc).__name__}): Zeile ohne gültigen "
                                               "Verweis."))
        if not report.hard:
            new = _read_only(new_path)
            try:
                findings, counts = verify_schema19(old, new)
            finally:
                new.close()
            report.findings += findings
            report.counts = counts
        if not report.hard:
            _move_secret(old, db_path, report)
    finally:
        old.close()

    report.finished_at = _now()
    if report.hard:
        report.result = "failed"
        json_path = write_report(report, report_dir)
        new_path.unlink(missing_ok=True)
        backup.unlink(missing_ok=True)
        logger.error("Migration to schema %d stopped (%d deviation(s)); database unchanged. Report: %s",
                     SCHEMA_VERSION, len(report.hard), json_path)
        raise MigrationFailed(json_path)

    report.result = "ok"
    _switch(db_path, new_path)
    _audit_migrated(db_path, report, stamp)
    json_path = write_report(report, report_dir)
    logger.info("Migrated to schema %d; previous file kept as %s. Report: %s", SCHEMA_VERSION, backup.name, json_path)
    return json_path


def latest_report(db_path: Path) -> Path | None:
    """The newest report.json below migration/, or None."""
    base = db_path.parent / MIGRATION_DIRNAME
    reports = sorted(base.glob("*/report.json")) if base.is_dir() else []
    return reports[-1] if reports else None
