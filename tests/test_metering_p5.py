# -*- coding: utf-8 -*-
"""Step P5 (ADR-0012 pt. 4 and 7): the SDAT data in metering.db, the migration 19 -> 20, the revision
counters of the billing release, the cross-file reference check, the backup of both files and the folder
import."""

from __future__ import annotations

import gzip
import hashlib
import shutil
import sqlite3
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

import shareomat.database.migration20 as migration20
from shareomat.database import billing
from shareomat.database.backup import BackupError, RestoreError, create_backup, restore_backup
from shareomat.database.metering import METERING_FILENAME, metering_db_path, missing_released_sources
from shareomat.database.migration19.runner import MigrationFailed, migrate_to_schema19
from shareomat.database.schema import SCHEMA_VERSION
from shareomat.database.sdat_store import load_official_values
from shareomat.database.sqlite import init_db
from shareomat.import_sdat import import_folder
from tests.sdat_fixtures import build
from tests.test_billing_atomicity import case, case_rows  # noqa: F401  (case is a fixture)
from tests.test_sdat_import_and_billing import MONTH_START, START, _official_day, leg  # noqa: F401

FIXTURE = Path(__file__).parent / "fixtures" / "schema18_synthetic"


def _fixture(tmp_path: Path) -> Path:
    db = tmp_path / "data" / "shareomat.db"
    db.parent.mkdir(parents=True)
    with gzip.open(FIXTURE / "shareomat-schema18.db.gz", "rb") as src, db.open("wb") as dst:
        shutil.copyfileobj(src, dst)
    return db


def _count(path: Path, sql: str) -> int:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


def _tables(path: Path) -> set[str]:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


