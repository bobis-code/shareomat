# -*- coding: utf-8 -*-
"""Step P8c (concept 11.3, E3): rights per LEG. The installation admin may do everything everywhere; any other
user has a role per LEG and reaches neither other LEGs nor the pages of the whole installation."""

from __future__ import annotations

import sqlite3

import pytest

from shareomat.database.community import create_community, list_legs, save_community
from shareomat.database.participants import create_participant
from shareomat.database.sqlite import now_iso
from shareomat.leg_context import use_leg
from shareomat.models.community import Community
from shareomat.models.participant import Participant
from shareomat.security.context import Principal
from shareomat.security.passwords import hash_password
from shareomat.security.permissions import INSTALLATION_PERMISSIONS, ROLES, has_permission, visible_legs
from tests.test_auth import PASSWORD, Browser, _setup_admin, server  # noqa: F401  (server is a fixture)


def _two_legs(db):
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha"))
    create_community(db, Community(community_id="TEST-B", name="LEG Beta"))
    legs = {leg["key"]: leg["id"] for leg in list_legs(db)}
    with use_leg(legs["leg-0001"]):
        create_participant(db, Participant("P001", "Haus Alpha"))
    with use_leg(legs["leg-0002"]):
        create_participant(db, Participant("P001", "Haus Beta"))
    return legs


def _user(db, username: str, roles: dict[int, str]) -> None:
    """A user without installation admin rights, with a role in each given LEG."""
    now = now_iso()
    conn = sqlite3.connect(db)
    cur = conn.execute(
        "INSERT INTO auth_users (username, display_name, role, is_installation_admin, enabled, password_hash, "
        "password_changed_at, created_at, updated_at) VALUES (?, ?, 'leg_user', 0, 1, ?, ?, ?, ?)",
        (username, username.title(), hash_password(PASSWORD), now, now, now))
    for leg_id, role in roles.items():
        conn.execute("INSERT INTO user_leg_roles (user_id, community_id, role, created_at) VALUES (?, ?, ?, ?)",
                     (cur.lastrowid, leg_id, role, now))
    conn.commit()
    conn.close()


def _browser_for(srv, username: str) -> Browser:
    browser = Browser(srv["port"])
    status, _, _ = browser.login(username)
    assert status == 303
    return browser


def _principal(**kw) -> Principal:
    base = dict(user_id=2, username="leser", display_name="Leser", role="leg_user", session_id="s", csrf_token="c",
                auth_at=None)
    base.update(kw)
    return Principal(**base)


# ── the role model itself ─────────────────────────────────────────────────────


def test_roles_hold_only_leg_permissions():
    for name in ("leg_admin", "billing", "read_only"):
        assert not ROLES[name][1] & INSTALLATION_PERMISSIONS, name
    assert ROLES["read_only"][1] == {"view", "account.self"}
    assert "masterdata.edit" in ROLES["leg_admin"][1] and "masterdata.edit" not in ROLES["billing"][1]


def test_has_permission_depends_on_the_leg():
    reader = _principal(leg_roles={2: "read_only"})
    assert has_permission(reader, "view", 2)
    assert not has_permission(reader, "view", 1)              # another LEG
    assert not has_permission(reader, "view", None)           # a page of the whole installation
    assert not has_permission(reader, "masterdata.edit", 2)
    assert not has_permission(reader, "backup.manage", 2)
    assert has_permission(reader, "account.self", None)
    admin = _principal(role="admin", is_installation_admin=True)
    assert all(has_permission(admin, p, None) for p in INSTALLATION_PERMISSIONS)
    legs = [{"id": 1, "key": "leg-0001"}, {"id": 2, "key": "leg-0002"}]
    assert visible_legs(reader, legs) == [legs[1]] and visible_legs(admin, legs) == legs
    assert not has_permission(None, "view", 1)


# ── through the web server ────────────────────────────────────────────────────


def test_a_reader_sees_only_their_leg(server):
    db = server["db"]
    legs = _two_legs(db)
    _setup_admin(server)
    _user(db, "leser", {legs["leg-0002"]: "read_only"})
    browser = _browser_for(server, "leser")
    status, _, html = browser.get("/leg/leg-0002/participants")
    assert status == 200 and "Haus Beta" in html
    assert "/settings" not in html and "/connections" not in html      # no installation pages in the menu
    assert "LEG Alpha" not in html                                     # nor the other LEG in the selector
    assert browser.get("/leg/leg-0001/participants")[0] == 403
    for path in ("/settings", "/connections", "/legs", "/external-data"):
        assert browser.get(path)[0] == 403, path
    assert browser.get("/account")[0] == 200


def test_a_reader_cannot_write(server):
    db = server["db"]
    legs = _two_legs(db)
    _setup_admin(server)
    _user(db, "leser", {legs["leg-0002"]: "read_only"})
    browser = _browser_for(server, "leser")
    csrf = browser.page_csrf("/leg/leg-0002/participants")
    status, _, _ = browser.post("/leg/leg-0002/participants/new",
                                {"csrf_token": csrf, "participant_id": "P002", "label": "Darf nicht"})
    assert status == 403
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM participants WHERE participant_code = 'P002'").fetchone()[0] == 0
    conn.close()


def test_a_leg_admin_writes_only_in_their_leg(server):
    db = server["db"]
    legs = _two_legs(db)
    _setup_admin(server)
    _user(db, "verwalter", {legs["leg-0002"]: "leg_admin"})
    browser = _browser_for(server, "verwalter")
    csrf = browser.page_csrf("/leg/leg-0002/participants")
    assert browser.post("/leg/leg-0002/participants/new",
                        {"csrf_token": csrf, "participant_id": "P002", "label": "Neu in Beta"})[0] == 303
    assert browser.post("/leg/leg-0001/participants/new",
                        {"csrf_token": csrf, "participant_id": "P003", "label": "Fremd"})[0] == 403
    assert browser.post("/legs/new", {"csrf_token": csrf, "name": "Eigene", "community_ref": "TEST-X"})[0] == 403
    assert [leg["key"] for leg in list_legs(db)] == ["leg-0001", "leg-0002"]


@pytest.mark.parametrize("path", ["/", "/participants"])
def test_without_a_leg_in_the_address_a_user_lands_in_their_leg(server, path):
    db = server["db"]
    legs = _two_legs(db)
    _setup_admin(server)
    _user(db, "leser", {legs["leg-0002"]: "read_only"})
    browser = _browser_for(server, "leser")
    status, headers, _ = browser.get(path)
    assert status == 303 and headers["Location"] == "/leg/leg-0002" + path


def test_a_user_without_any_leg_gets_no_leg_page(server):
    db = server["db"]
    _two_legs(db)
    _setup_admin(server)
    _user(db, "niemand", {})
    browser = _browser_for(server, "niemand")
    assert browser.get("/participants")[0] == 403
    assert browser.get("/account")[0] == 200
