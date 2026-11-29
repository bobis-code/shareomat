# -*- coding: utf-8 -*-
"""Login rules of concept 14.4 (E10, ADR-0023): "angemeldet bleiben" at most 30 days and 7 days without use,
switchable off; old sessions and login attempts are deleted daily, the audit log never."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from shareomat.database import auth
from shareomat.database.audit import list_events
from tests.test_auth import Browser, _setup_admin, server  # noqa: F401  (server is a fixture)


def _age(db, session_id: int, **delta) -> None:
    past = (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE auth_sessions SET last_seen_at = ?, auth_at = ? WHERE id = ?", (past, past, session_id))


def test_a_remembered_session_ends_after_seven_days_without_use(server):
    db = server["db"]
    _setup_admin(server)
    user = auth.first_admin(db)
    token, session = auth.create_session(db, user.id, remember=True)
    _age(db, session.id, days=6)
    assert auth.resolve_session(db, token) is not None                  # used within the week: still valid
    _age(db, session.id, days=8)
    assert auth.resolve_session(db, token) is None


def test_switching_remember_off_hides_it_and_ends_such_sessions(server):
    db = server["db"]
    _setup_admin(server)
    user = auth.first_admin(db)
    long_token, _ = auth.create_session(db, user.id, remember=True)
    short_token, _ = auth.create_session(db, user.id, remember=False)
    assert auth.set_remember_allowed(db, False) == 1
    assert auth.resolve_session(db, long_token) is None and auth.resolve_session(db, short_token) is not None
    browser = Browser(server["port"])
    assert 'name="remember"' not in browser.get("/login")[2]
    status, headers, _ = browser.login(remember=True)
    assert status == 303
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT remember FROM auth_sessions ORDER BY id DESC LIMIT 1").fetchone()[0] == 0
    auth.set_remember_allowed(db, True)
    assert 'name="remember"' in Browser(server["port"]).get("/login")[2]
    assert {e.action for e in list_events(db, entity="auth")} >= {"not_allowed", "allowed"}


def test_the_switch_on_the_users_page(server):
    db = server["db"]
    admin = _setup_admin(server)
    csrf = admin.page_csrf("/users")
    assert "Angemeldet bleiben" in admin.get("/users")[2]
    assert admin.post("/users/remember", {"csrf_token": csrf, "allowed": "0"})[0] == 303
    assert not auth.remember_allowed(db)


def test_old_sessions_and_attempts_are_deleted_the_audit_log_stays(server):
    db = server["db"]
    _setup_admin(server)
    user = auth.first_admin(db)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=31)).isoformat()
    recent = (now - timedelta(days=5)).isoformat()
    with sqlite3.connect(db) as conn:
        for marker, revoked, expires in (("alt", old, old), ("neu", recent, recent), ("offen", None, (now + timedelta(days=1)).isoformat())):
            conn.execute("INSERT INTO auth_sessions (token_hash, user_id, csrf_token, remember, created_at, last_seen_at, "
                         "expires_at, auth_at, revoked_at, user_agent) VALUES (?, ?, 'c', 0, ?, ?, ?, ?, ?, ?)",
                         (f"hash-{marker}", user.id, old, old, expires, old, revoked, marker))
        conn.execute("INSERT INTO auth_attempts (attempted_at, username, client, kind, success) VALUES (?, 'x', 'c', 'login', 0)",
                     ((now - timedelta(days=91)).isoformat(),))
        conn.execute("INSERT INTO auth_attempts (attempted_at, username, client, kind, success) VALUES (?, 'y', 'c', 'login', 0)",
                     ((now - timedelta(days=10)).isoformat(),))
        audit_before = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
    sessions, attempts = auth.prune_login_data(db)
    assert sessions == 1 and attempts == 1
    with sqlite3.connect(db) as conn:
        agents = {r[0] for r in conn.execute("SELECT user_agent FROM auth_sessions")}
        assert "alt" not in agents and {"neu", "offen"} <= agents
        assert {r[0] for r in conn.execute("SELECT username FROM auth_attempts WHERE username IN ('x', 'y')")} == {"y"}
        assert conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0] == audit_before
    moment, deleted_sessions, deleted_attempts = auth.last_prune(db)
    assert (deleted_sessions, deleted_attempts) == (1, 1)
