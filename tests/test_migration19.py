# -*- coding: utf-8 -*-
"""The self-checking migration from schema 18 to schema 19 (ADR-0012 pt. 16, concept 15.4 / 19).

Proven with the frozen synthetic schema-18 installation only (Vorgabe M): green on the intact copy, every
value checked, a stop with the original unchanged for every built-in deviation, and the new code computes
on the migrated data what the frozen 0.6.35 code computed on the old one (reference_0635.json.gz).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import shutil
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from shareomat.config import PathConfig, RuntimeConfig
from shareomat.database import billing
from shareomat.database.billing_eligibility import EligibilityResolver
from shareomat.database.migration19 import runner
from shareomat.database.migration19.report import read_report
from shareomat.database.migration19.runner import MigrationFailed, latest_report, migrate_to_schema19
from shareomat.database.schema import SCHEMA_VERSION
from shareomat.database.sqlite import SchemaTooNewError, SchemaTooOldError, init_db
from shareomat.secret_store import ENTSOE_API_TOKEN, SecretStore, store_path

FIXTURE = Path(__file__).parent / "fixtures" / "schema18_synthetic"


def _copy_fixture(tmp_path: Path) -> Path:
    db = tmp_path / "data" / "shareomat.db"
    db.parent.mkdir(parents=True)
    with gzip.open(FIXTURE / "shareomat-schema18.db.gz", "rb") as src, db.open("wb") as dst:
        shutil.copyfileobj(src, dst)
    return db


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sql(db: Path, *statements: str) -> None:
    conn = sqlite3.connect(db)
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def _one(db: Path, sql: str, params=()):
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


@pytest.fixture
def old(tmp_path, monkeypatch) -> Path:
    db = _copy_fixture(tmp_path)
    monkeypatch.setenv("SHAREOMAT_SECRET_STORE_PATH", str(tmp_path / "data" / "secrets.json"))
    return db


@pytest.fixture
def migrated(old) -> Path:
    """Migrated as a start does it: 18 -> 19 -> 20 (the SDAT data then in metering.db)."""
    init_db(old)
    return old


# ── green ────────────────────────────────────────────────────────────────────


def test_the_intact_installation_migrates_green(old):
    report_path = migrate_to_schema19(old)
    report = read_report(report_path)
    assert report["result"] == "ok"
    assert [f["code"] for f in report["findings"] if f["severity"] == "hard"] == []
    # The one expected hint: the tariff without contract (B3) is not taken over.
    assert [f["code"] for f in report["findings"] if f["severity"] == "soft"] == ["tariff_without_contract"]
    assert _one(old, "SELECT MAX(version) FROM schema_migrations")[0] == 19
    assert _one(old, "PRAGMA integrity_check")[0] == "ok"
    backups = list(old.parent.glob("shareomat.before-schema-19-from-18-*.db"))
    assert len(backups) == 1 and _one(backups[0], "SELECT MAX(version) FROM schema_migrations")[0] == 18
    assert not Path(f"{old}-wal").exists() or Path(f"{old}-wal").stat().st_size == 0
    assert _one(old, "SELECT action FROM audit_events WHERE entity = 'system' ORDER BY id DESC LIMIT 1")[0] == "migrated"
    assert report_path.with_name("report.html").is_file()
    assert not (report_path.parent / "shareomat.db").exists()          # the work file became the database


def test_the_structure_is_schema_19(migrated):
    tables = {r for (r,) in sqlite3.connect(migrated).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for new in ("meter_assignments", "billing_run_prices", "billing_record_meters", "billing_meter_days",
                "installation_settings", "community_settings", "user_leg_roles"):
        assert new in tables
    for gone in ("tariffs", "settings", "settlement_cycle_records", "consumption_forecasts", "day_ahead_prices",
                 "price_forecasts"):
        assert gone not in tables
    assert _one(migrated, "SELECT key, community_ref != '' FROM communities") == ("leg-0001", 1)
    assert _one(migrated, "PRAGMA foreign_key_check") is None


def test_inactive_participants_and_meters_are_archived_without_assignment(migrated):
    assert _one(migrated, "SELECT archived_at IS NOT NULL FROM participants WHERE id = 11")[0] == 1
    assert _one(migrated, "SELECT archived_at IS NOT NULL FROM meters WHERE id = 12")[0] == 1
    assert _one(migrated, "SELECT COUNT(*) FROM meter_assignments WHERE meter_id = 12 OR participant_id = 11")[0] == 0
    assigned = _one(migrated, "SELECT COUNT(*) FROM meter_assignments")[0]
    assert assigned == _one(migrated, "SELECT COUNT(*) FROM meters WHERE archived_at IS NULL")[0]


def test_released_runs_and_documents_are_taken_over_field_by_field(old, migrated, tmp_path):
    before = sqlite3.connect(next(migrated.parent.glob("shareomat.before-schema-19-*.db")))
    after = sqlite3.connect(migrated)
    try:
        for column in ("number", "status", "amount_chf", "snapshot_html", "snapshot_sha256", "record_sha256",
                       "qr_payload", "cancel_record_sha256"):
            assert before.execute(f"SELECT id, {column} FROM billing_documents ORDER BY id").fetchall() == \
                after.execute(f"SELECT id, {column} FROM billing_documents ORDER BY id").fetchall()
        assert before.execute("SELECT id, participant_id, charge_chf, credit_chf FROM billing_records ORDER BY id").fetchall() \
            == after.execute("SELECT id, participant_code_snapshot, charge_chf, credit_chf FROM billing_records ORDER BY id").fetchall()
        assert after.execute("SELECT COUNT(*) FROM billing_documents WHERE billing_record_id IS NULL").fetchone()[0] == 0
        assert after.execute("SELECT DISTINCT fingerprint_version FROM billing_runs").fetchall() == [(1,)]
        # Runs over two contract versions get two price sections (B11), each with the version's price.
        assert after.execute("SELECT COUNT(*) FROM billing_run_prices WHERE billing_run_id = 3").fetchone()[0] == 2
    finally:
        before.close()
        after.close()


def test_settings_are_split_and_secrets_and_csv_settings_left_behind(old, tmp_path):
    migrate_to_schema19(old)
    assert _one(old, "SELECT COUNT(*) FROM installation_settings")[0] == 3            # raw backup
    keys = {r for (r,) in sqlite3.connect(old).execute("SELECT setting_key FROM community_settings")}
    assert "contract_representative_name" in keys and "invoice_payment_profile" in keys
    assert not keys & {"entsoe_api_token", "meter_data_source", "cron_schedule", "raw_backup_mode"}
    token = SecretStore(store_path(old)).get(ENTSOE_API_TOKEN)
    assert token                                                         # moved into the secret store
    assert token.encode() not in old.read_bytes()                        # never in the new file


def test_a_second_start_does_not_migrate_again(migrated):
    first = latest_report(migrated)
    init_db(migrated)
    assert latest_report(migrated) == first
    assert len(list(migrated.parent.glob("shareomat.before-schema-19-*.db"))) == 1


def test_the_report_holds_no_personal_data(old):
    conn = sqlite3.connect(old)
    values = set()
    for sql in ("SELECT label, email, address_line, city, participant_id FROM participants",
                "SELECT meter_id, label FROM meters", "SELECT name, community_id, eic_code FROM communities",
                "SELECT username FROM auth_users"):
        for row in conn.execute(sql):
            values |= {str(v) for v in row if v and len(str(v)) >= 4}
    conn.close()
    report_path = migrate_to_schema19(old)
    text = report_path.read_text(encoding="utf-8") + report_path.with_name("report.html").read_text(encoding="utf-8")
    assert values and not [v for v in values if v in text]


# ── old against new ──────────────────────────────────────────────────────────


@pytest.fixture
def reference() -> dict:
    with gzip.open(FIXTURE / "reference_0635.json.gz", "rb") as f:
        return json.loads(f.read().decode("utf-8"))


def _runtime(tmp_path: Path) -> RuntimeConfig:
    paths = {n: tmp_path / n for n in ("inbox", "archive", "reports", "state")}
    for p in paths.values():
        p.mkdir(exist_ok=True)
    return RuntimeConfig(paths=PathConfig(**paths))


def test_eligibility_per_day_is_the_same_as_with_0635(migrated, reference):
    """730 days: the same meters billed for the same participants, the same unconfirmed members."""
    _sql(migrated, "UPDATE memberships SET review_note = ''")
    resolver = EligibilityResolver(migrated)
    for day, expected in reference["eligibility"].items():
        got = resolver.for_day(date.fromisoformat(day))
        assert dict(sorted(got.meters.items())) == expected["meters"], day
        assert sorted(got.unconfirmed_participants) == expected["unconfirmed"], day


_SAID_BY_0635 = (
    re.compile(r"^Nicht abgerechnet: \d+ Viertelstunde\(n\)"),
    re.compile(r"^Messpunkt \S+ \(\w+\): \d+ von \d+ Viertelstunden ohne Messwert"),
    re.compile(r"^E31-Kontrolle"),
)


def _as_0635(issues: list[str]) -> list[str]:
    """The points reduced to what 0.6.35 said as well: without the days (ADR-0035), E31 lines as one point."""
    out: list[str] = []
    for issue in issues:
        for pattern in _SAID_BY_0635:
            match = pattern.match(issue)
            if match:
                issue = match.group(0)
                break
        if not out or out[-1] != issue:
            out.append(issue)
    return out


def test_every_month_bills_the_same_as_with_0635(migrated, reference, tmp_path):
    """kWh and CHF per participant, money balance, issues and sources of every month (concept 15.5).

    Expected and documented deviations: the price label of a period without any billed day; a month without a
    monthly delivery of the grid operator was a hard issue with 0.6.35 and is a soft one since 0.6.61 (ADR-0034);
    since 0.6.62 (ADR-0035) missing quarter hours name their days and the E31 check compares per day, so for
    those points only what 0.6.35 also said is compared (counts, whether an E31 point exists); since 0.6.67
    (ADR-0040) a month without any E66 value is not reported as lacking its E31 as well.
    """
    _sql(migrated, "UPDATE memberships SET review_note = ''")
    runtime = _runtime(tmp_path)
    for key, expected in reference["previews"].items():
        start, end = (date.fromisoformat(x) for x in key.split(".."))
        p = billing.compute_billing_preview(migrated, runtime, start, end)
        lines = [[i.participant_id, str(i.local_received_kwh), str(i.local_amount_chf), str(i.grid_import_kwh),
                  str(i.local_supplied_kwh), str(i.grid_export_kwh), str(i.producer_credit_chf), str(i.charge_chf),
                  str(i.credit_chf), str(i.net_amount_chf)] for i in p.line_items]
        assert lines == expected["lines"], key
        assert [str(p.money.consumers), str(p.money.producers), str(p.money.admin_fee), str(p.money.rounding)] \
            == expected["money"], key
        expected_hard = [i for i in expected["hard"] if "liegt noch keine Monatslieferung" not in i]
        assert p.availability.hard_issues == expected_hard, key
        soft = [i for i in p.availability.blocking_issues if i not in p.availability.hard_issues]
        now_soft = [i for i in soft if "liegt kein Monatsversand (E31)" in i]
        assert len(now_soft) == len(expected["hard"]) - len(expected_hard), key
        expected_soft = [i for i in expected["soft"] if lines or not i.startswith("Keine E31-Summen")]
        assert _as_0635([i for i in soft if i not in now_soft]) == _as_0635(expected_soft), key
        assert sorted(s.sha256 for s in p.availability.sources) == expected["sources"], key
        if lines:
            assert p.price_label == expected["tariff_name"], key


def test_the_new_frozen_results_add_up_to_the_lines(migrated, tmp_path):
    """Per metering point and per day (E7) the values add up exactly to what the participant is billed."""
    _sql(migrated, "UPDATE memberships SET review_note = ''")
    p = billing.compute_billing_preview(migrated, _runtime(tmp_path), date(2026, 10, 1), date(2026, 10, 31))
    assert p.line_items and p.meter_days
    for item in p.line_items:
        received = sum((m.local_received_kwh for m in item.meters), 0)
        assert billing._round4(float(received)) == item.local_received_kwh
    by_meter = {}
    for d in p.meter_days:
        by_meter[d.meter_id] = by_meter.get(d.meter_id, 0) + d.local_received_kwh
        assert d.slot_count in (92, 96, 100) and d.billed_slot_count <= d.slot_count
    for item in p.line_items:
        for m in item.meters:
            assert by_meter.get(m.meter_id, 0) == m.local_received_kwh
    assert [(s.valid_from, s.valid_until) for s in p.prices] == [(date(2026, 10, 1), date(2026, 10, 31))]


# ── stop on every built-in deviation, original unchanged ─────────────────────


def _assert_stops(db: Path, code: str) -> dict:
    before = _sha(db)
    with pytest.raises(MigrationFailed) as info:
        migrate_to_schema19(db)
    report = read_report(info.value.report_path)
    assert report["result"] == "failed"
    assert code in [f["code"] for f in report["findings"] if f["severity"] == "hard"], report["findings"]
    assert _sha(db) == before                                              # original untouched
    assert not list(db.parent.glob("shareomat.before-schema-19-*.db"))      # no extra copy of personal data
    assert not (info.value.report_path.parent / "shareomat.db").exists()
    return report


@pytest.mark.parametrize("statements, code", [
    (["UPDATE tariffs SET local_rate_chf_kwh = '0.99' WHERE id = 2"], "tariff_price_differs"),
    (["UPDATE tariffs SET valid_until = '2026-03-31' WHERE id = 2"], "tariff_validity_differs"),
    (["UPDATE tariffs SET valid_from = '2026-03-15' WHERE id = 1"], "run_price_differs"),
    (["UPDATE billing_documents SET participant_id = 'unbekannt' WHERE id = 1"], "document_without_record"),
    (["INSERT INTO communities (community_id, name, created_at, updated_at) VALUES ('X2', 'Zweite', 'x', 'x')"],
     "several_legs"),
    (["PRAGMA foreign_keys = OFF",
      "INSERT INTO participant_contract (participant_id, membership_id, contract_version_id, created_at) "
      "VALUES (1, 999, 1, 'x')"], "old_foreign_keys"),
    (["UPDATE participant_contract SET participant_id = 2 WHERE id = (SELECT MIN(pc.id) FROM participant_contract pc "
      "JOIN memberships m ON m.id = pc.membership_id WHERE m.participant_id != 2)"], "contract_participant_mismatch"),
])
def test_a_deviation_in_the_old_data_stops_the_migration(old, statements, code):
    _sql(old, *statements)
    _assert_stops(old, code)


def test_a_wrong_copy_is_found_by_the_independent_check(old, monkeypatch):
    """verify.py derives every value again: a copy that changes one value of a document is caught."""
    real_build = runner.build_schema19

    def tampered(new_path, old_path, now):
        real_build(new_path, old_path, now)
        _sql(new_path, "UPDATE billing_documents SET snapshot_sha256 = 'x' WHERE id = 1",
             "UPDATE meter_readings SET value_kwh = value_kwh + 1 WHERE id = 1")

    monkeypatch.setattr(runner, "build_schema19", tampered)
    report = _assert_stops(old, "value_differs")
    tables = {f["table"] for f in report["findings"] if f["code"] == "value_differs"}
    assert {"billing_documents", "meter_readings"} <= tables


def test_a_missing_row_in_the_copy_is_found(old, monkeypatch):
    real_build = runner.build_schema19

    def dropping(new_path, old_path, now):
        real_build(new_path, old_path, now)
        _sql(new_path, "DELETE FROM document_payments WHERE id = (SELECT MAX(id) FROM document_payments)")

    monkeypatch.setattr(runner, "build_schema19", dropping)
    _assert_stops(old, "row_missing")


def test_a_failed_migration_retries_on_the_next_start(old):
    _sql(old, "UPDATE tariffs SET local_rate_chf_kwh = '0.99' WHERE id = 2")
    with pytest.raises(MigrationFailed):
        init_db(old)
    _sql(old, "UPDATE tariffs SET local_rate_chf_kwh = '0.20' WHERE id = 2")
    init_db(old)
    assert _one(old, "SELECT MAX(version) FROM schema_migrations")[0] == SCHEMA_VERSION


# ── other schemas ────────────────────────────────────────────────────────────


def test_older_and_newer_schemas_are_refused_unchanged(old):
    _sql(old, "DELETE FROM schema_migrations", "INSERT INTO schema_migrations VALUES (17, 'x')")
    before = _sha(old)
    with pytest.raises(SchemaTooOldError, match="0.6.35"):
        init_db(old)
    assert _sha(old) == before
    _sql(old, "DELETE FROM schema_migrations", "INSERT INTO schema_migrations VALUES (99, 'x')")
    with pytest.raises(SchemaTooNewError):
        init_db(old)


def test_a_new_installation_starts_on_schema_19(tmp_path):
    db = tmp_path / "fresh.db"
    init_db(db)
    assert _one(db, "SELECT MAX(version) FROM schema_migrations")[0] == SCHEMA_VERSION
    assert not (tmp_path / "migration").exists()


# ── maintenance mode ─────────────────────────────────────────────────────────


def test_a_failed_migration_starts_maintenance_mode_with_the_report(old):
    import main as app
    from shareomat.web.maintenance import render_maintenance

    _sql(old, "UPDATE tariffs SET local_rate_chf_kwh = '0.99' WHERE id = 2")
    info = app._open_database(old)
    assert info is not None and "tariff_price_differs" in [f["code"] for f in info.findings]
    page = render_maintenance(info)
    assert "Wartungsmodus" in page and "tariff_price_differs" in page and "unverändert" in page
    conn = sqlite3.connect(old)
    labels = [r[0] for r in conn.execute("SELECT label FROM participants")]
    conn.close()
    assert not [label for label in labels if label in page]


def test_an_old_schema_starts_maintenance_mode(old):
    import main as app

    _sql(old, "DELETE FROM schema_migrations", "INSERT INTO schema_migrations VALUES (17, 'x')")
    info = app._open_database(old)
    assert info is not None and "0.6.35" in info.message


def test_every_address_answers_with_the_maintenance_page(monkeypatch):
    from types import SimpleNamespace

    from shareomat.web.maintenance import MaintenanceInfo
    from shareomat.web.server import _Handler
    from shareomat.web.state import WebState
    import shareomat.web.state as web_state

    state = WebState()
    state.enter_maintenance(MaintenanceInfo(title="Wartungsmodus: Test", message="Daten unverändert."))
    monkeypatch.setattr(web_state, "_state", state)
    sent = []
    for method, path in (("GET", "/participants"), ("POST", "/billing/1/release"), ("GET", "/login")):
        handler = SimpleNamespace(path=path, headers={}, _ingress_path=lambda: "")
        handler._send_html = lambda html, status=200: sent.append((status, html))
        handler._serve_maintenance = lambda h=handler: _Handler._serve_maintenance(h)
        (_Handler._do_get if method == "GET" else _Handler._do_post)(handler)
    assert [s for s, _ in sent] == [503, 503, 503] and all("Wartungsmodus: Test" in h for _, h in sent)
