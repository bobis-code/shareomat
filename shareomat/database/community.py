# -*- coding: utf-8 -*-
"""
File: shareomat/database/community.py

Purpose:
    Read and write the LEG/ZEV community row in SQLite.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Since schema 19 the table holds several LEGs (ADR-0012 pt. 1), each with
    a key Shareomat gives it (leg-0001, from the AUTOINCREMENT id, never
    reused) and the grid operator's CommunityID as community_ref. The LEG a
    request works on comes from shareomat.leg_context (the web server sets it
    from the address /leg/<key>/…); without one, the first LEG by id applies,
    as before. current_community_row_id() is the one place every other module
    asks; ensure_community_row_id() also creates an empty LEG if the setup
    wizard has not run yet.

    The Python model keeps its names until P8: Community.community_id is the
    CommunityID (column community_ref), Community.active means "not archived".
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from shareomat.database.schema import community_key
from shareomat.database.sqlite import connect, date_to_str, now_iso, str_to_date
from shareomat.leg_context import active_leg
from shareomat.models.community import Community


# ── Private helpers ──────────────────────────────────────────────────────────


def _row_to_community(row: sqlite3.Row) -> Community:
    return Community(
        community_id=row["community_ref"],
        name=row["name"],
        address_line=row["address_line"],
        postal_code=row["postal_code"],
        city=row["city"],
        active=row["archived_at"] is None,
        eic_code=row["eic_code"],
        vnb_registered_at=str_to_date(row["vnb_registered_at"]),
        vnb_confirmed_start=str_to_date(row["vnb_confirmed_start"]),
    )


def _next_row_id(conn: sqlite3.Connection) -> int:
    """The id AUTOINCREMENT would give next: an id (and so a key) is never used twice."""
    seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'communities'").fetchone()
    highest = conn.execute("SELECT MAX(id) FROM communities").fetchone()[0]
    return max(seq[0] if seq else 0, highest or 0) + 1


def _insert_community(conn: sqlite3.Connection, community: Community, now: str) -> int:
    row_id = _next_row_id(conn)
    conn.execute(
        """
        INSERT INTO communities
            (id, key, display_name, name, community_ref, address_line, postal_code, city, eic_code,
             vnb_registered_at, vnb_confirmed_start, archived_at, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row_id, community_key(row_id), community.name, community.name, community.community_id,
            community.address_line, community.postal_code, community.city, community.eic_code,
            date_to_str(community.vnb_registered_at), date_to_str(community.vnb_confirmed_start),
            None if community.active else now, now, now,
        ),
    )
    return row_id


# ── Public functions ─────────────────────────────────────────────────────────


def get_community(db_path: Path) -> Community | None:
    """Return the current LEG, or None if none has been created yet (fresh install)."""
    with connect(db_path) as conn:
        row_id = current_community_row_id(conn)
        row = conn.execute("SELECT * FROM communities WHERE id = ?", (row_id,)).fetchone() if row_id else None
        return _row_to_community(row) if row else None


def get_community_key(db_path: Path) -> str | None:
    """The key of the current LEG (leg-0001), or None on a fresh install."""
    with connect(db_path) as conn:
        row_id = current_community_row_id(conn)
        row = conn.execute("SELECT key FROM communities WHERE id = ?", (row_id,)).fetchone() if row_id else None
        return row["key"] if row else None


def original_leg_row_id(db_path: Path) -> int | None:
    """Internal id of the first LEG ever created (leg-0001 in a normal installation), None without LEG.

    The add-on options, the receive folder state/swisseldex, the raw backup
    folder and the secret swisseldex.password stay with it (P8d, ADR-0017);
    every further LEG has its own.
    """
    with connect(db_path) as conn:
        row = conn.execute("SELECT MIN(id) AS id FROM communities").fetchone()
    return row["id"] if row and row["id"] is not None else None


def list_legs(db_path: Path, *, include_archived: bool = False) -> list[dict]:
    """Every LEG as {id, key, name, archived}, in key order (for the LEG selector)."""
    query = "SELECT id, key, display_name, archived_at FROM communities"
    if not include_archived:
        query += " WHERE archived_at IS NULL"
    with connect(db_path) as conn:
        return [{"id": r["id"], "key": r["key"], "name": r["display_name"] or r["key"],
                 "archived": r["archived_at"] is not None}
                for r in conn.execute(query + " ORDER BY id")]


def leg_row_id_by_key(db_path: Path, key: str) -> int | None:
    """Internal id of the LEG with this key, or None (unknown or archived)."""
    with connect(db_path) as conn:
        row = conn.execute("SELECT id FROM communities WHERE key = ? AND archived_at IS NULL", (key,)).fetchone()
        return row["id"] if row else None


def save_community(db_path: Path, community: Community) -> Community:
    """Create or update the current LEG (or the first one, if none is chosen)."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            row_id = current_community_row_id(conn)
            existing = (conn.execute("SELECT id, archived_at FROM communities WHERE id = ?", (row_id,)).fetchone()
                        if row_id else None)
            if existing:
                archived_at = None if community.active else (existing["archived_at"] or now)
                conn.execute(
                    """
                    UPDATE communities
                    SET community_ref=?, name=?, address_line=?, postal_code=?, city=?,
                        archived_at=?, eic_code=?, vnb_registered_at=?, vnb_confirmed_start=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        community.community_id, community.name, community.address_line,
                        community.postal_code, community.city, archived_at,
                        community.eic_code, date_to_str(community.vnb_registered_at),
                        date_to_str(community.vnb_confirmed_start), now, existing["id"],
                    ),
                )
            else:
                _insert_community(conn, community, now)
    result = get_community(db_path)
    assert result is not None
    return result


def ensure_community_row_id(conn: sqlite3.Connection) -> int:
    """Return the internal id of the community row, creating an empty one if missing.

    Used by participants/meters/contract CRUD so they can insert rows even
    before the setup wizard's "Gemeinschaft" step has run.
    """
    row_id = current_community_row_id(conn)
    if row_id is not None:
        return row_id
    return _insert_community(conn, Community(community_id="", name=""), now_iso())


def current_community_row_id(conn: sqlite3.Connection) -> int | None:
    """The internal id of the LEG this request works on (shareomat.leg_context), else the first by id.

    A chosen LEG that does not exist gives None: nothing is read or written for it (fail closed).
    Without a choice the first LEG that is not archived applies.
    """
    chosen = active_leg()
    if chosen is not None:
        row = conn.execute("SELECT id FROM communities WHERE id = ?", (chosen,)).fetchone()
        return row[0] if row else None
    # Without a choice: the first LEG that is not archived (the first of all if every one is archived).
    row = conn.execute("SELECT id FROM communities ORDER BY archived_at IS NOT NULL, id LIMIT 1").fetchone()
    return row[0] if row else None


def create_community(db_path: Path, community: Community) -> str:
    """Create another LEG; returns its key (leg-NNNN, never used before)."""
    with connect(db_path) as conn:
        with conn:
            row_id = _insert_community(conn, community, now_iso())
            return conn.execute("SELECT key FROM communities WHERE id = ?", (row_id,)).fetchone()["key"]
