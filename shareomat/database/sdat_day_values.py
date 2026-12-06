# -*- coding: utf-8 -*-
"""
File: shareomat/database/sdat_day_values.py

Purpose:
    The day table of the grid operator's E66 data (ADR-0033): every local
    day of every metering point is computed once, when its deliveries
    arrive, and stored. "Summen & Auswertung" and the start page read the
    stored days instead of unpacking every delivery on every call.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * Built only with load_official_values(), i.e. the same rule which
      delivered value counts as the billing uses. A day is always built
      again from all deliveries, never corrected by adding a difference.
    * The trigger on sdat_series (metering.py) records what to build
      (sdat_day_jobs) in the same transaction as the delivery.
      process_pending() builds it per CommunityID, month by month, in blocks
      of metering points, and removes the jobs it took only at the end. Jobs
      that arrive meanwhile have a higher number and stay. Readers treat a
      period with an open job as not ready, so they never mix old and new.
    * Energy in whole Wh. A value with more than 3 decimals in kWh can't be
      stored exactly: the day gets a row with a problem and readers use the
      deliveries for that period (nothing is rounded).
    * RULE_VERSION: raise it when what a row means changes; every row is then
      built again from the deliveries.
    * The billing does not read this table (ADR-0033).
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from shareomat.database.metering import connect_metering
from shareomat.database.sdat_store import load_official_values

RULE_VERSION = 1

_TZ = ZoneInfo(os.environ.get("SHAREOMAT_TZ", "Europe/Zurich"))
_SLOT = timedelta(minutes=15)
_DIRECTIONS = ("consumption", "production")
_ENERGY_TYPES = ("total", "local", "residual")
_POINTS_PER_BLOCK = 100            # metering points loaded at once (memory)
_MASK_BYTES = 13                   # 100 quarter hours at most (change to winter time)
_TEMPORARY, _ESTIMATED = "21", "56"

_LOCK = threading.Lock()
_WAKE = threading.Event()

logger = logging.getLogger(__name__)


@dataclass
class _DayFacts:
    """One metering point, one local day, one direction, while it is being built."""

    wh: dict[str, int] = field(default_factory=dict)
    present: dict[str, int] = field(default_factory=dict)
    temporary: int = 0
    estimated: int = 0
    mismatched: int = 0
    rounded: int = 0
    documents: set[int] = field(default_factory=set)

    @property
    def has_all(self) -> int:
        mask = -1
        for energy_type in _ENERGY_TYPES:
            mask &= self.present.get(energy_type, 0)
        return mask

    @property
    def has_any(self) -> int:
        mask = 0
        for value in self.present.values():
            mask |= value
        return mask


@dataclass(frozen=True)
class StoredDay:
    """A stored row: kWh per energy type (None: no value of that type that day) and the quarter-hour masks."""

    metering_point_id: str
    day: date
    direction: str
    total: Decimal | None
    local: Decimal | None
    residual: Decimal | None
    temporary: int
    estimated: int
    has_all: int
    has_any: int
    mismatched: int
    rounded: int
    documents: frozenset[int]


# ── Private helpers ─────────────────────────────────────────────────────────


def _local_midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=_TZ).astimezone(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _next_month(day: date) -> date:
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def _exact_wh(value: Decimal) -> int | None:
    """kWh -> whole Wh, only if nothing is lost (never rounded)."""
    scaled = value.scaleb(3)
    if not scaled.is_finite() or scaled != scaled.to_integral_value():
        return None
    return int(scaled)


def _kwh(wh: int | None) -> Decimal | None:
    return None if wh is None else Decimal(wh).scaleb(-3)


def _mask_bytes(mask: int) -> bytes:
    return mask.to_bytes(_MASK_BYTES, "little")


def _mask(blob) -> int:
    return int.from_bytes(blob, "little") if blob else 0


def _build(values, document_id) -> tuple[dict[tuple[str, date, str], _DayFacts], dict[tuple[str, date], str]]:
    """Day facts per (point, local day, direction) from effective values; days that can't be stored exactly."""
    facts: dict[tuple[str, date, str], _DayFacts] = {}
    problems: dict[tuple[str, date], str] = {}
    per_slot: dict[tuple[str, date, str], dict[int, dict[str, int]]] = {}
    midnights: dict[date, datetime] = {}
    for (point, direction, energy_type, slot), official in values.items():
        point = point.strip().upper()
        day = slot.astimezone(_TZ).date()
        if direction not in _DIRECTIONS or energy_type not in _ENERGY_TYPES:
            problems[(point, day)] = f"unbekannte Richtung oder Energieart ({direction}/{energy_type})"
            continue
        wh = _exact_wh(official.value)
        if wh is None:
            problems[(point, day)] = f"Wert {official.value} kWh hat mehr als 3 Nachkommastellen"
            continue
        midnight = midnights.get(day)
        if midnight is None:
            midnight = midnights[day] = _local_midnight(day)
        index = int((slot - midnight) / _SLOT)
        key = (point, day, direction)
        item = facts.setdefault(key, _DayFacts())
        item.wh[energy_type] = item.wh.get(energy_type, 0) + wh
        item.present[energy_type] = item.present.get(energy_type, 0) | (1 << index)
        item.temporary += official.condition == _TEMPORARY
        item.estimated += official.condition == _ESTIMATED
        item.documents.add(document_id(official.sha256))
        per_slot.setdefault(key, {}).setdefault(index, {})[energy_type] = wh
    for key, slots in per_slot.items():
        item = facts[key]
        for index, parts in slots.items():
            if len(parts) == len(_ENERGY_TYPES):
                difference = abs(parts["total"] - parts["local"] - parts["residual"])
                if difference > 1:                    # more than the SDAT resolution of 0.001 kWh
                    item.mismatched |= 1 << index
                elif difference:
                    item.rounded |= 1 << index
    for point, day, direction in [key for key in facts if (key[0], key[1]) in problems]:
        del facts[(point, day, direction)]
    return facts, problems


