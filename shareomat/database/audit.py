# -*- coding: utf-8 -*-
"""
File: shareomat/database/audit.py

Purpose:
    Append-only event log for legally relevant actions (contract publish/
    withdraw/end, join recorded, signature recorded, grid-operator
    notification, departure, document access).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Rows are only ever inserted — there is deliberately no update/delete
    function. Callers pass an open connection where the event belongs to
    the same transaction as the change it documents, so a rolled-back
    change never leaves a dangling "it happened" entry.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from shareomat.database.sqlite import connect, now_iso
from shareomat.security.context import current_actor


@dataclass
class AuditEvent:
    occurred_at: datetime
    entity: str
    entity_id: str
    action: str
    detail: str
    actor: str = ""
    id: int | None = None


def record_event(conn: sqlite3.Connection, entity: str, entity_id, action: str, detail: str = "") -> None:
    """Append one event inside the caller's transaction, with the acting user (or "system")."""
    from shareomat.database.community import current_community_row_id
    from shareomat.database.schema import INSTALLATION_AUDIT_ENTITIES

    # The LEG the event belongs to; events of the installation (login, backup, secrets) have none.
    community_id = None if entity in INSTALLATION_AUDIT_ENTITIES else current_community_row_id(conn)
    conn.execute(
        "INSERT INTO audit_events (community_id, occurred_at, entity, entity_id, action, detail, actor) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (community_id, now_iso(), entity, str(entity_id), action, detail, current_actor()),
    )


def log_event(db_path: Path, entity: str, entity_id, action: str, detail: str = "") -> None:
    """Append one event in its own transaction (for actions with no other DB write, e.g. a download)."""
    with connect(db_path) as conn:
        with conn:
            record_event(conn, entity, entity_id, action, detail)


def list_events(db_path: Path, *, entity: str | None = None, entity_id=None, limit: int = 200) -> list[AuditEvent]:
    """Newest first, optionally filtered to one entity: the events of the current LEG and of the installation.

    Never those of another LEG: entity_id is often a participant code such as "P001", which every LEG may use.
    """
    from shareomat.database.community import current_community_row_id

    query = "SELECT * FROM audit_events WHERE (community_id IS NULL OR community_id = ?)"
    params: list = []
    if entity is not None:
        query += " AND entity = ?"
        params.append(entity)
        if entity_id is not None:
            query += " AND entity_id = ?"
            params.append(str(entity_id))
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with connect(db_path) as conn:
        rows = conn.execute(query, [current_community_row_id(conn), *params]).fetchall()
    return [
        AuditEvent(occurred_at=datetime.fromisoformat(r["occurred_at"]), entity=r["entity"], entity_id=r["entity_id"],
                   action=r["action"], detail=r["detail"], actor=r["actor"], id=r["id"])
        for r in rows
    ]