@pytest.fixture
def schema19(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("SHAREOMAT_SECRET_STORE_PATH", str(tmp_path / "data" / "secrets.json"))
    db = _fixture(tmp_path)
    migrate_to_schema19(db)
    return db


# ── migration 19 -> 20 ───────────────────────────────────────────────────────


def test_the_sdat_data_move_into_metering_db_row_for_row(schema19):
    documents = _count(schema19, "SELECT COUNT(*) FROM sdat_documents")
    series = _count(schema19, "SELECT COUNT(*) FROM sdat_series")
    digest = _count(schema19, "SELECT group_concat(observations, '|') FROM (SELECT observations FROM sdat_series "
                              "ORDER BY id)")
    init_db(schema19)
    metering = metering_db_path(schema19)
    assert metering.name == METERING_FILENAME
    assert _count(schema19, "SELECT MAX(version) FROM schema_migrations") == SCHEMA_VERSION == 20
    assert not {"sdat_documents", "sdat_series"} & _tables(schema19)
    assert _count(metering, "SELECT COUNT(*) FROM sdat_documents") == documents > 0
    assert _count(metering, "SELECT COUNT(*) FROM sdat_series") == series > 0
    assert _count(metering, "SELECT group_concat(observations, '|') FROM (SELECT observations FROM sdat_series "
                            "ORDER BY id)") == digest
    assert list(schema19.parent.glob("shareomat.before-schema-20-from-19-*.db"))
    assert list((schema19.parent / "migration").glob("*-schema20/report.json"))
    assert missing_released_sources(schema19) == []


def test_a_deviation_stops_the_move_and_leaves_shareomat_db_unchanged(schema19, monkeypatch):
    before = hashlib.sha256(schema19.read_bytes()).hexdigest()
    real_build = migration20._build_metering

    def dropping(new_path, old_path):
        real_build(new_path, old_path)
        conn = sqlite3.connect(new_path)
        conn.execute("DELETE FROM sdat_series WHERE id = (SELECT MAX(id) FROM sdat_series)")
        conn.commit()
        conn.close()

    monkeypatch.setattr(migration20, "_build_metering", dropping)
    with pytest.raises(MigrationFailed):
        init_db(schema19)
    assert hashlib.sha256(schema19.read_bytes()).hexdigest() == before
    assert not metering_db_path(schema19).exists()
    assert not list(schema19.parent.glob("shareomat.before-schema-20-*.db"))


def test_a_leftover_metering_db_of_a_broken_start_is_moved_aside(schema19):
    metering_db_path(schema19).write_bytes(b"halb geschrieben")
    init_db(schema19)
    assert list(schema19.parent.glob("metering.db.leftover-*"))
    assert _count(metering_db_path(schema19), "SELECT COUNT(*) FROM sdat_documents") > 0


# ── revision counters (B18) ──────────────────────────────────────────────────


def test_only_billing_relevant_changes_raise_the_data_revision(tmp_path):
    db = tmp_path / "shareomat.db"
    init_db(db)
    conn = sqlite3.connect(db)
    revision = lambda: conn.execute("SELECT data_revision FROM communities WHERE id = 1").fetchone()[0]  # noqa: E731
    conn.execute("INSERT INTO communities (id, key, display_name, name, created_at, updated_at) "
                 "VALUES (1, 'leg-0001', 'A', 'A', 'x', 'x')")
    conn.execute("INSERT INTO communities (id, key, display_name, name, created_at, updated_at) "
                 "VALUES (2, 'leg-0002', 'B', 'B', 'x', 'x')")
    start = revision()
    conn.execute("INSERT INTO participants (community_id, participant_code, label, participant_type, created_at, "
                 "updated_at) VALUES (1, 'p1', 'P1', '', 'x', 'x')")
    assert revision() == start + 1
    conn.execute("INSERT INTO participants (community_id, participant_code, label, participant_type, created_at, "
                 "updated_at) VALUES (2, 'p1', 'P1', '', 'x', 'x')")                       # another LEG
    conn.execute("INSERT INTO auth_users (username, password_hash, password_changed_at, created_at, updated_at) "
                 "VALUES ('u', 'h', 'x', 'x', 'x')")
    conn.execute("INSERT INTO auth_sessions (token_hash, user_id, csrf_token, created_at, last_seen_at, expires_at, "
                 "auth_at) VALUES ('t', 1, 'c', 'x', 'x', 'x', 'x')")                        # a login
    conn.execute("INSERT INTO audit_events (occurred_at, entity, entity_id, action) VALUES ('x', 'e', '1', 'a')")
    assert revision() == start + 1
    conn.execute("UPDATE communities SET vnb_confirmed_start = '2026-11-01' WHERE id = 1")
    assert revision() == start + 2
    conn.close()


def _release_with_write_during_recomputation(case, monkeypatch, statement: str):
    db, runtime, run_id, _ = case
    real = billing.compute_billing_preview

    def computing(*args, **kwargs):
        preview = real(*args, **kwargs)
        conn = sqlite3.connect(db)
        conn.execute(statement)
        conn.commit()
        conn.close()
        return preview

    monkeypatch.setattr(billing, "compute_billing_preview", computing)
    return lambda: billing.release_billing_run(db, run_id, runtime=runtime)


def test_a_login_during_the_release_no_longer_aborts_it(case, monkeypatch):
    release = _release_with_write_during_recomputation(
        case, monkeypatch, "INSERT INTO auth_attempts (attempted_at, username, success) VALUES ('x', 'u', 1)")
    assert release().status == "released"


def test_a_billing_relevant_change_during_the_release_still_aborts_it(case, monkeypatch):
    release = _release_with_write_during_recomputation(
        case, monkeypatch, "UPDATE participants SET label = label || '!'")
    with pytest.raises(billing.BillingWorkflowError, match="Datenbank.*geändert"):
        release()


# ── reference check, backup, restore ─────────────────────────────────────────


def test_backup_holds_both_files_and_restores_them(schema19, tmp_path):
    init_db(schema19)
    info = create_backup(schema19, tmp_path / "sicherungen")
    with zipfile.ZipFile(info.path) as archive:
        assert {"shareomat.db", "metering.db"} <= set(archive.namelist())
    target = tmp_path / "neu" / "shareomat.db"
    restore_backup(info.path, target)
    assert _count(metering_db_path(target), "SELECT COUNT(*) FROM sdat_documents") == \
        _count(metering_db_path(schema19), "SELECT COUNT(*) FROM sdat_documents")
    assert missing_released_sources(target) == []


def test_a_missing_source_stops_the_backup_and_warns_at_startup(schema19, tmp_path):
    import main as app

    init_db(schema19)
    conn = sqlite3.connect(metering_db_path(schema19))
    conn.execute("DELETE FROM sdat_series WHERE document_ref = (SELECT MIN(d.id) FROM sdat_documents d)")
    conn.execute("DELETE FROM sdat_documents WHERE id = (SELECT MIN(id) FROM sdat_documents)")
    conn.commit()
    conn.close()
    if not missing_released_sources(schema19):
        pytest.skip("the first delivery of the fixture is not a source of a released run")
    with pytest.raises(BackupError, match="fehlen in metering.db"):
        create_backup(schema19, tmp_path / "sicherungen")
    assert "fehlen in den Messdaten" in app._reference_warning(schema19)


def test_a_schema_20_backup_without_metering_is_refused(schema19, tmp_path):
    init_db(schema19)
    info = create_backup(schema19, tmp_path / "sicherungen")
    broken = tmp_path / "ohne-messdaten.zip"
    with zipfile.ZipFile(info.path) as src, zipfile.ZipFile(broken, "w") as dst:
        import json
        manifest = json.loads(src.read("manifest.json"))
        manifest["files"] = [f for f in manifest["files"] if f["path"] != "metering.db"]
        for name in src.namelist():
            if name not in ("metering.db", "manifest.json"):
                dst.writestr(name, src.read(name))
        dst.writestr("manifest.json", json.dumps(manifest))
    with pytest.raises(RestoreError, match="metering.db"):
        restore_backup(broken, tmp_path / "ziel" / "shareomat.db")


# ── folder import and read once ──────────────────────────────────────────────


def test_folder_import_reads_new_files_once(leg, tmp_path):
    db, _, _ = leg
    folder = tmp_path / "rohdaten" / "2026" / "12"
    folder.mkdir(parents=True)
    (folder / "monat.xml").write_bytes(build(_official_day()))
    (folder / "notiz.txt").write_text("keine SDAT-Datei", encoding="utf-8")
    assert import_folder(db, tmp_path / "rohdaten") == (1, 0, 0)
    assert import_folder(db, tmp_path / "rohdaten") == (0, 1, 0)        # already there: nothing twice
    assert (folder / "monat.xml").is_file()                              # only read


def test_one_computation_decodes_every_series_once(leg, tmp_path):
    db, _, _ = leg
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "monat.xml").write_bytes(build(_official_day()))
    import_folder(db, folder)
    end = datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc)
    decoded: dict = {}
    first = load_official_values(db, MONTH_START, end, decoded=decoded)
    assert decoded and first.values
    cached = dict(decoded)
    second = load_official_values(db, MONTH_START, end, decoded=decoded)
    assert second.values == first.values and decoded == cached
    assert load_official_values(db, MONTH_START, end).values == first.values