def _ensure_rule(conn) -> None:
    """A table of another RULE_VERSION (or none yet) is emptied and every delivered point queued again."""
    row = conn.execute("SELECT value FROM sdat_day_state WHERE key = 'rule_version'").fetchone()
    if row is not None and row[0] == str(RULE_VERSION):
        return
    with conn:
        conn.execute("DELETE FROM sdat_day_values")
        conn.execute(
            """
            INSERT INTO sdat_day_jobs (community_id, metering_point_id, range_start, range_end)
            SELECT community_id, UPPER(TRIM(metering_point_id)), MIN(interval_start), MAX(interval_end)
            FROM sdat_series WHERE metering_point_id != ''
            GROUP BY community_id, UPPER(TRIM(metering_point_id))
            """)
        conn.execute("INSERT OR REPLACE INTO sdat_day_state (key, value) VALUES ('rule_version', ?)",
                     (str(RULE_VERSION),))
    logger.info("Day table (rule %d): every delivered metering point queued for building", RULE_VERSION)


def _plan(jobs) -> dict[str, dict[date, dict[str, tuple[date, date]]]]:
    """community -> month -> point -> (first, last local day) to build."""
    plan: dict[str, dict[date, dict[str, tuple[date, date]]]] = {}
    for community, point, range_start, range_end in jobs:
        first = datetime.fromisoformat(range_start).astimezone(_TZ).date()
        last = (datetime.fromisoformat(range_end) - _SLOT).astimezone(_TZ).date()
        month = first.replace(day=1)
        while month <= last:
            low, high = max(first, month), min(last, _next_month(month) - timedelta(days=1))
            points = plan.setdefault(community, {}).setdefault(month, {})
            known = points.get(point)
            points[point] = (min(low, known[0]), max(high, known[1])) if known else (low, high)
            month = _next_month(month)
    return plan


