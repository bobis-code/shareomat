# -*- coding: utf-8 -*-
"""Step P8d (E4, ADR-0017): one Swisseldex account per LEG. The original LEG keeps the add-on options, its
receive folder, its raw backup folder and the secret swisseldex.password; every further LEG has its own."""

from __future__ import annotations

import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

import main as app
from shareomat.config import PathConfig, RuntimeConfig, SwisseldexConfig
from shareomat.core.collector.raw_backup import RawBackupError, RawBackupGuard
from shareomat.database.backup import create_backup, _allowed_entry
from shareomat.database.community import create_community, list_legs, original_leg_row_id, save_community
from shareomat.database.connection_settings import (
    effective_runtime,
    secret_key,
    section_from_options,
    stored_section,
    swisseldex_of_current_leg,
)
from shareomat.database.settings import get_swisseldex_schedule
from shareomat.database.sqlite import init_db
from shareomat.leg_context import use_leg
from shareomat.models.community import Community
from shareomat.secret_store import SWISSELDEX_PASSWORD, SecretStore, SecretStoreError, is_known_secret, store_path
from shareomat.web.pages import connections, external_data
from shareomat.web.rendering import RequestContext
from shareomat.web.state import get_state

SECRET_B = "TEST-SX-BETA-91c2"


@pytest.fixture
def legs(tmp_path):
    db = tmp_path / "data" / "shareomat.db"
    init_db(db)
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha"))
    create_community(db, Community(community_id="TEST-B", name="LEG Beta"))
    runtime = RuntimeConfig(paths=PathConfig(inbox=tmp_path / "i", archive=tmp_path / "a", reports=tmp_path / "r",
                                             state=tmp_path / "state", backups=tmp_path / "sicherungen"))
    runtime.paths.state.mkdir(parents=True)
    get_state().register_db(db)
    get_state().register_runtime(runtime)
    get_state().register_swisseldex(None)
    ids = {leg["key"]: leg["id"] for leg in list_legs(db)}
    yield db, runtime, ids["leg-0001"], ids["leg-0002"]
    for receiver in get_state().swisseldex_receivers().values():
        if hasattr(receiver, "stop"):
            receiver.stop(timeout=2)
    get_state().register_swisseldex(None)


def _post(*segments, **form):
    return connections.handle_post(RequestContext(method="POST", ingress_path="", segments=list(segments), form=form))


def test_a_further_leg_has_its_own_secret_key():
    assert is_known_secret(SWISSELDEX_PASSWORD) and is_known_secret("swisseldex.password.leg-0002")
    assert not is_known_secret("swisseldex.password.leg-02") and not is_known_secret("swisseldex.password.x")


def test_the_unknown_key_is_still_refused(tmp_path):
    with pytest.raises(SecretStoreError):
        SecretStore(tmp_path / "secrets.json").set("swisseldex.password.andere", "x")


def test_the_connections_page_sets_swisseldex_per_leg(legs):
    db, runtime, alpha, beta = legs
    html = connections.handle_get(RequestContext(method="GET", ingress_path=""))
    assert "LEG Alpha (leg-0001)" in html and "LEG Beta (leg-0002)" in html
    assert 'name="leg" value="leg-0002"' in html
    _post("swisseldex", leg="leg-0002", enabled="on", host="datahub.example.ch", port="21", username="beta-user")
    _post("swisseldex", "secret", leg="leg-0002", secret=SECRET_B)
    with use_leg(beta):
        assert stored_section(db, "swisseldex")["username"] == "beta-user"
        assert secret_key(db, "swisseldex") == "swisseldex.password.leg-0002"
        account = swisseldex_of_current_leg(db, runtime)
        assert account.enabled and account.username == "beta-user" and account.password == SECRET_B
    with use_leg(alpha):
        assert stored_section(db, "swisseldex") is None
        assert secret_key(db, "swisseldex") == SWISSELDEX_PASSWORD
    assert SecretStore(store_path(db)).get(SWISSELDEX_PASSWORD) == ""
    assert effective_runtime(db, runtime).swisseldex.username == ""      # the original LEG is untouched
    with use_leg(beta):                                                   # also when asked inside another LEG
        assert effective_runtime(db, runtime).swisseldex.username == ""


def test_the_add_on_options_belong_only_to_the_original_leg(legs):
    db, runtime, alpha, beta = legs
    runtime = replace(runtime, swisseldex=SwisseldexConfig(enabled=True, username="addon"),
                      provided_sections=frozenset({"swisseldex"}))
    with use_leg(alpha):
        assert section_from_options(runtime, "swisseldex", db)
    with use_leg(beta):
        assert not section_from_options(runtime, "swisseldex", db)
        assert swisseldex_of_current_leg(db, runtime).enabled is False      # nothing set for Beta
    assert original_leg_row_id(db) == alpha


