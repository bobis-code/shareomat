# -*- coding: utf-8 -*-
"""Restore in the web UI (concept 15.3, ADR-0025): the backup is checked when requested, the next start
restores it before anything opens the database; refusals change nothing."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

import main
from shareomat.database import backup as backup_module
from shareomat.database.audit import list_events
from shareomat.database.sqlite import init_db
from shareomat.database.backup import (
    RESTORE_REQUEST_FILE,
    backup_dir,
    create_backup,
    last_restore_result,
    pending_restore,
    request_restore,
    run_requested_restore,
)
from shareomat.web.state import get_state
from tests.test_auth import PASSWORD, _setup_admin, server  # noqa: F401  (server is a fixture)


def _marker(db) -> None:
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS restore_probe (value TEXT)")
        conn.execute("DELETE FROM restore_probe")
        conn.execute("INSERT INTO restore_probe VALUES ('vorher')")


def _probe(db) -> str | None:
    with closing(sqlite3.connect(db)) as conn, conn:
        row = conn.execute("SELECT value FROM restore_probe").fetchone()
    return row[0] if row else None


def _backup(server) -> str:
    get_state().clear_warnings()                    # the web state is shared by all tests
    _marker(server["db"])
    info = create_backup(server["db"], backup_dir(server["runtime"]), now=datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc))
    with closing(sqlite3.connect(server["db"])) as conn, conn:
        conn.execute("UPDATE restore_probe SET value = 'nachher'")
    return info.name


def test_requesting_needs_the_password_every_time_and_checks_the_backup(server):
    admin = _setup_admin(server)
    name = _backup(server)
    csrf = admin.page_csrf("/settings")
    assert "Sicherung wiederherstellen" in admin.get("/settings")[2]
    admin.post("/settings/backup/restore", {"csrf_token": csrf, "name": name, "confirm_password": "falsch falsch 1"})
    assert pending_restore(server["db"]) is None                      # recent login, but no password: refused
    admin.post("/settings/backup/restore", {"csrf_token": csrf, "name": "shareomat-sicherung-x.zip",
                                            "confirm_password": PASSWORD})
    assert pending_restore(server["db"]) is None                      # unknown name: refused
    status, _, _ = admin.post("/settings/backup/restore", {"csrf_token": csrf, "name": name, "confirm_password": PASSWORD})
    assert status == 303
    pending = pending_restore(server["db"])
    assert pending["backup"] == name and pending["requested_by"] == "admin"
    html = admin.get("/settings")[2]
    assert "Wiederherstellung angefordert" in html and "Anforderung zurücknehmen" in html
    assert any(name in w for w in get_state().get()["warnings"])
    assert _probe(server["db"]) == "nachher"                          # nothing changed yet
    assert {e.action for e in list_events(server["db"], entity="backup")} >= {"restore_requested"}


def test_the_request_can_be_withdrawn(server):
    admin = _setup_admin(server)
    name = _backup(server)
    csrf = admin.page_csrf("/settings")
    admin.post("/settings/backup/restore", {"csrf_token": csrf, "name": name, "confirm_password": PASSWORD})
    assert pending_restore(server["db"]) is not None
    admin.post("/settings/backup/restore_cancel", {"csrf_token": csrf})
    assert pending_restore(server["db"]) is None
    assert not any(name in w for w in get_state().get()["warnings"])
    assert run_requested_restore(server["db"]) is None                # the next start does nothing


def test_a_broken_backup_is_refused_when_requested(server):
    admin = _setup_admin(server)
    name = _backup(server)
    path = backup_dir(server["runtime"]) / name
    path.write_bytes(path.read_bytes()[:-200])                         # damaged afterwards
    csrf = admin.page_csrf("/settings")
    admin.post("/settings/backup/restore", {"csrf_token": csrf, "name": name, "confirm_password": PASSWORD})
    assert pending_restore(server["db"]) is None


@pytest.fixture
def stopped(tmp_path):
    """An installation that is not running (as at the start): nothing holds the database open."""
    db = tmp_path / "daten" / "shareomat.db"
    db.parent.mkdir()
    init_db(db)
    _marker(db)
    info = create_backup(db, tmp_path / "sicherungen", now=datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE restore_probe SET value = 'nachher'")
    return db, info.path


def test_the_next_start_restores_before_the_database_is_opened(stopped):
    db, zip_path = stopped
    request_restore(db, zip_path, requested_by="admin")
    assert main._run_requested_restore(db) is None                     # no warning: done
    assert _probe(db) == "vorher"
    assert not (db.parent / RESTORE_REQUEST_FILE).exists()
    result = last_restore_result(db)
    assert result["ok"] and result["backup"] == zip_path.name and result["moved_aside"]
    assert _probe(Path(result["moved_aside"]) / "shareomat.db") == "nachher"   # the day's state is kept
    assert run_requested_restore(db) is None                           # only once
    assert {e.action for e in list_events(db, entity="backup")} >= {"restored"}


def test_a_file_changed_after_the_request_is_refused_at_the_start(stopped):
    db, zip_path = stopped
    request_restore(db, zip_path, requested_by="admin")
    with zip_path.open("ab") as handle:
        handle.write(b"x")
    warning = main._run_requested_restore(db)
    assert warning and "nichts geändert" in warning and "verändert" in warning
    assert _probe(db) == "nachher"                                     # unchanged
    assert not last_restore_result(db)["ok"]
    assert not (db.parent / RESTORE_REQUEST_FILE).exists()             # never repeats at every start


def test_a_database_in_use_is_moved_back_completely(stopped, monkeypatch):
    db, zip_path = stopped
    (db.parent / "documents").mkdir()
    real_replace = backup_module.os.replace

    def failing(src, dst):
        if Path(src).name == "documents" and "vor-wiederherstellung" in str(dst):
            raise PermissionError("in Gebrauch")
        return real_replace(src, dst)

    monkeypatch.setattr(backup_module.os, "replace", failing)
    with pytest.raises(backup_module.RestoreError, match="nichts geändert"):
        backup_module.restore_backup(zip_path, db)
    assert db.is_file() and _probe(db) == "nachher" and (db.parent / "documents").is_dir()
    assert not list(db.parent.glob("vor-wiederherstellung-*"))


def test_the_check_leaves_no_files_behind(server, tmp_path):
    _setup_admin(server)
    name = _backup(server)
    before = set(server["db"].parent.iterdir())
    backup_module.check_backup(backup_dir(server["runtime"]) / name, server["db"].parent)
    assert set(server["db"].parent.iterdir()) == before
