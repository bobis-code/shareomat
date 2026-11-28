# -*- coding: utf-8 -*-
"""Concept 15.1 (rest of step P6): received originals without a verified copy on the network storage are
part of every backup - the only copy of original data is never left out."""

from __future__ import annotations

import json
import zipfile
from datetime import datetime, timezone

from shareomat.core.collector.swisseldex_receiver import _empty_state, originals_without_verified_copy
from shareomat.database.backup import RESTORED_ORIGINALS_DIRNAME, create_backup, restore_backup
from shareomat.database.sqlite import init_db

NOW = datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc)


def _receiver(base, files: dict[str, bytes], verified: set[str], state_text: str | None = None):
    received = base / "received"
    received.mkdir(parents=True)
    state = _empty_state()
    for name, data in files.items():
        (received / name).write_bytes(data)
        state["files"][name] = {"stored_as": name, "sha256": name, "name": name,
                                "raw_backup": {"status": "ok"} if name in verified else {"status": "error"}}
    (received / ".incoming-abc.part").write_bytes(b"halb")
    (base / "state.json").write_text(state_text if state_text is not None else json.dumps(state), encoding="utf-8")
    return base


def test_only_originals_without_verified_copy_count(tmp_path):
    base = _receiver(tmp_path / "swisseldex", {"aa_e66.xml": b"<a/>", "bb_e31.xml": b"<b/>"}, verified={"aa_e66.xml"})
    assert [p.name for p in originals_without_verified_copy(base)] == ["bb_e31.xml"]


def test_an_untrusted_state_file_puts_every_original_in(tmp_path):
    base = _receiver(tmp_path / "swisseldex", {"aa_e66.xml": b"<a/>", "bb_e31.xml": b"<b/>"},
                     verified={"aa_e66.xml"}, state_text="{kaputt")
    assert [p.name for p in originals_without_verified_copy(base)] == ["aa_e66.xml", "bb_e31.xml"]


def test_backup_carries_them_and_the_restore_keeps_them_apart(tmp_path):
    db = tmp_path / "data" / "shareomat.db"
    init_db(db)
    base = _receiver(tmp_path / "swisseldex", {"aa_e66.xml": b"<a/>", "name mit leerzeichen.xml": b"<c/>"},
                     verified=set())
    info = create_backup(db, tmp_path / "sicherungen", now=NOW, originals=originals_without_verified_copy(base))
    with zipfile.ZipFile(info.path) as archive:
        originals = sorted(n for n in archive.namelist() if n.startswith("originals/"))
        manifest = json.loads(archive.read("manifest.json"))
    assert "originals/aa_e66.xml" in originals and len(originals) == 2
    assert [n for n in originals if n != "originals/aa_e66.xml"][0].endswith(".bin")   # odd name: by its SHA-256
    assert {f["path"] for f in manifest["files"]} >= set(originals)
    target = tmp_path / "neu" / "shareomat.db"
    result = restore_backup(info.path, target, now=NOW)
    kept = target.parent / f"{RESTORED_ORIGINALS_DIRNAME}-{NOW:%Y%m%dT%H%M%SZ}"
    assert sorted(p.read_bytes() for p in kept.iterdir()) == [b"<a/>", b"<c/>"]
    assert result.documents == 0
