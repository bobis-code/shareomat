# -*- coding: utf-8 -*-
"""
File: shareomat/database/meter_assignments.py

Purpose:
    Which participant a metering point belongs to, from when until when
    (schema 19, ADR-0012 pt. 3): read the history and change it by date.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * No overlap per metering point; NULL valid_from/valid_until = open.
    * A change that would give days of a released billing run containing
      this metering point to someone else is refused (ADR-0001: a released
      result stays what it was).
    * Every change goes through this module, inside the caller's
      transaction (functions taking `conn`), so meter and assignment are
      written together.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from shareomat.database.community import current_community_row_id
from shareomat.database.sqlite import connect, date_to_str, now_iso, str_to_date
from shareomat.models.meter import MeterAssignment

REASON_INITIAL = "Erfassung"
REASON_CHANGE = "Wechsel"
REASON_CORRECTION = "Korrektur"


# ── Private helpers ──────────────────────────────────────────────────────────


def _row_to_assignment(row: sqlite3.Row) -> MeterAssignment:
    return MeterAssignment(
        id=row["id"], meter_id=row["mpid"], participant_id=row["participant_code"],
        valid_from=str_to_date(row["valid_from"]), valid_until=str_to_date(row["valid_until"]),
        reason=row["reason"], created_by=row["created_by"],
    )


_SELECT = """
    SELECT a.*, m.mpid, p.participant_code
    FROM meter_assignments a
    JOIN meters m ON m.id = a.meter_id
    JOIN participants p ON p.id = a.participant_id
"""


def _overlaps(a_from: date | None, a_until: date | None, b_from: date | None, b_until: date | None) -> bool:
    return (a_until is None or b_from is None or b_from <= a_until) and (
        b_until is None or a_from is None or a_from <= b_until)


def _released_until(conn: sqlite3.Connection, meter_row_id: int) -> date | None:
    """Last day of a released billing run that contains this metering point, or None."""
    row = conn.execute(
        """
        SELECT MAX(bp.period_end) AS last FROM billing_record_meters brm
        JOIN billing_records br ON br.id = brm.billing_record_id
        JOIN billing_runs r ON r.id = br.billing_run_id
        JOIN billing_periods bp ON bp.id = r.billing_period_id
        WHERE brm.meter_id = ? AND r.status = 'released'
        """,
        (meter_row_id,),
    ).fetchone()
    return str_to_date(row["last"]) if row and row["last"] else None


def _guard_released(conn: sqlite3.Connection, meter_row_id: int, mpid: str, first_changed_day: date | None) -> None:
    """Refuse changing who a metering point belonged to on a day that is in a released run."""
    released = _released_until(conn, meter_row_id)
    if released is not None and (first_changed_day is None or first_changed_day <= released):
        raise ValueError(
            f"Messpunkt '{mpid}' ist bis {released:%d.%m.%Y} in einer freigegebenen Abrechnung enthalten. "
            "Die Zuordnung kann erst ab dem Tag danach geändert werden.")


def _rows_for_meter(conn: sqlite3.Connection, meter_row_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        _SELECT + " WHERE a.meter_id = ? ORDER BY COALESCE(a.valid_from, '0000-00-00'), a.id", (meter_row_id,)
    ).fetchall()


# ── Public functions ─────────────────────────────────────────────────────────


def list_assignments(db_path: Path, meter_id: str | None = None) -> list[MeterAssignment]:
    """Assignments of the LEG (optionally of one metering point by mpid), oldest first."""
    with connect(db_path) as conn:
        community_id = current_community_row_id(conn)
        if community_id is None:
            return []
        query = _SELECT + " WHERE a.community_id = ?"
        params: list = [community_id]
        if meter_id is not None:
            query += " AND m.mpid = ?"
            params.append(meter_id)
        query += " ORDER BY m.mpid, COALESCE(a.valid_from, '0000-00-00'), a.id"
        return [_row_to_assignment(r) for r in conn.execute(query, params).fetchall()]


def list_assignments_conn(conn: sqlite3.Connection, meter_row_id: int) -> list[MeterAssignment]:
    """Assignments of one metering point inside the caller's transaction, oldest first."""
    return [_row_to_assignment(r) for r in _rows_for_meter(conn, meter_row_id)]


def assignments_by_meter(db_path: Path) -> dict[str, list[MeterAssignment]]:
    """mpid -> its assignments, oldest first (one read for a whole billing preview)."""
    result: dict[str, list[MeterAssignment]] = {}
    for assignment in list_assignments(db_path):
        result.setdefault(assignment.meter_id, []).append(assignment)
    return result


def current_participant(assignments: list[MeterAssignment], today: date) -> str:
    """The participant to show for a metering point: covering today, else the next one, else the last one."""
    if not assignments:
        return ""
    covering = [a for a in assignments if a.covers(today)]
    if covering:
        return covering[-1].participant_id
    future = [a for a in assignments if a.valid_from is not None and a.valid_from > today]
    if future:
        return future[0].participant_id
    return assignments[-1].participant_id


