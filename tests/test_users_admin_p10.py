# -*- coding: utf-8 -*-
"""User administration (ADR-0020): the installation admin creates accounts with a start password, gives a role
per LEG, locks, unlocks and resets; a start password allows only "Mein Konto" until the user set their own."""

from __future__ import annotations

import re
import sqlite3

import pytest

from shareomat.database.auth import AuthError, get_user, list_users, set_enabled, set_installation_admin
from shareomat.database.community import create_community, list_legs, save_community
from shareomat.database.sqlite import init_db
from shareomat.models.community import Community
from shareomat.security.permissions import required_permission
from tests.test_auth import PASSWORD, Browser, _setup_admin, server  # noqa: F401  (server is a fixture)

START = "Start-Kennwort-2026-Test"
OWN = "Eigenes-Kennwort-2026-Test"


def _legs(db):
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha"))
    create_community(db, Community(community_id="TEST-B", name="LEG Beta"))
    return {leg["key"]: leg["id"] for leg in list_legs(db)}


def _create(admin: Browser, db, username="leser", admin_flag=False):
    csrf = admin.page_csrf("/users")
    form = {"csrf_token": csrf, "username": username, "display_name": "Test Leser", "password": START,
            "password_repeat": START}
    if admin_flag:
        form["installation_admin"] = "on"
    status, _, _ = admin.post("/users/new", form)
    assert status == 303
    return next(u for u in list_users(db) if u.username == username)


def _login(srv, username, password) -> Browser:
    browser = Browser(srv["port"])
    status, _, _ = browser.login(username, password)
    assert status == 303
    return browser


def test_a_start_password_allows_only_my_account_until_changed(server):
    db = server["db"]
    _legs(db)
    admin = _setup_admin(server)
    user = _create(admin, db)
    assert user.password_change_required and not user.is_installation_admin and user.role == "user"
    browser = _login(server, "leser", START)
    status, headers, _ = browser.get("/participants")
    assert status == 303 and headers["Location"] == "/account"
    status, _, html = browser.get("/account")
    assert status == 200 and "Startpasswort" in html
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    assert browser.post("/account/password", {"csrf_token": csrf, "current_password": START, "new_password": OWN,
                                              "new_password_repeat": OWN})[0] == 303
    assert not get_user(db, user.id).password_change_required
    assert browser.get("/participants")[0] == 403            # no role in any LEG yet


def test_roles_per_leg_and_read_only_without_forms(server):
    db = server["db"]
    legs = _legs(db)
    admin = _setup_admin(server)
    user = _create(admin, db)
    csrf = admin.page_csrf("/users")
    assert admin.post(f"/users/{user.id}/roles", {"csrf_token": csrf, "role_leg-0001": "",
                                                  "role_leg-0002": "read_only"})[0] == 303
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT community_id, role FROM user_leg_roles WHERE user_id = ?",
                        (user.id,)).fetchall() == [(legs["leg-0002"], "read_only")]
    conn.execute("UPDATE auth_users SET password_change_required = 0 WHERE id = ?", (user.id,))
    conn.commit()
    conn.close()
    browser = _login(server, "leser", START)
    status, _, html = browser.get("/leg/leg-0002/participants")
    assert status == 200 and 'class="readonly-leg"' in html and "Nur lesen" in html
    assert browser.get("/leg/leg-0001/participants")[0] == 403
    assert browser.get("/users")[0] == 403


def test_locking_ends_the_sessions_and_unlocking_allows_login_again(server):
    db = server["db"]
    _legs(db)
    admin = _setup_admin(server)
    user = _create(admin, db)
    browser = _login(server, "leser", START)
    assert browser.get("/account")[0] == 200
    csrf = admin.page_csrf("/users")
    assert admin.post(f"/users/{user.id}/enabled", {"csrf_token": csrf, "enabled": "0"})[0] == 303
    assert browser.get("/account")[0] == 303                  # back to the login
    assert Browser(server["port"]).login("leser", START)[0] != 303
    admin.post(f"/users/{user.id}/enabled", {"csrf_token": csrf, "enabled": "1"})
    assert Browser(server["port"]).login("leser", START)[0] == 303


def test_a_new_start_password_and_admin_rights_log_the_account_out(server):
    db = server["db"]
    _legs(db)
    admin = _setup_admin(server)
    user = _create(admin, db)
    browser = _login(server, "leser", START)
    csrf = admin.page_csrf("/users")
    admin.post(f"/users/{user.id}/admin", {"csrf_token": csrf, "admin": "1"})
    assert get_user(db, user.id).is_installation_admin and get_user(db, user.id).role == "admin"
    assert browser.get("/account")[0] == 303
    new_start = "Zweites-Start-Kennwort-2026"
    admin.post(f"/users/{user.id}/password", {"csrf_token": csrf, "password": new_start, "password_repeat": new_start})
    assert get_user(db, user.id).password_change_required
    assert Browser(server["port"]).login("leser", START)[0] != 303
    assert _login(server, "leser", new_start).get("/settings")[1]["Location"] == "/account"


def test_the_admin_can_not_lock_or_demote_themselves_and_the_last_admin_stays(server):
    db = server["db"]
    _legs(db)
    admin = _setup_admin(server)
    me = next(u for u in list_users(db) if u.username == "admin")
    csrf = admin.page_csrf("/users")
    admin.post(f"/users/{me.id}/enabled", {"csrf_token": csrf, "enabled": "0"})
    assert "eigene Konto" in admin.get("/users")[2] and get_user(db, me.id).enabled
    with pytest.raises(AuthError, match="letzte"):
        set_installation_admin(db, me.id, False)
    with pytest.raises(AuthError, match="letzte"):
        set_enabled(db, me.id, False)


def test_users_need_users_manage_and_the_column_exists_on_a_new_database(tmp_path):
    assert required_permission("POST", "users", ["new"]) == "users.manage"
    assert required_permission("GET", "users", []) == "view"
    db = tmp_path / "shareomat.db"
    init_db(db)
    conn = sqlite3.connect(db)
    assert "password_change_required" in {r[1] for r in conn.execute("PRAGMA table_info(auth_users)")}
    conn.close()
