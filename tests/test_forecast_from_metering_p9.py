# -*- coding: utf-8 -*-
"""Step P9a (concept 11.4, ADR-0021): the demand forecast for Emsomat reads the official SDAT values in
metering.db by the same "which value counts" rule as billing; no copy of the values is kept any more."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import main as app
from shareomat.core.collector.sdat_import import import_sdat_file
from shareomat.database.community import save_community
from shareomat.database.consumption_forecasts import list_consumption_forecasts
from shareomat.sparkplug.coordinator_store import coordinator_db_path
from shareomat.database.meters import create_meter
from shareomat.database.participants import create_participant
from shareomat.database.sdat_store import official_consumption_readings
from shareomat.database.sqlite import init_db
from shareomat.models.community import Community
from shareomat.models.meter import Meter
from shareomat.models.participant import Participant
from tests.sdat_fixtures import CONSUMER, PRODUCER, RECEIVER_EIC, Document, build, day_start, leg_day

SLOTS = 96
DAYS = 22


@pytest.fixture
def leg(tmp_path):
    db = tmp_path / "shareomat.db"
    init_db(db)
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha", eic_code=RECEIVER_EIC))
    for pid, point, role in (("test-load", CONSUMER, "consumer"), ("test-pv", PRODUCER, "producer")):
        create_participant(db, Participant(pid, pid))
        create_meter(db, Meter(point, pid, pid, role))
    return db, tmp_path


def _import_day(db, tmp, start: datetime, consumer_total: str, index: int, status: str = "9"):
    series = leg_day([consumer_total] * SLOTS, ["1.000"] * SLOTS, ["3.000"] * SLOTS, ["1.000"] * SLOTS, start=start)
    doc = Document(series=series, report_start=start, report_end=start + timedelta(days=1),
                   document_id=f"TEST-DAY-{index}-{status}", status=status,
                   created=datetime(2026, 12, 7, 5, index % 60, tzinfo=timezone.utc))
    data = build(doc, start)
    path = tmp / f"day-{index}-{status}.xml"
    path.write_bytes(data)
    outcome = import_sdat_file(db, path, hashlib.sha256(data).hexdigest(), file_name=path.name, origin="swisseldex")
    assert outcome.imported, outcome.message


def _recent_days(count: int) -> list[datetime]:
    today = datetime.now(timezone.utc).astimezone().date()
    return [day_start(datetime(d.year, d.month, d.day)) for d in (today - timedelta(days=n) for n in range(count, 0, -1))]


def test_only_the_measured_consumption_is_read(leg):
    db, tmp = leg
    [start] = _recent_days(1)
    _import_day(db, tmp, start, "2.000", 0)
    readings = official_consumption_readings(db, start, start + timedelta(days=1))
    assert {r.meter_id for r in readings} == {CONSUMER}                 # no production, no LEG/residual split
    assert len(readings) == SLOTS and {r.direction for r in readings} == {"import"}
    assert {r.value_kwh for r in readings} == {2.0} and {r.source_file for r in readings} == {"SDAT"}


def test_a_later_delivery_counts_as_in_billing(leg):
    db, tmp = leg
    [start] = _recent_days(1)
    _import_day(db, tmp, start, "2.000", 0)
    _import_day(db, tmp, start, "2.500", 1)                             # corrected by the grid operator
    readings = official_consumption_readings(db, start, start + timedelta(days=1))
    assert {r.value_kwh for r in readings} == {2.5} and len(readings) == SLOTS


def test_the_forecast_for_emsomat_is_computed_from_metering_db(leg):
    db, tmp = leg
    for index, start in enumerate(_recent_days(DAYS)):
        _import_day(db, tmp, start, "2.000", index)
    app._maybe_recompute_demand_forecast(db)
    points = list_consumption_forecasts(coordinator_db_path(db), scope="leg")
    assert points and all(p.quality == "ok" for p in points)
    assert {round(p.forecast_kwh, 6) for p in points} == {2.0}


def test_no_copy_of_the_values_is_kept(leg):
    db, tmp = leg
    [start] = _recent_days(1)
    _import_day(db, tmp, start, "2.000", 0)
    app._maybe_recompute_demand_forecast(db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'meter_readings'").fetchone() is None
