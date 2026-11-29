# -*- coding: utf-8 -*-
"""
File: shareomat/backup_job.py

Purpose:
    Make one backup of this installation: the database, metering.db, the
    signed documents and the Swisseldex originals without a verified copy on
    the network storage (concept 15.1). Used by the button «Sicherung
    erstellen» and by the daily automatic backup (ADR-0026).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from shareomat.database.backup import BackupInfo, backup_dir, create_backup


# ── Private helpers ──────────────────────────────────────────────────────────


def _documents_dir(db_path: Path) -> Path:
    from shareomat.web.pages.contract import documents_dir
    return documents_dir(db_path)


def _originals(runtime) -> list:
    """Received Swisseldex originals without a verified copy on the network storage (concept 15.1)."""
    from shareomat.core.collector.swisseldex_receiver import originals_without_verified_copy
    state = runtime.paths.state
    originals: list = list(originals_without_verified_copy(state / "swisseldex"))
    # Further LEGs (P8d): state/swisseldex-<key>, kept in the backup under originals/<key>/.
    for folder in sorted(state.glob("swisseldex-leg-*")):
        if folder.is_dir() and not folder.is_symlink():
            key = folder.name[len("swisseldex-"):]
            originals.extend((path, key) for path in originals_without_verified_copy(folder))
    return originals


# ── Public functions ─────────────────────────────────────────────────────────


def make_backup(db_path: Path, runtime, *, automatic: bool = False, now: datetime | None = None) -> BackupInfo:
    """One verified backup into the backup folder. Raises BackupError or OSError; writes nothing half."""
    return create_backup(db_path, backup_dir(runtime), documents_dir=_documents_dir(db_path),
                         originals=_originals(runtime), now=now, automatic=automatic)