def _write(db_path: Path, community: str, block: list[str], low: date, high: date, facts, problems) -> int:
    rows = []
    for (point, day, direction), item in facts.items():
        rows.append((community, point, day.isoformat(), direction, RULE_VERSION,
                     item.wh.get("total"), item.wh.get("local"), item.wh.get("residual"),
                     item.temporary, item.estimated, _mask_bytes(item.has_all), _mask_bytes(item.has_any),
                     _mask_bytes(item.mismatched), _mask_bytes(item.rounded),
                     ",".join(str(i) for i in sorted(item.documents)), ""))
    for (point, day), reason in problems.items():
        rows.append((community, point, day.isoformat(), "", RULE_VERSION, None, None, None, 0, 0,
                     None, None, None, None, "", reason))
    marks = ", ".join("?" * len(block))
    with connect_metering(db_path) as conn:
        with conn:
            conn.execute(f"DELETE FROM sdat_day_values WHERE community_id = ? AND day >= ? AND day <= ? "
                         f"AND metering_point_id IN ({marks})", (community, low.isoformat(), high.isoformat(), *block))
            conn.executemany(
                """
                INSERT INTO sdat_day_values (community_id, metering_point_id, day, direction, rule_version,
                    total_wh, local_wh, residual_wh, temporary, estimated, has_all, has_any, mismatched, rounded,
                    documents, problem)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, rows)
    for (point, day), reason in problems.items():
        logger.warning("Day table: %s on %s not stored (%s); readers use the deliveries", point, day, reason)
    return len(rows)


def _document_ids(db_path: Path):
    """sha256 -> id of sdat_documents, read again when a newer delivery shows up."""
    known: dict[str, int] = {}

    def lookup(sha256: str) -> int:
        if sha256 not in known:
            with connect_metering(db_path) as conn:
                known.update({row[1]: row[0] for row in conn.execute("SELECT id, sha256 FROM sdat_documents")})
        return known[sha256]
    return lookup


# ── Public functions ────────────────────────────────────────────────────────


def process_pending(db_path: Path) -> int:
    """Build every day that has an open job; returns the number of rows written. One caller at a time."""
    with _LOCK:
        with connect_metering(db_path) as conn:
            _ensure_rule(conn)
            top = conn.execute("SELECT MAX(id) FROM sdat_day_jobs").fetchone()[0]
            if top is None:
                return 0
            jobs = [tuple(row) for row in conn.execute(
                "SELECT community_id, metering_point_id, range_start, range_end FROM sdat_day_jobs WHERE id <= ?",
                (top,))]
        document_id = _document_ids(db_path)
        written = 0
        for community, months in _plan(jobs).items():
            for month in sorted(months):
                points = months[month]
                names = sorted(points)
                for begin in range(0, len(names), _POINTS_PER_BLOCK):
                    block = names[begin:begin + _POINTS_PER_BLOCK]
                    low = min(points[p][0] for p in block)
                    high = max(points[p][1] for p in block)
                    data = load_official_values(db_path, _local_midnight(low), _local_midnight(high + timedelta(days=1)),
                                                document_type="E66", metering_point_ids=block,
                                                community_id=community)
                    facts, problems = _build(data.values, document_id)
                    written += _write(db_path, community, block, low, high, facts, problems)
        with connect_metering(db_path) as conn:
            with conn:
                conn.execute("DELETE FROM sdat_day_jobs WHERE id <= ?", (top,))
        return written


def stored_days(db_path: Path, community_id: str, start: date, end: date,
                metering_point_id: str | None = None) -> list[StoredDay] | None:
    """The stored days of [start, end) of a CommunityID (or of one point), or None if not ready.

    Not ready: the table is of another rule version, a job overlapping the period is open, or a day of the
    period could not be stored exactly. Everything is read from one state of the file.
    """
    begin, finish = _iso(_local_midnight(start)), _iso(_local_midnight(end))
    point = metering_point_id.strip().upper() if metering_point_id else None
    point_filter = " AND metering_point_id = ?" if point else ""
    point_param = (point,) if point else ()
    with connect_metering(db_path) as conn:
        conn.execute("BEGIN")
        try:
            row = conn.execute("SELECT value FROM sdat_day_state WHERE key = 'rule_version'").fetchone()
            if row is None or row[0] != str(RULE_VERSION):
                return None
            if conn.execute("SELECT 1 FROM sdat_day_jobs WHERE community_id = ? AND range_start < ? "
                            "AND range_end > ?" + point_filter + " LIMIT 1",
                            (community_id, finish, begin, *point_param)).fetchone():
                return None
            rows = conn.execute(
                "SELECT * FROM sdat_day_values WHERE community_id = ? AND day >= ? AND day < ?" + point_filter,
                (community_id, start.isoformat(), end.isoformat(), *point_param)).fetchall()
        finally:
            conn.rollback()
    days = []
    for row in rows:
        if row["problem"]:
            return None
        days.append(StoredDay(
            metering_point_id=row["metering_point_id"], day=date.fromisoformat(row["day"]),
            direction=row["direction"], total=_kwh(row["total_wh"]), local=_kwh(row["local_wh"]),
            residual=_kwh(row["residual_wh"]), temporary=row["temporary"], estimated=row["estimated"],
            has_all=_mask(row["has_all"]), has_any=_mask(row["has_any"]), mismatched=_mask(row["mismatched"]),
            rounded=_mask(row["rounded"]),
            documents=frozenset(int(i) for i in row["documents"].split(",") if i)))
    return days


def wake() -> None:
    """New deliveries: let the worker build at once instead of at its next round."""
    _WAKE.set()


def run_forever(db_path: Path, *, interval_seconds: float = 60.0, stop: threading.Event | None = None) -> None:
    """The worker thread: builds open days after every import and at least once per interval."""
    while stop is None or not stop.is_set():
        try:
            written = process_pending(db_path)
            if written:
                logger.info("Day table: %d day rows built", written)
        except Exception:  # noqa: BLE001 — the worker must survive; readers fall back to the deliveries
            logger.exception("Day table: building failed, will try again")
        _WAKE.wait(interval_seconds)
        _WAKE.clear()