def add_assignment(conn: sqlite3.Connection, *, community_id: int, meter_row_id: int, mpid: str,
                   participant_row_id: int, valid_from: date | None, valid_until: date | None,
                   reason: str, created_by: str = "") -> None:
    """Insert one assignment; refuses an overlap and a change inside a released run."""
    if valid_from is not None and valid_until is not None and valid_until < valid_from:
        raise ValueError("Die Zuordnung endet vor ihrem Beginn.")
    for row in _rows_for_meter(conn, meter_row_id):
        if _overlaps(str_to_date(row["valid_from"]), str_to_date(row["valid_until"]), valid_from, valid_until):
            raise ValueError(f"Messpunkt '{mpid}' ist in diesem Zeitraum schon einem Teilnehmer zugeordnet.")
    _guard_released(conn, meter_row_id, mpid, valid_from)
    now = now_iso()
    conn.execute(
        """
        INSERT INTO meter_assignments (community_id, meter_id, participant_id, valid_from, valid_until,
            reason, created_by, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (community_id, meter_row_id, participant_row_id, date_to_str(valid_from), date_to_str(valid_until),
         reason, created_by, now, now),
    )


def change_assignment(conn: sqlite3.Connection, *, community_id: int, meter_row_id: int, mpid: str,
                      participant_row_id: int, valid_from: date, meter_valid_until: date | None,
                      reason: str = REASON_CHANGE, created_by: str = "") -> None:
    """From `valid_from` on the metering point belongs to another participant (tenant/owner change).

    The assignment covering the day before is ended then; a later one must
    not exist. Days in a released run can't change (see module notes).
    """
    _guard_released(conn, meter_row_id, mpid, valid_from)
    rows = _rows_for_meter(conn, meter_row_id)
    later = [r for r in rows if r["valid_from"] is not None and str_to_date(r["valid_from"]) >= valid_from]
    if later:
        raise ValueError(f"Messpunkt '{mpid}' hat ab diesem Tag schon eine Zuordnung.")
    now = now_iso()
    for row in rows:
        start, end = str_to_date(row["valid_from"]), str_to_date(row["valid_until"])
        if (start is None or start < valid_from) and (end is None or end >= valid_from):
            conn.execute("UPDATE meter_assignments SET valid_until = ?, updated_at = ? WHERE id = ?",
                         (date_to_str(valid_from - timedelta(days=1)), now, row["id"]))
    add_assignment(conn, community_id=community_id, meter_row_id=meter_row_id, mpid=mpid,
                   participant_row_id=participant_row_id, valid_from=valid_from, valid_until=meter_valid_until,
                   reason=reason, created_by=created_by)


def replace_whole_assignment(conn: sqlite3.Connection, *, community_id: int, meter_row_id: int, mpid: str,
                             participant_row_id: int, valid_from: date | None, valid_until: date | None,
                             reason: str = REASON_CORRECTION, created_by: str = "") -> None:
    """Correct an entry error: the metering point belongs to this participant over its whole lifetime.

    Only while the metering point is in no released run (otherwise the
    earlier result would be credited to someone else).
    """
    _guard_released(conn, meter_row_id, mpid, None)
    conn.execute("DELETE FROM meter_assignments WHERE meter_id = ?", (meter_row_id,))
    add_assignment(conn, community_id=community_id, meter_row_id=meter_row_id, mpid=mpid,
                   participant_row_id=participant_row_id, valid_from=valid_from, valid_until=valid_until,
                   reason=reason, created_by=created_by)


def follow_lifetime(conn: sqlite3.Connection, meter_row_id: int, old_from: date | None, old_until: date | None,
                    new_from: date | None, new_until: date | None) -> None:
    """When the lifetime of a metering point changes, its single lifetime assignment follows it."""
    rows = _rows_for_meter(conn, meter_row_id)
    if len(rows) != 1 or (old_from, old_until) == (new_from, new_until):
        return
    row = rows[0]
    if (str_to_date(row["valid_from"]), str_to_date(row["valid_until"])) != (old_from, old_until):
        return
    conn.execute("UPDATE meter_assignments SET valid_from = ?, valid_until = ?, updated_at = ? WHERE id = ?",
                 (date_to_str(new_from), date_to_str(new_until), now_iso(), row["id"]))


def end_assignment(conn: sqlite3.Connection, *, meter_row_id: int, mpid: str, last_day: date) -> None:
    """The metering point belongs to nobody after `last_day` (the assignment covering it ends then)."""
    _guard_released(conn, meter_row_id, mpid, last_day + timedelta(days=1))
    rows = _rows_for_meter(conn, meter_row_id)
    later = [r for r in rows if r["valid_from"] is not None and str_to_date(r["valid_from"]) > last_day]
    if later:
        raise ValueError(f"Messpunkt '{mpid}' hat nach diesem Tag schon eine Zuordnung.")
    covering = [r for r in rows if (r["valid_from"] is None or str_to_date(r["valid_from"]) <= last_day)
                and (r["valid_until"] is None or str_to_date(r["valid_until"]) > last_day)]
    if not covering:
        raise ValueError(f"Messpunkt '{mpid}' ist an diesem Tag niemandem zugeordnet.")
    conn.execute("UPDATE meter_assignments SET valid_until = ?, updated_at = ? WHERE id = ?",
                 (date_to_str(last_day), now_iso(), covering[-1]["id"]))


def open_assignment_count(conn: sqlite3.Connection, meter_row_id: int, as_of: date) -> int:
    """Assignments of a metering point that still run on or after `as_of`."""
    return conn.execute(
        "SELECT COUNT(*) FROM meter_assignments WHERE meter_id = ? AND (valid_until IS NULL OR valid_until >= ?)",
        (meter_row_id, date_to_str(as_of)),
    ).fetchone()[0]