def test_an_unknown_leg_in_the_form_is_refused(legs):
    from shareomat.web.rendering import FormError
    with pytest.raises(FormError, match="gibt es nicht"):
        _post("swisseldex", leg="leg-0099", enabled="", host="h", port="21", username="")


def test_each_further_leg_gets_its_own_receiver_folder_and_leg(legs):
    db, runtime, alpha, beta = legs
    _post("swisseldex", leg="leg-0002", enabled="on", host="datahub.example.ch", port="21", username="beta-user")
    receivers = app._setup_further_swisseldex(runtime, db)
    assert list(receivers) == [beta]
    receiver = receivers[beta]
    try:
        assert receiver._base_dir == runtime.paths.state / "swisseldex-leg-0002"
        assert receiver._raw_backup.describe()["subdir"].endswith("/leg-0002")     # its own raw backup folder
        get_state().register_swisseldex(receiver, beta)
        with use_leg(beta):
            assert get_state().swisseldex is receiver
        with use_leg(alpha):
            assert get_state().swisseldex is None                       # the original LEG has none running
    finally:
        receiver.stop(timeout=2)


def test_the_importer_of_a_receiver_works_in_its_leg(legs, monkeypatch):
    db, runtime, alpha, beta = legs
    seen = []
    from shareomat.database.community import current_community_row_id
    from shareomat.database.sqlite import connect

    def fake_import(db_path, files, origin):
        with connect(db_path) as conn:
            seen.append(current_community_row_id(conn))
        return []

    monkeypatch.setattr("shareomat.core.collector.sdat_import.import_pending", fake_import)
    app._swisseldex_importer(db, runtime, beta)([], True)
    app._swisseldex_importer(db, runtime)([], True)
    assert seen == [beta, alpha]


def test_the_raw_backup_of_a_further_leg_goes_into_its_own_subfolder():
    guard = RawBackupGuard(lambda: ("required", "nas", "swisseldex/original"), leg_folder="leg-0002")
    assert guard.describe()["subdir"] == "swisseldex/original/leg-0002"
    assert RawBackupGuard(lambda: ("required", "nas", "x")).describe()["subdir"] == "x"
    with pytest.raises(RawBackupError):
        RawBackupGuard(lambda: ("required", "nas", "x"), leg_folder="../y")


def test_originals_of_a_further_leg_are_kept_apart_in_the_backup(legs, tmp_path):
    db, runtime, alpha, beta = legs
    own = tmp_path / "state" / "swisseldex" / "received"
    other = tmp_path / "state" / "swisseldex-leg-0002" / "received"
    for folder in (own, other):
        folder.mkdir(parents=True)
        (folder / "gleich.xml").write_bytes(folder.parent.name.encode())
    from shareomat.web.pages.settings import _originals
    originals = _originals(RequestContext(method="GET", ingress_path=""))
    assert (other / "gleich.xml", "leg-0002") in originals and own / "gleich.xml" in originals
    info = create_backup(db, tmp_path / "sicherungen", originals=originals)
    with zipfile.ZipFile(info.path) as archive:
        names = set(archive.namelist())
    assert {"originals/gleich.xml", "originals/leg-0002/gleich.xml"} <= names
    assert _allowed_entry("originals/leg-0002/gleich.xml")
    assert not _allowed_entry("originals/andere/gleich.xml") and not _allowed_entry("originals/leg-0002/../x")


def test_the_external_data_page_shows_and_saves_the_chosen_legs_block(legs):
    db, runtime, alpha, beta = legs
    html = external_data.handle_get(RequestContext(method="GET", ingress_path="", query={"sx_leg": "leg-0002"}))
    assert "Ein Swisseldex-Konto je LEG" in html and "<strong>LEG Beta (leg-0002)</strong>" in html

    class Receiver:
        configured = True

        def schedule(self):
            return (False, 6)

        def set_schedule(self, auto_sync, interval_hours):
            self.applied = (auto_sync, interval_hours)

    receiver = Receiver()
    get_state().register_swisseldex(receiver, beta)
    external_data.handle_post(RequestContext(method="POST", ingress_path="", segments=["swisseldex_schedule"],
                                             form={"sx_leg": "leg-0002", "auto_sync": "1", "interval_hours": "12"}))
    with use_leg(beta):
        assert get_swisseldex_schedule(db, False, 6).interval_hours == 12
    with use_leg(alpha):
        assert get_swisseldex_schedule(db, False, 6).interval_hours == 6
