# -*- coding: utf-8 -*-
"""
File: shareomat/database/setting_store.py

Purpose:
    Read and write single setting rows inside the caller's transaction.
    Each key goes to the table shareomat.database.setting_keys names for
    it: installation_settings or community_settings of the current LEG.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Writing a key that is not on the list, a retired key or a secret raises
    ValueError ("mit Prüfung beim Schreiben", concept 12.2). The typed
    views (OperationSettings, ContractSettings, ...) are in their modules.
"""

from __future__ import annotations

import sqlite3
from typing import Iterable

from shareomat.database.community import current_community_row_id, ensure_community_row_id
from shareomat.database.setting_keys import SCOPE_COMMUNITY, SCOPE_INSTALLATION, scope_of


# ── Private helpers ──────────────────────────────────────────────────────────


def _scope(key: str) -> str:
    scope = scope_of(key)
    if scope not in (SCOPE_INSTALLATION, SCOPE_COMMUNITY):
        raise ValueError(f"Unbekannte oder nicht speicherbare Einstellung: {key!r}")
    return scope


# ── Public functions ─────────────────────────────────────────────────────────


def read_settings(conn: sqlite3.Connection, keys: Iterable[str]) -> dict[str, sqlite3.Row]:
    """key -> row (setting_value, updated_at) for the stored ones among `keys`."""
    keys = list(keys)
    installation = [k for k in keys if _scope(k) == SCOPE_INSTALLATION]
    community = [k for k in keys if k not in installation]
    found: dict[str, sqlite3.Row] = {}
    if installation:
        for row in conn.execute(
                f"SELECT setting_key, setting_value, updated_at FROM installation_settings "
                f"WHERE setting_key IN ({','.join('?' * len(installation))})", installation):
            found[row["setting_key"]] = row
    community_id = current_community_row_id(conn)
    if community and community_id is not None:
        for row in conn.execute(
                f"SELECT setting_key, setting_value, updated_at FROM community_settings "
                f"WHERE community_id = ? AND setting_key IN ({','.join('?' * len(community))})",
                (community_id, *community)):
            found[row["setting_key"]] = row
    return found


def read_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = read_settings(conn, [key]).get(key)
    return row["setting_value"] if row else None


def write_setting(conn: sqlite3.Connection, key: str, value: str | None, now: str) -> None:
    """Create or update one setting where it belongs."""
    if _scope(key) == SCOPE_INSTALLATION:
        conn.execute(
            """
            INSERT INTO installation_settings (setting_key, setting_value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value,
                                                   updated_at = excluded.updated_at
            """, (key, value, now))
        return
    conn.execute(
        """
        INSERT INTO community_settings (community_id, setting_key, setting_value, updated_at) VALUES (?, ?, ?, ?)
        ON CONFLICT(community_id, setting_key) DO UPDATE SET setting_value = excluded.setting_value,
                                                             updated_at = excluded.updated_at
        """, (ensure_community_row_id(conn), key, value, now))


def delete_settings(conn: sqlite3.Connection, keys: Iterable[str]) -> None:
    for key in keys:
        if _scope(key) == SCOPE_INSTALLATION:
            conn.execute("DELETE FROM installation_settings WHERE setting_key = ?", (key,))
        else:
            community_id = current_community_row_id(conn)
            if community_id is not None:
                conn.execute("DELETE FROM community_settings WHERE community_id = ? AND setting_key = ?",
                             (community_id, key))
