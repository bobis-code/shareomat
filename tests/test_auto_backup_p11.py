# -*- coding: utf-8 -*-
"""The automatic backup (ADR-0026): off until switched on, daily from the set hour, only automatic backups
beyond the number kept are deleted, never one made by hand, and only after a new one was written."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import main
from shareomat.database.audit import list_events
from shareomat.database.auto_backup import (
    AutoBackupRun,
    AutoBackupSettings,
    get_auto_backup,
    is_due,
    last_run,
    record_run,
    save_auto_backup,
)
from shareomat.database.backup import BackupError, backup_dir, create_backup, find_backup, list_backups, prune_automatic_backups
from shareomat.web.state import get_state
from tests.test_auth import _setup_admin, server  # noqa: F401  (server is a fixture)

T0 = datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)


def _local(hour: int, day: int = 1) -> datetime:
    """A moment at `hour` local time (the machine's time zone), as is_due sees it."""
    return datetime(2026, 12, day, hour, 30).astimezone().astimezone(timezone.utc)


# ── settings and the schedule ───────────────────────────────────────────────


def test_off_by_default_daily_at_two_fourteen_kept(server):
    assert get_auto_backup(server["db"]) == AutoBackupSettings(enabled=False, hour=2, keep=14)
    assert not is_due(get_auto_backup(server["db"]), None, _local(12))


def test_due_once_a_day_from_the_hour_made_up_the_same_day_failed_retried_after_an_hour():
    on = AutoBackupSettings(enabled=True, hour=2, keep=14)
    assert not is_due(on, None, _local(1))                                   # before the hour
    assert is_due(on, None, _local(2)) and is_due(on, None, _local(15))      # from the hour on, also made up
    done_today = AutoBackupRun(at=_local(2), ok=True, message="")
    assert not is_due(on, done_today, _local(23))                            # once a day
    assert is_due(on, done_today, _local(2, day=2))                          # next day
    failed = AutoBackupRun(at=_local(2), ok=False, message="voll")
    assert not is_due(on, failed, _local(2) + timedelta(minutes=30))
    assert is_due(on, failed, _local(2) + timedelta(hours=1))


def test_values_out_of_range_are_refused(server):
    for bad in (AutoBackupSettings(True, 24, 14), AutoBackupSettings(True, 2, 0), AutoBackupSettings(True, 2, 366)):
        try:
            save_auto_backup(server["db"], bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    assert get_auto_backup(server["db"]).enabled is False


# ── names and deleting ──────────────────────────────────────────────────────


def test_only_automatic_backups_beyond_the_number_are_deleted(server, tmp_path):
    target = tmp_path / "sicherungen"
    manual = [create_backup(server["db"], target, now=T0 + timedelta(minutes=i)) for i in range(2)]
    automatic = [create_backup(server["db"], target, now=T0 + timedelta(hours=1, minutes=i), automatic=True)
                 for i in range(4)]
    assert all(info.automatic and info.name.startswith("shareomat-sicherung-auto-") for info in automatic)
    assert not any(info.automatic for info in manual)
    deleted = prune_automatic_backups(target, 2)
    assert deleted == [automatic[1].name, automatic[0].name]                 # the oldest automatic ones
    left = {info.name for info in list_backups(target)}
    assert left == {m.name for m in manual} | {automatic[2].name, automatic[3].name}
    assert find_backup(target, automatic[3].name) is not None                # restorable and downloadable
    assert prune_automatic_backups(target, 0) == [automatic[2].name]         # one always stays


# ── the run ─────────────────────────────────────────────────────────────────


def _switch_on(server, keep=2):
    save_auto_backup(server["db"], AutoBackupSettings(enabled=True, hour=0, keep=keep))


def test_a_due_run_writes_deletes_beyond_the_number_and_records_it(server):
    _setup_admin(server)
    _switch_on(server, keep=2)
    folder = backup_dir(server["runtime"])
    hand = create_backup(server["db"], folder, now=_local(0, day=1))
    for day in (2, 3, 4):
        assert main._auto_backup_once(server["db"], server["runtime"], now=_local(3, day=day))
        assert not main._auto_backup_once(server["db"], server["runtime"], now=_local(4, day=day))   # once a day
    names = [info.name for info in list_backups(folder)]
    assert hand.name in names and sum(1 for n in names if "-auto-" in n) == 2
    run = last_run(server["db"])
    assert run.ok and "1 ältere gelöscht" in run.message
    actions = [e.action for e in list_events(server["db"], entity="backup")]
    assert actions.count("deleted") == 1 and actions.count("created") >= 3


def test_a_failed_run_warns_deletes_nothing_and_tries_again_an_hour_later(server, monkeypatch):
    _setup_admin(server)
    _switch_on(server, keep=1)
    folder = backup_dir(server["runtime"])
    old = create_backup(server["db"], folder, now=_local(0, day=1), automatic=True)
    get_state().clear_warnings()

    def full(*args, **kwargs):
        raise BackupError("Kein Platz auf dem Speicher.")

    with monkeypatch.context() as patch:
        patch.setattr("shareomat.backup_job.create_backup", full)
        assert main._auto_backup_once(server["db"], server["runtime"], now=_local(3, day=2))
        assert find_backup(folder, old.name) is not None                     # nothing deleted
        assert not last_run(server["db"]).ok and main.AUTO_BACKUP_FAILED_WARNING in get_state().get()["warnings"]
        assert not main._auto_backup_once(server["db"], server["runtime"], now=_local(3, day=2) + timedelta(minutes=10))
    assert main._auto_backup_once(server["db"], server["runtime"], now=_local(4, day=2))
    assert last_run(server["db"]).ok and main.AUTO_BACKUP_FAILED_WARNING not in get_state().get()["warnings"]
    assert find_backup(folder, old.name) is None                             # replaced by the new one


def test_switched_off_nothing_happens(server):
    _setup_admin(server)
    record_run(server["db"], True, "x", at=_local(2, day=1))
    assert not main._auto_backup_once(server["db"], server["runtime"], now=_local(3, day=5))
    assert list_backups(backup_dir(server["runtime"])) == []


# ── the page ────────────────────────────────────────────────────────────────


def test_switching_on_on_the_settings_page(server):
    admin = _setup_admin(server)
    html = admin.get("/settings")[2]
    assert "Automatische Sicherung" in html and "Ausgeschaltet." in html and "Messdaten sind davon nicht betroffen" in html
    csrf = admin.page_csrf("/settings")
    assert admin.post("/settings/backup/auto", {"csrf_token": csrf, "auto_backup_enabled": "on",
                                                "auto_backup_hour": "2", "auto_backup_keep": "14"})[0] == 303
    assert get_auto_backup(server["db"]) == AutoBackupSettings(enabled=True, hour=2, keep=14)
    admin.post("/settings/backup/auto", {"csrf_token": csrf, "auto_backup_hour": "2", "auto_backup_keep": "abc"})
    assert get_auto_backup(server["db"]).enabled is True                     # refused: unchanged
    assert "settings" in {e.action for e in list_events(server["db"], entity="backup")}
    create_backup(server["db"], backup_dir(server["runtime"]), automatic=True)
    assert "automatisch</span>" in admin.get("/settings")[2]
