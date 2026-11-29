# -*- coding: utf-8 -*-
"""
File: shareomat/database/auto_backup.py

Purpose:
    The automatic backup (ADR-0026): on/off, the hour and how many automatic
    backups are kept, the last run, and when the next one is due.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The operator's decisions of 30.11.2026: off until switched on, daily at
    02:00, 14 kept. Only automatic backups (shareomat-sicherung-auto-…) are
    ever deleted, the oldest first and only after a new one was written and
    checked; backups made by hand are never deleted. A backup is a copy:
    deleting one never removes measured values (metering.db only grows).
    Installation settings (one backup folder per installation).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shareomat.database.settings import get_setting, set_setting

ENABLED_KEY = "auto_backup_enabled"
HOUR_KEY = "auto_backup_hour"
KEEP_KEY = "auto_backup_keep"
LAST_RUN_KEY = "auto_backup_last_run"

DEFAULT_HOUR = 2
DEFAULT_KEEP = 14
KEEP_MIN, KEEP_MAX = 1, 365
RETRY_AFTER = timedelta(hours=1)        # a failed run is tried again after an hour, not every minute


@dataclass(frozen=True)
class AutoBackupSettings:
    enabled: bool = False
    hour: int = DEFAULT_HOUR            # local time, 0-23
    keep: int = DEFAULT_KEEP            # automatic backups kept


@dataclass(frozen=True)
class AutoBackupRun:
    at: datetime                        # UTC
    ok: bool
    message: str


# ── Private helpers ──────────────────────────────────────────────────────────


def _int_or(raw: str | None, default: int, low: int, high: int) -> int:
    try:
        value = int(raw) if raw is not None else default
    except ValueError:
        return default
    return value if low <= value <= high else default


# ── Public functions ─────────────────────────────────────────────────────────


def get_auto_backup(db_path: Path) -> AutoBackupSettings:
    """The saved settings; unset or unreadable values fall back to the defaults (off, 02:00, 14)."""
    return AutoBackupSettings(
        enabled=get_setting(db_path, ENABLED_KEY) == "1",
        hour=_int_or(get_setting(db_path, HOUR_KEY), DEFAULT_HOUR, 0, 23),
        keep=_int_or(get_setting(db_path, KEEP_KEY), DEFAULT_KEEP, KEEP_MIN, KEEP_MAX),
    )


def save_auto_backup(db_path: Path, settings: AutoBackupSettings) -> AutoBackupSettings:
    """Store the settings; raises ValueError for an hour or a number out of range."""
    if not 0 <= settings.hour <= 23:
        raise ValueError("Die Uhrzeit muss zwischen 0 und 23 Uhr liegen.")
    if not KEEP_MIN <= settings.keep <= KEEP_MAX:
        raise ValueError(f"Aufbewahrt werden {KEEP_MIN} bis {KEEP_MAX} automatische Sicherungen.")
    set_setting(db_path, ENABLED_KEY, "1" if settings.enabled else "0")
    set_setting(db_path, HOUR_KEY, str(settings.hour))
    set_setting(db_path, KEEP_KEY, str(settings.keep))
    return get_auto_backup(db_path)


def record_run(db_path: Path, ok: bool, message: str, *, at: datetime | None = None) -> None:
    moment = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    set_setting(db_path, LAST_RUN_KEY, f"{moment.isoformat()}|{'1' if ok else '0'}|{message}")


def last_run(db_path: Path) -> AutoBackupRun | None:
    raw = get_setting(db_path, LAST_RUN_KEY)
    if not raw:
        return None
    try:
        moment, ok, message = raw.split("|", 2)
        return AutoBackupRun(at=datetime.fromisoformat(moment), ok=ok == "1", message=message)
    except ValueError:
        return None


def is_due(settings: AutoBackupSettings, last: AutoBackupRun | None, now: datetime) -> bool:
    """Due once a day from the set hour on (local time); a missed hour is made up the same day.

    After a failed run the next try comes an hour later.
    """
    if not settings.enabled:
        return False
    local_now = now.astimezone()
    if local_now.hour < settings.hour:
        return False
    if last is None:
        return True
    if last.at.astimezone().date() < local_now.date():
        return True
    return not last.ok and now - last.at >= RETRY_AFTER
