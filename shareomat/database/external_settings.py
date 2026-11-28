# -*- coding: utf-8 -*-
"""
File: shareomat/database/external_settings.py

Purpose:
    Read and write settings for external data sources (default ElCom
    municipality). Reuses the same generic `settings` key/value table as
    shareomat.database.settings — no new table needed.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The ENTSO-E token was stored here until 0.6.34. It is a secret and lives
    in shareomat.secret_store now; secret_store.move_database_secrets()
    moves an old database row there on the first start.
"""

from __future__ import annotations

from pathlib import Path

from shareomat.database.setting_store import read_settings, write_setting
from shareomat.database.sqlite import connect, now_iso
from shareomat.models.external_data import ExternalDataSettings

_KEY_MUNICIPALITY_BFS_NUMBER = "municipality_bfs_number"


def get_external_data_settings(db_path: Path) -> ExternalDataSettings:
    """Return the stored external-data settings, defaulting to empty values if unset."""
    with connect(db_path) as conn:
        rows = read_settings(conn, [_KEY_MUNICIPALITY_BFS_NUMBER])
    stored = {key: row["setting_value"] for key, row in rows.items()}
    return ExternalDataSettings(municipality_bfs_number=stored.get(_KEY_MUNICIPALITY_BFS_NUMBER, ""))


def save_external_data_settings(db_path: Path, settings: ExternalDataSettings) -> ExternalDataSettings:
    """Persist the external-data settings."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            write_setting(conn, _KEY_MUNICIPALITY_BFS_NUMBER, settings.municipality_bfs_number, now)
    return get_external_data_settings(db_path)
