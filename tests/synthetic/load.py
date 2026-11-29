# -*- coding: utf-8 -*-
"""
File: tests/synthetic/load.py

Purpose:
    Load installation for step P0a part 2 and P12 (the measurements behind
    E14/E15 of the rebuild concept): 1000 synthetic participants (about 1100
    metering points) in one LEG or spread over several (--legs 3), monthly
    SDAT deliveries, then timings per LEG for a monthly billing preview,
    saving, release and issuing all documents, the previews of all LEGs at
    the same time (checked for mixed data), and a real backup (ZIP with
    metering.db, compressed and checked).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * Master data, contract, memberships, billing and documents go through the
      same database functions the web UI uses.
    * SDAT values are stored with sdat_store.store_document, the function the
      importer uses; only reading the XML file is skipped (a month of 1100
      metering points would be several hundred MB of XML, and the parser is
      covered by the functional tests).
    * Not part of the regular test suite (minutes, gigabytes). Run:
      python -m tests.synthetic.load <empty-dir> [--participants 1000] [--months 3] [--legs 1] [--measure]
    * All values synthetic.
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from shareomat.config import PathConfig, RuntimeConfig
from shareomat.core.pipeline.raw.sdat_ch import SdatDocument, SdatHeader, SdatSeries
from shareomat.database import billing, invoicing
from shareomat.database.backup import create_backup
from shareomat.database.community import create_community, get_community_key, leg_row_id_by_key, save_community
from shareomat.database.metering import metering_db_path
from shareomat.leg_context import use_leg
from shareomat.database.contract_versions import publish_version, save_draft_version
from shareomat.database.meters import create_meter
from shareomat.database.participant_contract import (
    assign_contract,
    mark_accepted,
    mark_vnb_confirmed,
    mark_vnb_notified,
)
from shareomat.database.participants import create_participant
from shareomat.database.sdat_store import store_document
from shareomat.database.sqlite import init_db
from shareomat.models.community import Community
from shareomat.models.invoicing import PaymentProfile
from shareomat.models.meter import Meter
from shareomat.models.participant import Participant
from shareomat.web.pages.invoices import render_document
from shareomat.web.state import get_state
from tests.sdat_fixtures import RECEIVER_EIC, SENDER_EIC, eic
from tests.synthetic.schema18 import IBAN, _clock, _draft

_TZ = ZoneInfo("Europe/Zurich")
_QUARTER = timedelta(minutes=15)
COMMUNITY_ID = "SYNTH-LOAD"
SDAT_COMMUNITY = "100009-LOAD01"
GRID_AREA_EIC = eic("10YCH-LOADAREA0")
START = date(2024, 11, 1)
CONSUMER_TOTAL, CONSUMER_LOCAL, PRODUCER_RESIDUAL = Decimal("0.300"), Decimal("0.120"), Decimal("0.050")
PRODUCT = {"total": "8716867000030", "local": "2404050010123", "residual": "2404050010124"}


@dataclass
class Timing:
    step: str
    seconds: float
    detail: str = ""


@dataclass
class LoadLeg:
    row_id: int
    key: str
    people: list
    sdat_community: str


@dataclass
class LoadResult:
    db_path: Path
    runtime: RuntimeConfig
    participants: int
    meters: int
    months: list[tuple[int, int]]
    timings: list[Timing] = field(default_factory=list)
    legs: list[LoadLeg] = field(default_factory=list)


# ── Private helpers ──────────────────────────────────────────────────────────


def _mpid(n: int) -> str:
    return f"CH8888888888888888888888{n:09d}"


def _layout(participants: int) -> list[tuple[str, list[tuple[str, str]]]]:
    """(participant code, [(mpid, role)]): 70 % consumers (every 10th with a second meter),
    20 % prosumers, 10 % producers."""
    people, meter_no = [], 0
    for i in range(1, participants + 1):
        code = f"L{i:04d}"
        kind = i % 10
        role = "producer" if kind == 0 else "producer_consumer" if kind in (1, 2) else "consumer"
        meters = []
        meter_no += 1
        meters.append((_mpid(meter_no), role))
        if role == "consumer" and i % 10 == 3:
            meter_no += 1
            meters.append((_mpid(meter_no), "consumer"))
        people.append((code, meters))
    return people


def _month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    start = datetime(year, month, 1, tzinfo=_TZ)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=_TZ)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _shares(pool: Decimal, count: int) -> list[Decimal]:
    """Split `pool` into `count` parts of 0.001 kWh resolution that add up exactly."""
    unit = Decimal("0.001")
    base = (pool / count).quantize(unit, rounding="ROUND_DOWN")
    rest = int((pool - base * count) / unit)
    return [base + (unit if i < rest else 0) for i in range(count)]


def _sdat_month(year: int, month: int, people, sdat_community: str = SDAT_COMMUNITY, receiver_eic: str = RECEIVER_EIC,
                tag: str = "") -> tuple[SdatDocument, SdatDocument]:
    """The E66 monthly delivery of all metering points and its E31 sums (constant values per quarter hour)."""
    start, end = _month_bounds(year, month)
    slots = int((end - start) / _QUARTER)
    consumption = [m for _c, ms in people for m, r in ms if r in ("consumer", "producer_consumer")]
    production = [m for _c, ms in people for m, r in ms if r in ("producer", "producer_consumer")]
    shares = _shares(CONSUMER_LOCAL * len(consumption), len(production))

    def series(point: str, direction: str, energy_type: str, value: Decimal, block: int, area: str = "") -> SdatSeries:
        return SdatSeries(block_id=f"B{block}", metering_point_id=point, grid_area_eic=area, direction=direction,
                          product_id=PRODUCT[energy_type], energy_type=energy_type, community_id=sdat_community,
                          community_type="CT01", interval_start=start, interval_end=end, values=(value,) * slots,
                          conditions=("",) * slots)

    e66, block = [], 0
    for mpid in consumption:
        for energy_type, value in (("total", CONSUMER_TOTAL), ("local", CONSUMER_LOCAL),
                                   ("residual", CONSUMER_TOTAL - CONSUMER_LOCAL)):
            block += 1
            e66.append(series(mpid, "consumption", energy_type, value, block))
    for mpid, share in zip(production, shares):
        for energy_type, value in (("total", share + PRODUCER_RESIDUAL), ("local", share), ("residual", PRODUCER_RESIDUAL)):
            block += 1
            e66.append(series(mpid, "production", energy_type, value, block))
    sums: dict[tuple[str, str], Decimal] = {}
    for s in e66:
        sums[(s.direction, s.energy_type)] = sums.get((s.direction, s.energy_type), Decimal(0)) + s.values[0]
    e31 = [series("", direction, energy_type, total, i, GRID_AREA_EIC)
           for i, ((direction, energy_type), total) in enumerate(sorted(sums.items()), start=1)]

    def header(doc_type: str) -> SdatHeader:
        return SdatHeader(root_element="ValidatedMeteredData_16" if doc_type == "E66" else "AggregatedMeteredData_13",
                          document_type=doc_type, document_id=f"LOAD{tag}-{doc_type}-{year}{month:02d}", status="9",
                          created_at=end + timedelta(days=6), sender_eic=SENDER_EIC,
                          sender_role="MDR" if doc_type == "E66" else "DEA", receiver_eic=receiver_eic,
                          receiver_role="CEM", business_reason="C40", report_start=start, report_end=end,
                          acknowledgement_requested=False)

    return SdatDocument(header("E66"), tuple(e66)), SdatDocument(header("E31"), tuple(e31))


def get_community_eic(db: Path, row_id: int) -> str:
    with sqlite3.connect(db) as conn:
        value = conn.execute("SELECT eic_code FROM communities WHERE id = ?", (row_id,)).fetchone()[0]
    conn.close()
    return value


def _timed(result: LoadResult, step: str, func, detail=lambda value: ""):
    begin = time.perf_counter()
    value = func()
    result.timings.append(Timing(step, time.perf_counter() - begin, detail(value)))
    return value


# ── Public interface ─────────────────────────────────────────────────────────


def build_load(out: Path, *, participants: int = 1000, months: int = 24, legs: int = 1) -> LoadResult:
    """Build the load installation in the empty directory `out` (participants split evenly over `legs`)."""
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    db = out / "shareomat.db"
    init_db(db)
    paths = {}
    for name in ("inbox", "archive", "reports", "state"):
        paths[name] = out / name
        paths[name].mkdir()
    runtime = RuntimeConfig(paths=PathConfig(**paths))
    get_state().register_db(db)
    get_state().register_runtime(runtime)
    month_list = []
    year, month = START.year, START.month
    for _ in range(months):
        month_list.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    people = _layout(participants)
    result = LoadResult(db, runtime, participants, sum(len(ms) for _c, ms in people), month_list)
    size = -(-len(people) // legs)
    for index in range(legs):
        number = index + 1
        tag = "" if legs == 1 else f"-{number}"
        receiver = RECEIVER_EIC if index == 0 else eic(f"10YCH-LOADLEG{number:02d}")
        community = Community(community_id=COMMUNITY_ID + tag, name=f"Synthetische Last-LEG{tag}",
                              address_line="Lastweg 1", postal_code="9999", city="Testdorf", eic_code=receiver,
                              vnb_confirmed_start=START)
        if index == 0:
            save_community(db, community)
            key = get_community_key(db)
        else:
            key = create_community(db, community)
        result.legs.append(LoadLeg(leg_row_id_by_key(db, key), key, people[index * size:(index + 1) * size],
                                   SDAT_COMMUNITY if index == 0 else f"100009-LOAD{number:02d}"))
    for leg in result.legs:
        with use_leg(leg.row_id):
            invoicing.save_payment_profile(db, PaymentProfile(payee="Last-LEG Konto", street="Lastweg", building="1",
                                                              postal_code="9999", city="Testdorf", iban=IBAN,
                                                              contact_email="last@example.ch"))
            invoicing.confirm_payment_profile(db, version=invoicing.get_payment_profile(db).version)

    def master_data_of(leg_people):
        with _clock(date(2024, 6, 1)):
            version = save_draft_version(db, _draft("v1", START, None, Decimal("0.20"), Decimal("0.01")))
            publish_version(db, version.id)
        for code, meters in leg_people:
            create_participant(db, Participant(code, f"Last {code}", email=f"{code.lower()}@example.ch",
                                               address_line=f"Lastweg {code[1:]}", postal_code="9999", city="Testdorf"))
            for mpid, role in meters:
                create_meter(db, Meter(mpid, code, f"Zähler {code}", role))
            assignment = assign_contract(db, code, version.id, joined_at=START)
            mark_accepted(db, assignment.id, START - timedelta(days=30), method="paper", signed_by=code,
                          recorded_by="last", paper_location=f"Ordner Last, {code}")
            mark_vnb_notified(db, assignment.id, START - timedelta(days=20))
            mark_vnb_confirmed(db, assignment.id, START - timedelta(days=10), START)

    def master_data():
        for leg in result.legs:
            with use_leg(leg.row_id):
                master_data_of(leg.people)

    _timed(result, "Stammdaten, Vertrag, Mitgliedschaften", master_data,
           lambda _v: f"{participants} Teilnehmer, {result.meters} Messpunkte, {legs} LEG")

    def sdat():
        for leg in result.legs:
            tag = "" if legs == 1 else f"-{leg.key}"
            receiver = get_community_eic(db, leg.row_id)
            for year, month in month_list:
                for document in _sdat_month(year, month, leg.people, leg.sdat_community, receiver, tag):
                    sha = hashlib.sha256(f"{document.header.document_id}".encode()).hexdigest()
                    store_document(db, sha256=sha, file_name=f"{document.header.document_id}.xml",
                                   origin="swisseldex", document=document, community_id=leg.sdat_community)

    _timed(result, "SDAT speichern", sdat, lambda _v: f"{months} Monatslieferungen E66 + E31 je LEG")
    return result


def _codes(preview) -> set[str]:
    return {item.participant_id for item in preview.line_items}


def measure(result: LoadResult, *, year: int, month: int) -> LoadResult:
    """Timings of one monthly billing per LEG (preview, save, release, documents), all previews at the same
    time (each must contain exactly its own participants), and a real backup."""
    db, runtime = result.db_path, result.runtime
    first = date(year, month, 1)
    last = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    many = len(result.legs) > 1

    def preview_of(leg):
        with use_leg(leg.row_id):
            return billing.compute_billing_preview(db, runtime, first, last)

    if many:
        def all_at_once():
            with ThreadPoolExecutor(max_workers=len(result.legs)) as pool:
                return list(pool.map(preview_of, result.legs))

        previews = _timed(result, f"Vorschau aller {len(result.legs)} LEGs gleichzeitig", all_at_once,
                          lambda ps: f"{sum(len(p.line_items) for p in ps)} Zeilen")
        for leg, preview in zip(result.legs, previews):
            if _codes(preview) != {code for code, _m in leg.people}:
                raise RuntimeError(f"data of another LEG in the preview of {leg.key}")
    for leg in result.legs:
        label = f" {leg.key}" if many else ""
        with use_leg(leg.row_id):
            preview = _timed(result, f"Monatsvorschau{label}",
                             lambda: billing.compute_billing_preview(db, runtime, first, last),
                             lambda p: f"{len(p.line_items)} Zeilen, Prüfpunkte: {len(p.availability.blocking_issues)}")
            if preview.availability.blocking_issues:
                raise RuntimeError(f"load billing not clean: {preview.availability.blocking_issues[:3]}")
            if _codes(preview) != {code for code, _m in leg.people}:
                raise RuntimeError(f"data of another LEG in the preview of {leg.key}")
            run = _timed(result, f"Entwurf speichern{label}", lambda: billing.save_draft(db, preview))
            _timed(result, f"Freigabe (mit Nachrechnung){label}",
                   lambda: billing.release_billing_run(db, run.id, runtime=runtime))
            _timed(result, f"Alle Belege erstellen{label}",
                   lambda: invoicing.issue_documents(db, run.id, render_document, today=last + timedelta(days=10)),
                   lambda d: f"{len(d)} Belege")

    def backup():
        return create_backup(db, db.parent / "backups", documents_dir=db.parent / "documents" / "beitritte")

    _timed(result, "Sicherung (ZIP mit metering.db, komprimiert, geprüft)", backup,
           lambda info: f"{info.size / 1e6:.0f} MB ZIP")
    return result


def database_sizes(db: Path) -> str:
    metering = metering_db_path(db)
    size = db.stat().st_size / 1e6
    metering_size = metering.stat().st_size / 1e6 if metering.is_file() else 0
    return f"shareomat.db {size:.0f} MB, metering.db {metering_size:.0f} MB"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--participants", type=int, default=1000)
    parser.add_argument("--months", type=int, default=24)
    parser.add_argument("--legs", type=int, default=1)
    parser.add_argument("--measure", action="store_true")
    args = parser.parse_args()
    built = build_load(args.out, participants=args.participants, months=args.months, legs=args.legs)
    if args.measure:
        y, m = built.months[-1]
        measure(built, year=y, month=m)
    print(f"Datenbank: {database_sizes(built.db_path)}, {built.participants} Teilnehmer, {built.meters} Messpunkte, "
          f"{len(built.legs)} LEG, {len(built.months)} Monate")
    for t in built.timings:
        print(f"  {t.step}: {t.seconds:.1f} s  {t.detail}")
