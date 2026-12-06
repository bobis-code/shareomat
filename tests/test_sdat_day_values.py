# -*- coding: utf-8 -*-
"""Day table of the E66 data (ADR-0033): period_sums() from the stored days equals the deliveries.

The reference is _period_sums_from_deliveries(), the unchanged way that unpacks every delivery. Every
field of the result is compared: the six energies, temporary/estimated values, expected/complete/
mismatched/rounded quarter hours, day and month rows, files. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

import shareomat.database.sdat_analysis as analysis
import shareomat.database.sdat_day_values as day_values
from shareomat.database.meters import create_meter
from shareomat.database.metering import connect_metering
from shareomat.database.participants import create_participant
from shareomat.database.sdat_analysis import DayValuesNotReady, _period_sums_from_deliveries, period_sums
from shareomat.database.sdat_day_values import RULE_VERSION, process_pending
from shareomat.models.meter import Meter
from shareomat.models.participant import Participant
from tests.official_delivery import ZURICH
from tests.sdat_fixtures import CONSUMER, PRODUCER, Document, Series
from tests.test_sdat_import_and_billing import _import, leg  # noqa: F401  (fixture)

SLOT = timedelta(minutes=15)
LATE_JOINER = "CH1000000000000000000000000000003"      # in the master data, never delivered


def _at(*args) -> datetime:
    return datetime(*args, tzinfo=ZURICH).astimezone(timezone.utc)


def _slots(first: datetime, last: datetime) -> list[datetime]:
    out, slot = [], first
    while slot < last:
        out.append(slot)
        slot += SLOT
    return out


def _flows(point, direction, first, last, *, shift=0, conditions=None, broken=None, types=("total", "local", "residual")):
    """The series of one flow: values change from quarter hour to quarter hour; `broken` index -> residual error."""
    slots = _slots(first, last)
    total = [Decimal("0.200") + Decimal((i + shift) % 97) / 1000 for i in range(len(slots))]
    local = [Decimal("0.050") + Decimal((i * 3 + shift) % 13) / 1000 for i in range(len(slots))]
    residual = [t - l + (broken or {}).get(i, Decimal(0)) for i, (t, l) in enumerate(zip(total, local))]
    values = {"total": total, "local": local, "residual": residual}
    return [Series(point, direction, kind, [f"{v:.3f}" for v in values[kind]], conditions, start=first)
            for kind in types]


def _deliver(db, tmp, name, series, *, created, status="9"):
    document = Document(series=series, created=created, status=status, document_id=name,
                        report_start=series[0].start, report_end=_at(2026, 11, 2))
    outcome = _import(db, tmp, f"{name}.xml", document)
    assert outcome.imported, outcome


def _in_leg(point: str, day: date) -> bool:
    """Who belongs to the LEG on which day (replaces the master data rule in both ways alike)."""
    if point == CONSUMER:
        return day >= date(2026, 10, 5)
    if point == LATE_JOINER:
        return date(2026, 10, 20) <= day <= date(2026, 10, 27)
    return point == PRODUCER


@pytest.fixture
def scenario(leg, monkeypatch):  # noqa: F811
    db, _, tmp = leg
    create_participant(db, Participant("test-late", "test-late", address_line="Beispielweg 0", postal_code="0000",
                                       city="Testort"))
    create_meter(db, Meter(LATE_JOINER, "test-late", "test-late", "consumer"))
    monkeypatch.setattr(analysis, "_in_leg_rules", lambda db_path: _in_leg)
    october, november = _at(2026, 10, 1), _at(2026, 11, 1)
    gap_from, gap_to = _at(2026, 10, 12, 6), _at(2026, 10, 12, 9)
    day = len(_slots(october, _at(2026, 10, 2)))
    monthly = (
        # the consumer, with a gap (two series), temporary values on 03.10. and replacement values on 04.10.
        _flows(CONSUMER, "consumption", october, gap_from,
               conditions=[""] * (2 * day) + ["21"] * day + ["56"] * day + [""] * (len(_slots(october, gap_from)) - 4 * day),
               broken={5 * day + 10: Decimal("0.005"), 5 * day + 20: Decimal("0.001")})
        + _flows(CONSUMER, "consumption", gap_to, november, shift=3)
        # the producer feeds in all month (25.10.: 100 quarter hours) ...
        + _flows(PRODUCER, "production", october, november, shift=11,
                 broken={12 * day + 5: Decimal("0.004")})          # 13.10. 01:15: off in this direction ...
        # ... and draws from 10.10. on: first without the grid part (incomplete), complete from 12.10.
        + _flows(PRODUCER, "consumption", _at(2026, 10, 10), _at(2026, 10, 12), types=("total", "local"))
        + _flows(PRODUCER, "consumption", _at(2026, 10, 12), november, shift=7,
                 broken={day + 5: Decimal("0.001")})                # ... and only rounded in the other one
    )
    _deliver(db, tmp, "monat-oktober", monthly, created=datetime(2026, 11, 7, 5, tzinfo=timezone.utc))
    # later: temporary values never replace plausibilised ones (20.–22.10.) ...
    _deliver(db, tmp, "vorlaeufig", _flows(CONSUMER, "consumption", _at(2026, 10, 20), _at(2026, 10, 23), shift=40,
                                            conditions=["21"] * 3 * 96),
             created=datetime(2026, 11, 8, 5, tzinfo=timezone.utc))
    # ... a plausibilised correction does (21.10.) ...
    _deliver(db, tmp, "korrektur", _flows(CONSUMER, "consumption", _at(2026, 10, 21), _at(2026, 10, 22), shift=50),
             created=datetime(2026, 11, 9, 5, tzinfo=timezone.utc))
    # ... a cancellation removes the producer's feed-in of 15.10. ...
    _deliver(db, tmp, "storno", _flows(PRODUCER, "production", _at(2026, 10, 15), _at(2026, 10, 16), shift=11 + 14 * 96),
             created=datetime(2026, 11, 10, 5, tzinfo=timezone.utc), status="1")
    # ... and the latest delivery reaches into 01.11. until 10:00 only (horizon in the middle of a day).
    _deliver(db, tmp, "heute", _flows(CONSUMER, "consumption", november, _at(2026, 11, 1, 10), types=("total",)),
             created=datetime(2026, 11, 11, 5, tzinfo=timezone.utc))
    return db, tmp


def _same(db, start, end, point=None):
    reference = _period_sums_from_deliveries(db, start, end, metering_point_id=point)
    stored = period_sums(db, start, end, metering_point_id=point, from_deliveries_if_needed=False)
    assert stored.from_day_table and not reference.from_day_table
    assert dataclasses.replace(stored, from_day_table=False) == reference
    return reference


PERIODS = [
    (date(2026, 10, 1), date(2026, 11, 1)),       # month
    (date(2026, 10, 25), date(2026, 10, 26)),     # winter time: 100 quarter hours
    (date(2026, 10, 12), date(2026, 10, 13)),     # gap
    (date(2026, 10, 1), date(2026, 10, 8)),       # week: temporary, replacement, mismatch, rounding, not yet member
    (date(2026, 10, 9), date(2026, 10, 14)),      # a direction that appears, first incomplete
    (date(2026, 10, 14), date(2026, 10, 23)),     # cancellation, correction, ignored temporary values, a joiner
    (date(2026, 10, 31), date(2026, 11, 3)),      # latest delivery ends at 10:00 of 01.11.
    (date(2026, 9, 1), date(2026, 11, 30)),       # long: month rows
    (date(2026, 9, 1), date(2026, 9, 3)),         # before any data
    (date(2026, 11, 5), date(2026, 11, 6)),       # after all data
]


@pytest.mark.parametrize("start,end", PERIODS)
def test_all_points_equal_the_deliveries(scenario, start, end):
    db, _ = scenario
    process_pending(db)
    _same(db, start, end)


@pytest.mark.parametrize("point", [CONSUMER, PRODUCER, LATE_JOINER, CONSUMER.lower(), "CH9999999999999999999999999999999"])
@pytest.mark.parametrize("start,end", [PERIODS[0], PERIODS[3], PERIODS[6]])
def test_one_point_equals_the_deliveries(scenario, point, start, end):
    db, _ = scenario
    process_pending(db)
    _same(db, start, end, point)


def test_the_scenario_really_has_every_case(scenario):
    db, _ = scenario
    process_pending(db)
    month = _same(db, *PERIODS[0])
    check = month.total_check
    assert check.mismatched == 2 and check.rounded == 1 and check.missing > 0   # a quarter hour is never both
    # per value (3 energies x 96); files: the monthly delivery and the correction (temporary ones are
    # ignored, a cancellation leaves no value, the latest delivery is in November)
    assert month.total.temporary == 288 and month.total.estimated == 288 and month.files == 2
    assert {p.metering_point_id for p in month.points} == {CONSUMER, PRODUCER, LATE_JOINER}
    late = next(p for p in month.points if p.metering_point_id == LATE_JOINER)
    assert late.check.expected == 7 * 96 + 100 and late.check.complete == 0      # 20.–27.10., 25.10. has 100
    winter = _same(db, *PERIODS[1])
    assert winter.total_check.expected == 3 * 100                     # three points belong to the LEG that day
    assert _same(db, *PERIODS[7]).row_unit == "month"


def test_until_built_the_deliveries_are_read_or_it_says_not_ready(scenario):
    db, tmp = scenario
    assert not period_sums(db, *PERIODS[0]).from_day_table
    with pytest.raises(DayValuesNotReady):
        period_sums(db, *PERIODS[0], from_deliveries_if_needed=False)
    process_pending(db)
    assert period_sums(db, *PERIODS[0]).from_day_table
    # a new delivery for 03.10.: that period waits for the worker, another one does not
    _deliver(db, tmp, "nachtrag", _flows(CONSUMER, "consumption", _at(2026, 10, 3), _at(2026, 10, 4), shift=60),
             created=datetime(2026, 11, 12, 5, tzinfo=timezone.utc))
    with pytest.raises(DayValuesNotReady):
        period_sums(db, date(2026, 10, 1), date(2026, 10, 8), from_deliveries_if_needed=False)
    assert period_sums(db, date(2026, 10, 20), date(2026, 10, 21), from_deliveries_if_needed=False).from_day_table
    process_pending(db)
    _same(db, date(2026, 10, 1), date(2026, 10, 8))
    with connect_metering(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sdat_day_jobs").fetchone()[0] == 0


def test_a_delivery_during_the_build_stays_open(scenario, monkeypatch):
    db, tmp = scenario
    real = day_values._build
    arrived = []

    def build_and_receive(values, document_id):
        if not arrived:
            arrived.append(True)
            _deliver(db, tmp, "waehrenddessen", _flows(PRODUCER, "production", _at(2026, 10, 30), _at(2026, 10, 31),
                                                       shift=90), created=datetime(2026, 11, 13, 5, tzinfo=timezone.utc))
        return real(values, document_id)

    monkeypatch.setattr(day_values, "_build", build_and_receive)
    process_pending(db)
    with pytest.raises(DayValuesNotReady):
        period_sums(db, date(2026, 10, 30), date(2026, 10, 31), from_deliveries_if_needed=False)
    monkeypatch.setattr(day_values, "_build", real)
    process_pending(db)
    _same(db, *PERIODS[0])


def test_a_value_that_is_not_whole_wh_is_never_rounded(scenario, caplog):
    """The importer refuses more than 3 decimals; a stored value with more (e.g. from an older version)
    must still never be rounded: that day is not stored and readers use the deliveries."""
    db, tmp = scenario
    odd = Series(CONSUMER, "consumption", "total", ["0.2505"], start=_at(2026, 10, 7, 12))
    assert not _import(db, tmp, "vier-stellen.xml", Document(series=[odd], document_id="vier")).imported
    with connect_metering(db) as conn, conn:
        doc = conn.execute("SELECT * FROM sdat_documents WHERE outcome = 'imported' ORDER BY id DESC").fetchone()
        new = conn.execute(
            "INSERT INTO sdat_documents (sha256, file_name, origin, document_type, status, source_created_at, "
            "community_id, outcome, first_checked_at, checked_at) VALUES ('f' || hex(randomblob(31)), 'alt.xml', "
            "'swisseldex', 'E66', '9', '2026-11-14T05:00:00+00:00', ?, 'imported', 'x', 'x')",
            (doc["community_id"],)).lastrowid
        conn.execute(
            "INSERT INTO sdat_series (document_ref, metering_point_id, direction, energy_type, product_id, "
            "community_id, interval_start, interval_end, observations) VALUES (?, ?, 'consumption', 'total', "
            "'x', ?, ?, ?, '0.2505;')",
            (new, CONSUMER, doc["community_id"], _at(2026, 10, 7, 12).isoformat(), _at(2026, 10, 7, 12, 15).isoformat()))
    process_pending(db)
    assert "mehr als 3 Nachkommastellen" in caplog.text
    with pytest.raises(DayValuesNotReady):
        period_sums(db, date(2026, 10, 7), date(2026, 10, 8), from_deliveries_if_needed=False)
    sums = period_sums(db, date(2026, 10, 7), date(2026, 10, 8))                 # the deliveries, exact
    assert not sums.from_day_table and sums == _period_sums_from_deliveries(db, date(2026, 10, 7), date(2026, 10, 8))
    assert period_sums(db, date(2026, 10, 8), date(2026, 10, 9)).from_day_table   # other days are fine


def test_another_rule_version_builds_everything_again(scenario, monkeypatch):
    db, _ = scenario
    process_pending(db)
    monkeypatch.setattr(day_values, "RULE_VERSION", RULE_VERSION + 1)
    with pytest.raises(DayValuesNotReady):
        period_sums(db, *PERIODS[0], from_deliveries_if_needed=False)
    assert process_pending(db) > 0
    _same(db, *PERIODS[0])
    with connect_metering(db) as conn:
        assert {r[0] for r in conn.execute("SELECT DISTINCT rule_version FROM sdat_day_values")} == {RULE_VERSION + 1}


def test_existing_deliveries_are_built_on_the_first_round(scenario):
    db, _ = scenario
    with connect_metering(db) as conn, conn:          # as after an update: jobs gone, no state yet
        conn.execute("DELETE FROM sdat_day_jobs")
        conn.execute("DELETE FROM sdat_day_state")
    process_pending(db)
    _same(db, *PERIODS[0])


def test_the_worker_reads_by_community_id_without_a_leg(scenario, monkeypatch):
    db, _ = scenario
    import shareomat.database.sdat_store as store
    monkeypatch.setattr(store, "established_community_id", lambda db_path: "")   # no LEG context at all
    process_pending(db)
    monkeypatch.undo()
    monkeypatch.setattr(analysis, "_in_leg_rules", lambda db_path: _in_leg)
    _same(db, *PERIODS[0])


def test_nothing_to_do_is_cheap_and_fine(leg):  # noqa: F811
    db, _, _ = leg
    assert process_pending(db) == 0
    sums = period_sums(db, *PERIODS[0])
    assert not sums.from_day_table and not sums.total.consumption_total and sums.data_until is None
