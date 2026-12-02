# -*- coding: utf-8 -*-
"""Data export (concept 12.7, ADR-0029): frozen values of a released billing that the delivered quarter hours must
give exactly, a free period marked as not released, one LEG only, its own right, audit log, formula protection."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import sqlite3
import time
import zipfile
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from shareomat.core.export import data as export_data
from shareomat.core.export import job as export_job
from shareomat.core.export import writers
from shareomat.core.export.data import KINDS, ExportRequest, build_plan
from shareomat.core.export.writers import Column, ExportError, safe_text, write_table
from shareomat.database import billing
from shareomat.database.audit import list_events
from shareomat.database.community import list_legs
from shareomat.database.participants import create_participant
from shareomat.models.participant import Participant
from shareomat.security.permissions import ROLES, required_permission
from tests.official_delivery import deliver
from tests.test_auth import _setup_admin, server  # noqa: F401  (server is a fixture)
from tests.test_backup import _age_password_entry
from tests.test_database_billing import M1, M2, _seed_basic_community, _whole_day, db_path, runtime  # noqa: F401
from tests.test_leg_roles_p8c import _browser_for, _two_legs, _user

DAY = date(2027, 7, 1)


@pytest.fixture(autouse=True)
def no_jobs():
    export_job._registry.jobs.clear()
    yield
    deadline = time.monotonic() + 20
    while any(j.state == "running" for j in export_job._registry.jobs.values()) and time.monotonic() < deadline:
        time.sleep(0.02)
    export_job._registry.jobs.clear()


def _release(db, runtime) -> int:
    run = billing.save_draft(db, billing.compute_billing_preview(db, runtime, DAY, DAY))
    return billing.release_billing_run(db, run.id, runtime=runtime).id


@pytest.fixture
def released(db_path, runtime):  # noqa: F811
    _seed_basic_community(db_path)
    deliver(db_path, db_path.parent, name="monat", rows=_whole_day((M1, "0.7", "export"), (M2, "0.4", "import")))
    return db_path, runtime, _release(db_path, runtime)


def _rows(table) -> list[dict]:
    return [dict(zip([c.key for c in table.columns], row)) for row in table.rows]


def _tables(db, runtime, **kw) -> dict[str, list[dict]]:
    kw.setdefault("kinds", KINDS)
    request = ExportRequest(fmt="csv", start=DAY, end=DAY, **kw)
    return {t.name: _rows(t) for t in build_plan(db, runtime, request).tables}


# ── a released billing ──────────────────────────────────────────────────────


def test_a_released_billing_gives_the_frozen_values_and_its_quarter_hours_add_up(released):
    db, runtime, run_id = released
    tables = _tables(db, runtime, run_id=run_id)
    detail = billing.get_billing_run(db, run_id)
    people = {r["participant"]: r for r in tables["teilnehmer"]}
    for item in detail.line_items:
        row = people[item.participant_id]
        assert (row["leg_received_kwh"], row["charge_chf"], row["credit_chf"], row["net_chf"], row["status"]) == (
            item.local_received_kwh, item.charge_chf, item.credit_chf, item.net_amount_chf, "released")
    assert [r["leg_rate_chf_kwh"] for r in tables["preise"]] == [Decimal("0.12")]
    quarters = tables["viertelstunden"]
    assert len(quarters) == 2 * 96 and all(r["billed"] is True and r["source_file"] for r in quarters)
    sums = defaultdict(Decimal)
    for r in quarters:
        sums[(r["metering_point"], r["direction"])] += r["leg_kwh"]
    by_meter = {r["metering_point"]: r for r in tables["messpunkte"]}
    assert sums[(M1, "production")] == by_meter[M1]["leg_supplied_kwh"] == Decimal("38.4")
    assert sums[(M2, "consumption")] == by_meter[M2]["leg_received_kwh"]
    assert {(r["metering_point"], r["day"], r["quarter_hours_used"]) for r in tables["tageswerte"]} == {
        (M1, DAY, 96), (M2, DAY, 96)}


def test_a_later_correction_does_not_show_up_in_the_export_of_the_run(released):
    db, runtime, run_id = released
    before = _tables(db, runtime, run_id=run_id)
    deliver(db, db.parent, name="korrektur", rows=_whole_day((M1, "0.7", "export"), (M2, "0.1", "import")))
    assert _tables(db, runtime, run_id=run_id) == before
    free = _tables(db, runtime)
    assert {r["status"] for rows in free.values() for r in rows} == {"not_released"}
    assert {r["leg_kwh"] for r in free["viertelstunden"] if r["metering_point"] == M2} == {Decimal("0.100")}


def test_quarter_hours_that_do_not_give_the_frozen_values_are_refused(released):
    db, runtime, run_id = released
    with closing(sqlite3.connect(db)) as conn, conn:
        for table, column in (("billing_meter_days", "mpid_snapshot"), ("billing_record_meters", "mpid_snapshot")):
            conn.execute(f"UPDATE {table} SET local_received_kwh = '38.401' WHERE {column} = ?", (M2,))
    with pytest.raises(ExportError, match="nicht genau die eingefrorenen Werte"):
        _tables(db, runtime, run_id=run_id, kinds=("quarters",))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE billing_record_meters SET local_received_kwh = '38.4' WHERE mpid_snapshot = ?", (M2,))
    with pytest.raises(ExportError, match="Tageswerte ergeben nicht"):
        _tables(db, runtime, run_id=run_id, kinds=("days",))


def test_quarter_hours_left_out_by_the_billing_are_marked_and_the_rest_still_adds_up(db_path, runtime):  # noqa: F811
    _seed_basic_community(db_path)
    rows = [r for r in _whole_day((M1, "0.7", "export"), (M2, "0.4", "import"))
            if not (r[1] == M2 and r[0] == datetime(2027, 7, 1, 10, 0, tzinfo=timezone.utc))]
    deliver(db_path, db_path.parent, name="luecke", rows=rows)
    run = billing.save_draft(db_path, billing.compute_billing_preview(db_path, runtime, DAY, DAY))
    run_id = billing.release_billing_run(db_path, run.id, runtime=runtime, override_reason="Lücke bestätigt").id
    quarters = _tables(db_path, runtime, run_id=run_id, kinds=("quarters",))["viertelstunden"]
    open_ones = [(r["metering_point"], r["start_utc"]) for r in quarters if r["billed"] is False]
    assert open_ones == [(M1, "2027-07-01T10:00:00+00:00")] and len(quarters) == 96 + 95


def test_a_draft_and_a_never_released_run_cannot_be_exported_as_a_billing(db_path, runtime):  # noqa: F811
    _seed_basic_community(db_path)
    deliver(db_path, db_path.parent, name="monat", rows=_whole_day((M1, "0.7", "export"), (M2, "0.4", "import")))
    run = billing.save_draft(db_path, billing.compute_billing_preview(db_path, runtime, DAY, DAY))
    with pytest.raises(ExportError, match="Nur freigegebene"):
        _tables(db_path, runtime, run_id=run.id)
    billing.cancel_billing_run(db_path, run.id)
    with pytest.raises(ExportError, match="Nur freigegebene"):
        _tables(db_path, runtime, run_id=run.id)


def test_a_run_from_before_the_frozen_days_refuses_days_and_quarter_hours_only(released):
    db, runtime, run_id = released
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM billing_meter_days")
    assert _tables(db, runtime, run_id=run_id, kinds=("participants", "meters"))["teilnehmer"]
    for kind in ("days", "quarters"):
        with pytest.raises(ExportError, match="vor den eingefrorenen Tageswerten"):
            _tables(db, runtime, run_id=run_id, kinds=(kind,))


# ── selection ───────────────────────────────────────────────────────────────


def test_the_selection_limits_every_table(released):
    db, runtime, run_id = released
    for kw in ({"run_id": run_id}, {}):
        tables = _tables(db, runtime, participants=frozenset({"cons_a"}), **kw)
        assert {r["participant"] for r in tables["teilnehmer"]} == {"cons_a"}
        for name in ("messpunkte", "tageswerte", "viertelstunden"):
            assert {r["metering_point"] for r in tables[name]} == {M2}, name
        tables = _tables(db, runtime, meters=frozenset({M1}), kinds=("meters", "days", "quarters"), **kw)
        assert all({r["metering_point"] for r in rows} == {M1} for rows in tables.values())


def test_a_meter_that_changed_hands_never_shows_the_other_tenants_days(released):
    db, runtime, run_id = released
    with closing(sqlite3.connect(db)) as conn, conn:      # the same metering point also under the other participant
        record = conn.execute("SELECT id FROM billing_records WHERE billing_run_id = ? AND participant_code_snapshot "
                              "= 'solar'", (run_id,)).fetchone()[0]
        conn.execute("INSERT INTO billing_record_meters (billing_record_id, mpid_snapshot, local_received_kwh, "
                     "grid_import_kwh, local_supplied_kwh, grid_export_kwh) VALUES (?, ?, '0', '0', '0', '0')", (record, M2))
    with pytest.raises(ExportError, match="wechselte"):
        _tables(db, runtime, run_id=run_id, kinds=("days",), participants=frozenset({"cons_a"}))
    days = _tables(db, runtime, run_id=run_id, kinds=("days",))["tageswerte"]
    assert {r["participant"] for r in days if r["metering_point"] == M2} == {""}


def test_requests_without_sense_are_refused(released):
    db, runtime, _ = released
    for bad in (dict(kinds=()), dict(kinds=("alles",)), dict(end=DAY - timedelta(days=1)),
                dict(end=DAY + timedelta(days=export_data.MAX_PERIOD_DAYS))):
        with pytest.raises(ExportError):
            build_plan(db, runtime, ExportRequest(**{"kinds": KINDS, "fmt": "csv", "start": DAY, "end": DAY, **bad}))


# ── files ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("text", ["=1+1", "+41", "-2", "@SUM(A1)", "\t=1", "  =1", "\r=1"])
def test_text_that_looks_like_a_formula_is_defused(text):
    assert safe_text(text).startswith("'")
    for fmt in ("csv", "xlsx"):
        target = io.BytesIO()
        write_table(target, fmt, [Column("a", "A"), Column("b", "B")], [(text, Decimal("-1.50"))], "T")
        if fmt == "csv":
            row = list(csv.reader(io.StringIO(target.getvalue().decode("utf-8"))))[1]
            assert row[0].startswith("'") and row[1] == "-1.50"             # numbers keep their sign
        else:
            cells = list(load_workbook(io.BytesIO(target.getvalue())).active.iter_rows(min_row=2))[0]
            assert cells[0].data_type == "s" and cells[0].value.startswith("'")
            assert cells[1].data_type == "n" and Decimal(str(cells[1].value)) == Decimal("-1.5")


def test_excel_keeps_long_ids_as_text_and_refuses_too_many_rows(monkeypatch):
    target = io.BytesIO()
    write_table(target, "xlsx", [Column("a", "Messpunkt")], [("0" * 33,)], "T")
    cell = load_workbook(io.BytesIO(target.getvalue())).active["A2"]
    assert (cell.value, cell.data_type) == ("0" * 33, "s")
    monkeypatch.setattr(writers, "EXCEL_MAX_ROWS", 3)
    with pytest.raises(ExportError, match="CSV technisch"):
        write_table(io.BytesIO(), "xlsx", [Column("a", "A")], [(i,) for i in range(3)], "T")


@pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")
def test_no_temporary_file_stays_behind_also_after_an_abort(monkeypatch, tmp_path):
    import gc
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    write_table(io.BytesIO(), "xlsx", [Column("a", "A")], [("x",)], "T")
    monkeypatch.setattr(writers, "EXCEL_MAX_ROWS", 3)
    with pytest.raises(ExportError):
        write_table(io.BytesIO(), "xlsx", [Column("a", "A")], [("Max Muster",)] * 3, "T")
    gc.collect()
    assert list(tmp_path.iterdir()) == []


def test_control_characters_and_non_numbers_never_reach_a_file():
    assert safe_text("a\x00b\x0bc") == "abc"
    for value in (Decimal("NaN"), Decimal("Infinity")):
        for fmt in ("csv", "xlsx"):
            with pytest.raises(ExportError):
                write_table(io.BytesIO(), fmt, [Column("a", "A")], [(value,)], "T")


# ── the page ────────────────────────────────────────────────────────────────


@pytest.fixture
def site(server):  # noqa: F811
    db, runtime = server["db"], server["runtime"]  # noqa: F811
    _seed_basic_community(db)
    deliver(db, server["tmp"], name="monat", rows=_whole_day((M1, "0.7", "export"), (M2, "0.4", "import")))
    return server, _setup_admin(server), _release(db, runtime)


def _start(browser, prefix="", **form):
    data = {"csrf_token": browser.page_csrf(prefix + "/data-export"), "file_format": "csv", "source": "period",
            "start": DAY.isoformat(), "end": DAY.isoformat(), "kind_participants": "on", "kind_quarters": "on", **form}
    return browser.post(prefix + "/data-export/start", data)


def _wait() -> export_job.ExportJob:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        jobs = list(export_job._registry.jobs.values())
        if jobs and jobs[0].state != "running":
            return jobs[0]
        time.sleep(0.02)
    raise AssertionError("export did not finish")


def test_the_zip_of_a_billing_with_manifest_hashes_and_audit(site):
    srv, admin, run_id = site
    assert f"?run={run_id}" in admin.get(f"/billing/{run_id}")[2]
    assert _start(admin, source=f"run:{run_id}")[0] == 303
    job = _wait()
    assert job.state == "done", job.message
    assert job.path.parent == srv["db"].parent / "exports"
    assert "Herunterladen" in admin.get("/data-export")[2]
    with zipfile.ZipFile(job.path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert {f["path"] for f in manifest["files"]} == {"teilnehmer.csv", "preise.csv", "viertelstunden.csv"}
        for f in manifest["files"]:
            content = archive.read(f["path"])
            assert hashlib.sha256(content).hexdigest() == f["sha256"] and len(content) == f["size"]
            assert len(list(csv.reader(io.StringIO(content.decode("utf-8"))))) == f["rows"] + 1
    assert manifest["status"] == "released" and manifest["source"]["run_id"] == run_id
    assert manifest["source"]["fingerprint"] and manifest["source"]["source_files"]
    status, headers, _ = admin.get(f"/data-export/{job.id}/download")
    assert status == 200 and headers["Content-Type"] == "application/zip" and headers["Cache-Control"] == "no-store"
    actions = [e.action for e in list_events(srv["db"], entity="export")]
    assert actions == ["downloaded", "created", "requested"]
    assert all(e.actor.startswith("user:") for e in list_events(srv["db"], entity="export"))
    admin.post(f"/data-export/{job.id}/delete", {"csrf_token": admin.page_csrf("/data-export")})
    assert not job.path.exists() and admin.get(f"/data-export/{job.id}/download")[0] == 303


def test_a_free_period_is_marked_everywhere_and_excel_opens(site):
    srv, admin, _ = site
    _start(admin, file_format="xlsx", kind_days="on", kind_meters="on")
    job = _wait()
    assert job.state == "done", job.message
    with zipfile.ZipFile(job.path) as archive:
        names = [n for n in archive.namelist() if n != "manifest.json"]
        assert len(names) == 5 and all(n.startswith("nicht-freigegeben_") and n.endswith(".xlsx") for n in names)
        sheet = load_workbook(io.BytesIO(archive.read("nicht-freigegeben_viertelstunden.xlsx"))).active
        header = [c.value for c in sheet[1]]
        assert sheet.max_row == 1 + 2 * 96 and header[-1] == "Stand" and sheet.cell(2, len(header)).value == "not_released"
        assert json.loads(archive.read("manifest.json"))["source"]["kind"] == "period"


def test_new_data_during_a_free_export_refuse_it_and_leave_no_file(site, monkeypatch):
    srv, admin, _ = site
    revisions = iter([("X", 1), ("X", 2)])
    monkeypatch.setattr(export_job, "_revision", lambda db: next(revisions))
    _start(admin)
    job = _wait()
    assert job.state == "failed" and "neue Messdaten" in job.message
    assert list((srv["db"].parent / "exports").iterdir()) == []
    assert "Kein Export erstellt" in admin.get("/data-export")[2]
    assert list_events(srv["db"], entity="export")[0].action == "failed"


def test_bad_form_values_and_a_second_export_are_refused(site):
    srv, admin, run_id = site
    for bad in ({"source": "run:999"}, {"source": "run:x"}, {"file_format": "exe"}, {"start": "gestern"},
                {"participant:../x": "on"}, {"meter:CH0": "on"}):
        _start(admin, **bad)
        assert not export_job._registry.jobs, bad
    running = export_job.ExportJob("x" * 32, 99, 99, "", "", srv["db"].parent / "x.zip", datetime.now(timezone.utc))
    export_job._registry.jobs[running.id] = running
    _start(admin)
    assert list(export_job._registry.jobs) == [running.id]
    running.state = "done"


def test_an_old_password_entry_and_a_missing_csrf_token_start_nothing(site):
    srv, admin, _ = site
    admin.post("/data-export/start", {"csrf_token": "falsch", "source": "period"})
    assert not export_job._registry.jobs
    _age_password_entry(srv)
    _start(admin)
    assert not export_job._registry.jobs and "Passwort" in admin.get("/data-export")[2]


# ── rights, LEGs, lifetime ──────────────────────────────────────────────────


def test_its_own_right_for_looking_starting_and_fetching():
    assert {required_permission(m, "data_export", s) for m in ("GET", "POST")
            for s in ([], ["start"], ["x", "download"], ["x", "delete"])} == {"data.export"}
    assert {name for name, (_, rights) in ROLES.items() if "data.export" in rights} == {"admin", "leg_admin"}


def test_only_the_own_leg_and_only_the_own_file(server):  # noqa: F811
    admin = _setup_admin(server)
    db, legs = server["db"], _two_legs(server["db"])
    _user(db, "verwalter", {legs["leg-0002"]: "leg_admin"})
    _user(db, "leser", {legs["leg-0002"]: "read_only"})
    manager, reader = _browser_for(server, "verwalter"), _browser_for(server, "leser")
    assert manager.get("/leg/leg-0002/data-export")[0] == 200
    assert manager.get("/leg/leg-0001/data-export")[0] == 403
    assert reader.get("/leg/leg-0002/data-export")[0] == 403
    assert "/data-export" not in reader.get("/leg/leg-0002/billing")[2]
    assert "/data-export" in manager.get("/leg/leg-0002/billing")[2]
    path = db.parent / "exports" / "shareomat-export-test.zip"
    path.parent.mkdir()
    path.write_bytes(b"zip")
    owner = next(u for u in _ids(db) if u[1] == "verwalter")[0]
    job = export_job.ExportJob("j" * 32, owner, legs["leg-0002"], "d", "d.zip", path, datetime.now(timezone.utc),
                               state="done", size=3)
    export_job._registry.jobs[job.id] = job
    url = f"/data-export/{job.id}/download"
    assert manager.get("/leg/leg-0002" + url)[0] == 200
    assert admin.get("/leg/leg-0002" + url)[0] == 303          # even an admin: not their file
    assert admin.get("/leg/leg-0001" + url)[0] == 303
    assert reader.get("/leg/leg-0002" + url)[0] == 403
    _user(db, "beide", {i: "leg_admin" for i in legs.values()})
    both = next(u for u in _ids(db) if u[1] == "beide")[0]
    job.user_id = both
    browser = _browser_for(server, "beide")
    assert browser.get("/leg/leg-0001" + url)[0] == 303        # the own file, but of the other LEG
    assert browser.get("/leg/leg-0002" + url)[0] == 200


def _ids(db):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute("SELECT id, username FROM auth_users").fetchall()


def test_a_run_and_a_meter_of_another_leg_are_never_exported(released):
    from shareomat.database.community import create_community
    from shareomat.leg_context import use_leg
    from shareomat.models.community import Community

    db, runtime, run_id = released
    create_community(db, Community(community_id="TEST-B", name="LEG Beta"))
    other = list_legs(db)[1]["id"]
    with use_leg(other):
        create_participant(db, Participant("P001", "Haus Beta"))
        with pytest.raises(ExportError, match="nicht gefunden"):
            _tables(db, runtime, run_id=run_id)
        with pytest.raises(ExportError, match="keinen Messpunkt"):
            _tables(db, runtime, kinds=("quarters",))
        with pytest.raises(ExportError, match="keinen Messpunkt"):
            _tables(db, runtime, kinds=("quarters",), meters=frozenset({M1}))


def test_the_addon_installs_the_same_packages():
    """ha_addon/requirements.txt is a file of its own: a package missing there only fails on Home Assistant."""
    from pathlib import Path
    repo = Path(__file__).resolve().parents[1]

    def packages(path):
        lines = (line.split("#")[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
        return {line for line in lines if line}

    assert packages(repo / "requirements.txt") == packages(repo / "ha_addon" / "requirements.txt")


def test_files_disappear_after_an_hour_and_at_the_next_start(tmp_path):
    folder = tmp_path / "exports"
    folder.mkdir()
    db = tmp_path / "shareomat.db"
    job = export_job.ExportJob("k" * 32, 1, 1, "", "", folder / ("shareomat-export-" + "k" * 32 + ".zip"),
                               datetime.now(timezone.utc) - timedelta(hours=2), state="done")
    job.path.write_bytes(b"x")
    export_job._registry.jobs[job.id] = job
    assert export_job.current_job(1, 1) is None and not job.path.exists()
    for name in ("shareomat-export-" + "a" * 32 + ".zip", "shareomat-export-" + "b" * 32 + ".zip.part", "fremd.zip"):
        (folder / name).write_bytes(b"x")
    assert export_job.cleanup_exports(db) == 2
    assert [p.name for p in folder.iterdir()] == ["fremd.zip"]             # only generated names
    assert export_job.cleanup_exports(tmp_path / "leer" / "shareomat.db") == 0
