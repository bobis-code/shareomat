# -*- coding: utf-8 -*-
"""
File: shareomat/database/meters.py

Purpose:
    Read and write meters (master data) in SQLite, together with their
    assignment to a participant (shareomat.database.meter_assignments).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The metering point id (column mpid, Python attribute meter_id until P8)
    is content, unique per LEG; references use the internal id.

    Meter.participant_id is the participant of the current assignment
    (meter_assignments.current_participant). Changing it in the meter form
    corrects the assignment over the whole lifetime, which is only possible
    while the metering point is in no released run; a change from a day on
    (tenant or owner change) is change_meter_assignment().

    "Inactive" is archived_at since schema 19; archiving needs the
    assignment ended first, because the assignment decides who is billed.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

from shareomat.database import meter_assignments as assignments
from shareomat.database.community import current_community_row_id, ensure_community_row_id
from shareomat.database.participants import participant_row_id
from shareomat.database.sqlite import connect, date_to_str, now_iso, str_to_date
from shareomat.models.meter import Meter


# ── Private helpers ──────────────────────────────────────────────────────────


def _kwp_text(value: Decimal | None) -> str | None:
    """kWp as exact decimal text (never via float), None when not entered."""
    return None if value is None else format(value, "f")


def _row_to_meter(row: sqlite3.Row, participant_code: str) -> Meter:
    return Meter(
        meter_id=row["mpid"],
        participant_id=participant_code,
        label=row["label"],
        role=row["role"],
        valid_from=str_to_date(row["valid_from"]),
        valid_until=str_to_date(row["valid_until"]),
        active=row["archived_at"] is None,
        generation_kwp=Decimal(row["generation_kwp"]) if row["generation_kwp"] else None,
        connection_power=row["connection_power"] or "",
    )


def _meter_row(conn: sqlite3.Connection, mpid: str) -> sqlite3.Row | None:
    community_id = current_community_row_id(conn)
    if community_id is None:
        return None
    return conn.execute("SELECT * FROM meters WHERE community_id = ? AND mpid = ?", (community_id, mpid)).fetchone()


def _resolve_participant(conn: sqlite3.Connection, participant_code: str) -> int:
    row_id = participant_row_id(conn, participant_code)
    if row_id is None:
        raise ValueError(f"Teilnehmer '{participant_code}' wurde nicht gefunden.")
    return row_id


def _with_participants(db_path: Path, rows: list[sqlite3.Row]) -> list[Meter]:
    by_meter = assignments.assignments_by_meter(db_path)
    today = date.today()
    return [_row_to_meter(r, assignments.current_participant(by_meter.get(r["mpid"], []), today)) for r in rows]


# ── Public functions ─────────────────────────────────────────────────────────


def list_meters(db_path: Path, *, include_inactive: bool = True) -> list[Meter]:
    """Return the meters of the LEG, ordered by label. include_inactive=False hides archived ones."""
    with connect(db_path) as conn:
        community_id = current_community_row_id(conn)
        if community_id is None:
            return []
        query = "SELECT * FROM meters WHERE community_id = ?"
        if not include_inactive:
            query += " AND archived_at IS NULL"
        rows = conn.execute(query + " ORDER BY label", (community_id,)).fetchall()
    return _with_participants(db_path, rows)


def get_meter(db_path: Path, meter_id: str) -> Meter | None:
    """Return one meter by metering point id, or None if it does not exist."""
    with connect(db_path) as conn:
        row = _meter_row(conn, meter_id)
    return _with_participants(db_path, [row])[0] if row else None


def meter_row_id(conn: sqlite3.Connection, mpid: str) -> int | None:
    """Internal id of a metering point of the current LEG, or None."""
    row = _meter_row(conn, mpid)
    return row["id"] if row else None


def create_meter(db_path: Path, meter: Meter, *, created_by: str = "") -> Meter:
    """Insert a new meter, assigned to an existing participant over its lifetime. Raises ValueError on conflict."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            community_row_id = ensure_community_row_id(conn)
            participant_id = _resolve_participant(conn, meter.participant_id)
            if _meter_row(conn, meter.meter_id) is not None:
                raise ValueError(f"Messpunkt '{meter.meter_id}' existiert bereits.")
            cursor = conn.execute(
                """
                INSERT INTO meters
                    (community_id, mpid, label, role, valid_from, valid_until, archived_at,
                     created_at, updated_at, generation_kwp, connection_power)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    community_row_id, meter.meter_id, meter.label, meter.role,
                    date_to_str(meter.valid_from), date_to_str(meter.valid_until),
                    None if meter.active else now, now, now,
                    _kwp_text(meter.generation_kwp), meter.connection_power,
                ),
            )
            assignments.add_assignment(
                conn, community_id=community_row_id, meter_row_id=cursor.lastrowid, mpid=meter.meter_id,
                participant_row_id=participant_id, valid_from=meter.valid_from, valid_until=meter.valid_until,
                reason=assignments.REASON_INITIAL, created_by=created_by)
    result = get_meter(db_path, meter.meter_id)
    assert result is not None
    return result


def update_meter(db_path: Path, meter_id: str, meter: Meter, *, created_by: str = "") -> Meter:
    """Update a meter by metering point id. A changed participant corrects the whole assignment (see notes)."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            existing = _meter_row(conn, meter_id)
            if existing is None:
                raise ValueError(f"Messpunkt '{meter_id}' wurde nicht gefunden.")
            if meter.meter_id != meter_id and _meter_row(conn, meter.meter_id) is not None:
                raise ValueError(f"Messpunkt '{meter.meter_id}' existiert bereits.")
            participant_id = _resolve_participant(conn, meter.participant_id)
            if not meter.active and existing["archived_at"] is None \
                    and assignments.open_assignment_count(conn, existing["id"], date.today()):
                raise ValueError("Zuerst die Zuordnung des Messpunkts beenden, dann den Messpunkt archivieren.")
            conn.execute(
                """
                UPDATE meters
                SET mpid=?, label=?, role=?, valid_from=?, valid_until=?, archived_at=?, updated_at=?,
                    generation_kwp=?, connection_power=?
                WHERE id=?
                """,
                (
                    meter.meter_id, meter.label, meter.role,
                    date_to_str(meter.valid_from), date_to_str(meter.valid_until),
                    None if meter.active else (existing["archived_at"] or now), now,
                    _kwp_text(meter.generation_kwp), meter.connection_power, existing["id"],
                ),
            )
            assignments.follow_lifetime(conn, existing["id"], str_to_date(existing["valid_from"]),
                                        str_to_date(existing["valid_until"]), meter.valid_from, meter.valid_until)
            history = assignments.list_assignments_conn(conn, existing["id"])
            current = assignments.current_participant(history, date.today())
            if current != meter.participant_id:
                assignments.replace_whole_assignment(
                    conn, community_id=existing["community_id"], meter_row_id=existing["id"], mpid=meter.meter_id,
                    participant_row_id=participant_id, valid_from=meter.valid_from, valid_until=meter.valid_until,
                    created_by=created_by)
    result = get_meter(db_path, meter.meter_id)
    assert result is not None
    return result


def assign_meter_to_participant(db_path: Path, meter_id: str, participant_id: str, *, created_by: str = "") -> Meter:
    """Correct the participant of a meter over its whole lifetime (only while it is in no released run)."""
    with connect(db_path) as conn:
        with conn:
            existing = _meter_row(conn, meter_id)
            if existing is None:
                raise ValueError(f"Messpunkt '{meter_id}' wurde nicht gefunden.")
            participant_row = _resolve_participant(conn, participant_id)
            assignments.replace_whole_assignment(
                conn, community_id=existing["community_id"], meter_row_id=existing["id"], mpid=meter_id,
                participant_row_id=participant_row, valid_from=str_to_date(existing["valid_from"]),
                valid_until=str_to_date(existing["valid_until"]), created_by=created_by)
    result = get_meter(db_path, meter_id)
    assert result is not None
    return result


def change_meter_assignment(db_path: Path, meter_id: str, participant_id: str, valid_from: date, *,
                            reason: str = assignments.REASON_CHANGE, created_by: str = "") -> Meter:
    """From `valid_from` on the meter belongs to `participant_id` (tenant/owner change); earlier days stay."""
    with connect(db_path) as conn:
        with conn:
            existing = _meter_row(conn, meter_id)
            if existing is None:
                raise ValueError(f"Messpunkt '{meter_id}' wurde nicht gefunden.")
            participant_row = _resolve_participant(conn, participant_id)
            assignments.change_assignment(
                conn, community_id=existing["community_id"], meter_row_id=existing["id"], mpid=meter_id,
                participant_row_id=participant_row, valid_from=valid_from,
                meter_valid_until=str_to_date(existing["valid_until"]), reason=reason, created_by=created_by)
    result = get_meter(db_path, meter_id)
    assert result is not None
    return result


def end_meter_assignment(db_path: Path, meter_id: str, last_day: date) -> Meter:
    """The meter belongs to nobody after `last_day` (e.g. before archiving it)."""
    with connect(db_path) as conn:
        with conn:
            existing = _meter_row(conn, meter_id)
            if existing is None:
                raise ValueError(f"Messpunkt '{meter_id}' wurde nicht gefunden.")
            assignments.end_assignment(conn, meter_row_id=existing["id"], mpid=meter_id, last_day=last_day)
    result = get_meter(db_path, meter_id)
    assert result is not None
    return result


def set_meter_active(db_path: Path, meter_id: str, active: bool) -> None:
    """Archive a meter (active=False) or take it back; archiving needs its assignment ended."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            existing = _meter_row(conn, meter_id)
            if existing is None:
                raise ValueError(f"Messpunkt '{meter_id}' wurde nicht gefunden.")
            if not active and assignments.open_assignment_count(conn, existing["id"], date.today()):
                raise ValueError("Zuerst die Zuordnung des Messpunkts beenden, dann den Messpunkt archivieren.")
            conn.execute(
                "UPDATE meters SET archived_at = CASE WHEN ? THEN NULL ELSE COALESCE(archived_at, ?) END, "
                "updated_at = ? WHERE id = ?",
                (int(active), now, now, existing["id"]),
            )
