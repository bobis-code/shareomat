# -*- coding: utf-8 -*-
"""
File: shareomat/database/participants.py

Purpose:
    Read and write participants (billing identities) in SQLite.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The participant code (column participant_code, Python attribute
    participant_id until P8) is content, unique per LEG; every reference
    from other tables goes through the internal id (ADR-0012 pt. 5).

    "Inactive" is archived_at since schema 19: the participant is hidden
    from the lists. Who is billed on a day is decided by the meter
    assignments (shareomat.database.meter_assignments) and the membership,
    so archiving is refused while a meter assignment is still open.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from shareomat.database.community import current_community_row_id, ensure_community_row_id
from shareomat.database.sqlite import connect, date_to_str, now_iso
from shareomat.models.participant import Participant


# ── Private helpers ──────────────────────────────────────────────────────────


def _row_to_participant(row: sqlite3.Row) -> Participant:
    return Participant(
        participant_id=row["participant_code"],
        label=row["label"],
        email=row["email"],
        address_line=row["address_line"],
        postal_code=row["postal_code"],
        city=row["city"],
        active=row["archived_at"] is None,
        phone=row["phone"] or "",
    )


def participant_row_id(conn: sqlite3.Connection, participant_code: str) -> int | None:
    """Internal id of a participant of the current LEG by its code, or None."""
    community_id = current_community_row_id(conn)
    if community_id is None:
        return None
    row = conn.execute(
        "SELECT id FROM participants WHERE community_id = ? AND participant_code = ?",
        (community_id, participant_code),
    ).fetchone()
    return row["id"] if row else None


def _open_assignments(conn: sqlite3.Connection, row_id: int, as_of: date) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM meter_assignments WHERE participant_id = ? AND (valid_until IS NULL OR valid_until >= ?)",
        (row_id, date_to_str(as_of)),
    ).fetchone()[0]


# ── Public functions ─────────────────────────────────────────────────────────


def list_participants(db_path: Path, *, include_inactive: bool = True) -> list[Participant]:
    """Return the participants of the LEG, ordered by label. include_inactive=False hides archived ones."""
    with connect(db_path) as conn:
        community_id = current_community_row_id(conn)
        if community_id is None:
            return []
        query = "SELECT * FROM participants WHERE community_id = ?"
        if not include_inactive:
            query += " AND archived_at IS NULL"
        query += " ORDER BY label"
        return [_row_to_participant(r) for r in conn.execute(query, (community_id,)).fetchall()]


def get_participant(db_path: Path, participant_id: str) -> Participant | None:
    """Return one participant of the LEG by its code, or None if it does not exist."""
    with connect(db_path) as conn:
        row_id = participant_row_id(conn, participant_id)
        if row_id is None:
            return None
        row = conn.execute("SELECT * FROM participants WHERE id = ?", (row_id,)).fetchone()
        return _row_to_participant(row)


def create_participant(db_path: Path, participant: Participant) -> Participant:
    """Insert a new participant. Raises ValueError if the code is already taken in the LEG."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            community_row_id = ensure_community_row_id(conn)
            existing = conn.execute(
                "SELECT 1 FROM participants WHERE community_id = ? AND participant_code = ?",
                (community_row_id, participant.participant_id),
            ).fetchone()
            if existing:
                raise ValueError(f"Teilnehmer '{participant.participant_id}' existiert bereits.")
            # participant_type is a legacy column (the role lives on the meter) kept NOT NULL.
            conn.execute(
                """
                INSERT INTO participants
                    (community_id, participant_code, label, participant_type, email,
                     address_line, postal_code, city, archived_at, created_at, updated_at, phone)
                VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    community_row_id, participant.participant_id, participant.label,
                    participant.email, participant.address_line,
                    participant.postal_code, participant.city,
                    None if participant.active else now, now, now, participant.phone,
                ),
            )
    result = get_participant(db_path, participant.participant_id)
    assert result is not None
    return result


def update_participant(db_path: Path, participant_id: str, participant: Participant) -> Participant:
    """Update an existing participant by code (the code itself may change). Raises ValueError if missing."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            row_id = participant_row_id(conn, participant_id)
            if row_id is None:
                raise ValueError(f"Teilnehmer '{participant_id}' wurde nicht gefunden.")
            current = conn.execute("SELECT archived_at FROM participants WHERE id = ?", (row_id,)).fetchone()
            if not participant.active and current["archived_at"] is None and _open_assignments(conn, row_id, date.today()):
                raise ValueError("Zuerst die Zuordnung der Messpunkte beenden, dann den Teilnehmer archivieren.")
            archived_at = None if participant.active else (current["archived_at"] or now)
            conn.execute(
                """
                UPDATE participants
                SET participant_code=?, label=?, email=?, address_line=?,
                    postal_code=?, city=?, archived_at=?, updated_at=?, phone=?
                WHERE id=?
                """,
                (
                    participant.participant_id, participant.label,
                    participant.email, participant.address_line, participant.postal_code,
                    participant.city, archived_at, now, participant.phone, row_id,
                ),
            )
    result = get_participant(db_path, participant.participant_id)
    assert result is not None
    return result


def set_participant_active(db_path: Path, participant_id: str, active: bool) -> None:
    """Archive a participant (active=False) or take it back; archiving needs every meter assignment ended."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            row_id = participant_row_id(conn, participant_id)
            if row_id is None:
                raise ValueError(f"Teilnehmer '{participant_id}' wurde nicht gefunden.")
            if not active and _open_assignments(conn, row_id, date.today()):
                raise ValueError("Zuerst die Zuordnung der Messpunkte beenden, dann den Teilnehmer archivieren.")
            conn.execute(
                "UPDATE participants SET archived_at = CASE WHEN ? THEN NULL ELSE COALESCE(archived_at, ?) END, "
                "updated_at = ? WHERE id = ?",
                (int(active), now, now, row_id),
            )
