# -*- coding: utf-8 -*-
"""Step P8d (ADR-0017): with several LEGs, each LEG finds its own CommunityID in the grid operator's data
through its own metering points; its deliveries, values and release guard stay apart from the other LEG's."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from shareomat.core.collector.sdat_import import import_sdat_file
from shareomat.database.community import create_community, list_legs, save_community
from shareomat.database.meters import create_meter
from shareomat.database.participants import create_participant
from shareomat.database.sdat_store import established_community_id, leg_metering_revision, load_official_values
from shareomat.database.sqlite import init_db
from shareomat.leg_context import use_leg
from shareomat.models.community import Community
from shareomat.models.meter import Meter
from shareomat.models.participant import Participant
from tests.sdat_fixtures import (
    COMMUNITY,
    CONSUMER,
    OTHER_COMMUNITY,
    PRODUCER,
    RECEIVER_EIC,
    Document,
    Series,
    build,
    leg_day,
)

SLOTS = 96
MONTH_START = datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc)
MONTH_END = datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc)
DAY_END = datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc)
CONSUMER_B = "CH1000000000000000000000000000003"
PRODUCER_B = "CH1000000000000000000000000000004"


def _series(consumer: str, producer: str, community: str) -> list[Series]:
    out = []
    for point, direction, total, local in ((consumer, "consumption", "2.000", "1.500"),
                                           (producer, "production", "3.000", "1.500")):
        residual = str(Decimal(total) - Decimal(local))
        for energy_type, value in (("total", total), ("local", local), ("residual", residual)):
            out.append(Series(point, direction, energy_type, [value] * SLOTS, None, community))
    return out


def _doc(series) -> Document:
    return Document(series=series, report_start=MONTH_START, report_end=MONTH_END)


def _import(db, tmp_path, name, doc):
    data = build(doc)
    path = tmp_path / name
    path.write_bytes(data)
    return import_sdat_file(db, path, hashlib.sha256(data).hexdigest(), file_name=name, origin="swisseldex")


@pytest.fixture
def two_legs(tmp_path):
    db = tmp_path / "shareomat.db"
    init_db(db)
    save_community(db, Community(community_id=COMMUNITY, name="LEG Alpha", eic_code=RECEIVER_EIC))
    create_community(db, Community(community_id=OTHER_COMMUNITY, name="LEG Beta", eic_code=RECEIVER_EIC))
    legs = {leg["key"]: leg["id"] for leg in list_legs(db)}
    for key, consumer, producer in (("leg-0001", CONSUMER, PRODUCER), ("leg-0002", CONSUMER_B, PRODUCER_B)):
        with use_leg(legs[key]):
            for pid, point, role in (("test-load", consumer, "consumer"), ("test-pv", producer, "producer")):
                create_participant(db, Participant(pid, pid))
                create_meter(db, Meter(point, pid, pid, role))
    return db, legs["leg-0001"], legs["leg-0002"], tmp_path


def test_each_leg_imports_and_reads_its_own_deliveries(two_legs):
    db, alpha, beta, tmp = two_legs
    with use_leg(alpha):
        assert _import(db, tmp, "alpha.xml", _doc(leg_day(["2.000"] * SLOTS, ["1.500"] * SLOTS,
                                                          ["3.000"] * SLOTS, ["1.500"] * SLOTS))).imported
    with use_leg(beta):
        assert established_community_id(db) == ""                 # nothing of Beta yet
        outcome = _import(db, tmp, "beta.xml", _doc(_series(CONSUMER_B, PRODUCER_B, OTHER_COMMUNITY)))
        assert outcome.imported, outcome.message
        assert established_community_id(db) == OTHER_COMMUNITY
        points = {key[0] for key in load_official_values(db, MONTH_START, DAY_END).values}
        assert points == {CONSUMER_B, PRODUCER_B}
    with use_leg(alpha):
        assert established_community_id(db) == COMMUNITY
        points = {key[0] for key in load_official_values(db, MONTH_START, DAY_END).values}
        assert points == {CONSUMER, PRODUCER}


def test_a_delivery_of_the_other_leg_is_rejected_and_later_imported_by_its_own(two_legs):
    db, alpha, beta, tmp = two_legs
    doc = _doc(_series(CONSUMER_B, PRODUCER_B, OTHER_COMMUNITY))
    with use_leg(alpha):
        outcome = _import(db, tmp, "beta.xml", doc)
        assert not outcome.imported and outcome.reason_code == "NO_OWN_SERIES"
        assert established_community_id(db) == ""
    with use_leg(beta):
        assert _import(db, tmp, "beta.xml", doc).imported           # checked again, now by its own LEG


def test_the_release_guard_counts_only_the_deliveries_of_its_leg(two_legs):
    db, alpha, beta, tmp = two_legs
    with use_leg(alpha):
        _import(db, tmp, "alpha.xml", _doc(leg_day(["2.000"] * SLOTS, ["1.500"] * SLOTS,
                                                   ["3.000"] * SLOTS, ["1.500"] * SLOTS)))
        before = leg_metering_revision(db)
        assert before[0] == COMMUNITY and before[1] > 0
    with use_leg(beta):
        _import(db, tmp, "beta.xml", _doc(_series(CONSUMER_B, PRODUCER_B, OTHER_COMMUNITY)))
    with use_leg(alpha):
        assert leg_metering_revision(db) == before                  # Beta's delivery doesn't stop Alpha's release


def test_meters_under_two_community_ids_are_decided_by_the_entered_one(two_legs):
    db, alpha, beta, tmp = two_legs
    with use_leg(beta):
        _import(db, tmp, "beta.xml", _doc(_series(CONSUMER_B, PRODUCER_B, OTHER_COMMUNITY)))
    with use_leg(alpha):
        # Alpha's points also appear in a delivery under Beta's CommunityID (e.g. a wrongly assigned file)
        _import(db, tmp, "alpha.xml", _doc(leg_day(["2.000"] * SLOTS, ["1.500"] * SLOTS,
                                                   ["3.000"] * SLOTS, ["1.500"] * SLOTS)))
        assert established_community_id(db) == COMMUNITY
    from shareomat.database.metering import connect_metering
    from shareomat.database.sdat_store import established_in

    with connect_metering(db) as conn:
        conn.execute("UPDATE sdat_series SET community_id = ? WHERE metering_point_id = ? AND id = "
                     "(SELECT MIN(id) FROM sdat_series WHERE metering_point_id = ?)",
                     (OTHER_COMMUNITY, CONSUMER, CONSUMER))
        conn.commit()
        points = [CONSUMER, PRODUCER]
        assert established_in(conn, leg_count=2, community_ref=COMMUNITY, meter_ids=points) == COMMUNITY
        assert established_in(conn, leg_count=2, community_ref="", meter_ids=points) == ""
        assert established_in(conn, leg_count=2, community_ref="ANDERE", meter_ids=points) == ""


def test_one_leg_keeps_the_rule_of_every_imported_delivery(tmp_path):
    db = tmp_path / "shareomat.db"
    init_db(db)
    save_community(db, Community(community_id="", name="LEG Alpha", eic_code=RECEIVER_EIC))
    for pid, point, role in (("test-load", CONSUMER, "consumer"), ("test-pv", PRODUCER, "producer")):
        create_participant(db, Participant(pid, pid))
        create_meter(db, Meter(point, pid, pid, role))
    _import(db, tmp_path, "alpha.xml", _doc(leg_day(["2.000"] * SLOTS, ["1.500"] * SLOTS,
                                                    ["3.000"] * SLOTS, ["1.500"] * SLOTS)))
    assert established_community_id(db) == COMMUNITY
    assert leg_metering_revision(db)[0] == COMMUNITY     # the rule proven against real data since 0.6.11


def test_the_folder_import_goes_into_the_chosen_leg(two_legs, capsys):
    from shareomat.import_sdat import main as import_main

    db, alpha, beta, tmp = two_legs
    folder = tmp / "ordner"
    folder.mkdir()
    (folder / "beta.xml").write_bytes(build(_doc(_series(CONSUMER_B, PRODUCER_B, OTHER_COMMUNITY))))
    assert import_main([str(folder), "--db", str(db), "--leg", "leg-0099"]) == 1
    assert import_main([str(folder), "--db", str(db), "--leg", "leg-0002"]) == 0
    assert "Eingelesen: 1" in capsys.readouterr().out
    with use_leg(beta):
        assert established_community_id(db) == OTHER_COMMUNITY
