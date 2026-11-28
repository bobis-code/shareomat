# -*- coding: utf-8 -*-
"""
File: shareomat/database/migration19/rules.py

Purpose:
    Fixed values and the two small rules the schema-19 copy needs: how the
    meter list of an old billing record is split, and which contract price
    applied on which day of a run.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Iterable

ASSIGNMENT_REASON = "Übernahme aus Schema 18"
ASSIGNMENT_CREATED_BY = "migration"

# Result fingerprints of runs computed before schema 19; new runs use shareomat.database.billing's version.
FINGERPRINT_VERSION_SCHEMA18 = 1

CONTRACT_STATUS_PUBLISHED = "published"


def split_meter_ids(text: str | None) -> list[str]:
    """The metering point ids of an old billing record, written as ",".join(ids) by schema 18."""
    return [part for part in (text or "").split(",") if part]


def version_in_force(conn: sqlite3.Connection, schema: str, community_id: int, day: date) -> dict | None:
    """The published contract version in force on `day` (latest valid_from wins), as a dict."""
    cursor = conn.execute(
        f"""
        SELECT * FROM {schema}.contract_versions
        WHERE community_id = ? AND status = ? AND valid_from <= ? AND (valid_until IS NULL OR valid_until >= ?)
        ORDER BY valid_from DESC LIMIT 1
        """,
        (community_id, CONTRACT_STATUS_PUBLISHED, day.isoformat(), day.isoformat()))
    row = cursor.fetchone()
    if row is None:
        return None
    return dict(zip([d[0] for d in cursor.description], row))


def price_sections(conn: sqlite3.Connection, schema: str, community_id: int, days: Iterable[date]) -> list[dict]:
    """Consecutive days with the same contract version: [{"version", "valid_from", "valid_until"}].

    Days without a version in force have no section (nothing is billed on them).
    """
    sections: list[dict] = []
    previous_day = None
    for day in days:
        version = version_in_force(conn, schema, community_id, day)
        if version is None:
            previous_day = None
            continue
        last = sections[-1] if sections else None
        if last is not None and previous_day is not None and last["version"]["id"] == version["id"]:
            last["valid_until"] = day.isoformat()
        else:
            sections.append({"version": version, "valid_from": day.isoformat(), "valid_until": day.isoformat()})
        previous_day = day
    return sections
