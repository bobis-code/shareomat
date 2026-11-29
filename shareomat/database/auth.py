# -*- coding: utf-8 -*-
"""
File: shareomat/database/auth.py

Purpose:
    Login accounts, server-side sessions, login-attempt throttling and the
    one-time setup code for the first password.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    - Sessions: the cookie carries a random 256-bit token; only its
      SHA-256 is stored. A session ends at its absolute expiry, after
      inactivity (unless "angemeldet bleiben"), on logout, or when revoked
      (password change, "andere Geräte abmelden", account disabled).
    - Each session has its own CSRF token and its own flash message.
    - Throttling (sliding window, never a permanent lock): a CLIENT that
      fails too often is refused for a while; the ACCOUNT itself is never
      blocked — repeated failures only make each further attempt slower.
      So nobody can lock the owner out by guessing wrong on purpose, and
      the one-time setup code can't be blocked globally either.
    - Setup code: while no account exists (or a login reset was requested
      in the add-on options), a short-lived one-time code is written to the
      log. Only its hash is stored. Without it nobody can create the first
      account, so a fresh installation is never open.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shareomat.database.audit import record_event
from shareomat.database.sqlite import connect, now_iso
from shareomat.security.passwords import check_policy, hash_password, needs_rehash, verify_password

logger = logging.getLogger(__name__)

SESSION_HOURS = 12              # normal login: absolute lifetime
SESSION_IDLE_MINUTES = 30       # normal login: ends after this much inactivity
REMEMBER_DAYS = 30              # "Auf diesem Gerät angemeldet bleiben"
REMEMBER_IDLE_DAYS = 7          # ... and ends after a week without use (E10, ADR-0023)
KEEP_ENDED_SESSIONS_DAYS = 30   # expired or revoked sessions are deleted this long after (concept 14.4)
KEEP_ATTEMPTS_DAYS = 90         # login attempts are deleted after this (audit_events are never deleted)
RECENT_AUTH_MINUTES = 10        # bank-account changes need a password entered this recently
ATTEMPT_WINDOW_MINUTES = 15
SLOWDOWN_AFTER_USER_FAILURES = 5     # account: from here on every attempt waits a little longer
MAX_USER_DELAY_SECONDS = 10
MAX_FAILURES_PER_CLIENT = 20         # login: this client is refused for the rest of the window
MAX_SETUP_FAILURES_PER_CLIENT = 10   # one-time code
SETUP_CODE_HOURS = 24
_TOUCH_SECONDS = 60             # last_seen is written at most once a minute


class AuthError(Exception):
    """A login/account action was refused; the message is safe to show."""


@dataclass
class User:
    id: int
    username: str
    display_name: str
    role: str
    enabled: bool
    password_changed_at: datetime
    is_installation_admin: bool = False
    password_change_required: bool = False      # a start password from the administrator (ADR-0020)


@dataclass
class Session:
    id: int
    user: User
    csrf_token: str
    remember: bool
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    auth_at: datetime
    user_agent: str
    flash_msg: str
    flash_ok: bool


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _row_user(r) -> User:
    return User(id=r["id"], username=r["username"], display_name=r["display_name"], role=r["role"],
                enabled=bool(r["enabled"]), password_changed_at=_ts(r["password_changed_at"]),
                is_installation_admin=bool(r["is_installation_admin"]),
                password_change_required=bool(r["password_change_required"]))


def leg_roles(db_path: Path, user_id: int) -> dict[int, str]:
    """The user's role in each LEG (user_leg_roles); an installation admin needs none."""
    with connect(db_path) as conn:
        return {r["community_id"]: r["role"] for r in conn.execute(
            "SELECT community_id, role FROM user_leg_roles WHERE user_id = ?", (user_id,))}


# ── accounts ────────────────────────────────────────────────────────────────


def has_users(db_path: Path) -> bool:
    with connect(db_path) as conn:
        return conn.execute("SELECT 1 FROM auth_users LIMIT 1").fetchone() is not None


def get_user(db_path: Path, user_id: int) -> User | None:
    with connect(db_path) as conn:
        r = conn.execute("SELECT * FROM auth_users WHERE id = ?", (user_id,)).fetchone()
    return _row_user(r) if r else None


def first_admin(db_path: Path) -> User | None:
    with connect(db_path) as conn:
        r = conn.execute("SELECT * FROM auth_users WHERE role = 'admin' ORDER BY id LIMIT 1").fetchone()
    return _row_user(r) if r else None


def _check_username(username: str) -> str:
    username = username.strip()
    if not (3 <= len(username) <= 40) or any(c.isspace() for c in username):
        raise AuthError("Benutzername: 3–40 Zeichen, ohne Leerzeichen.")
    return username


def create_admin(db_path: Path, username: str, password: str, *, display_name: str = "") -> User:
    """Create the (first) administrator account."""
    username = _check_username(username)
    check_policy(password, username=username)
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            cur = conn.execute(
                "INSERT INTO auth_users (username, display_name, role, is_installation_admin, enabled, password_hash, "
                "password_changed_at, created_at, updated_at) VALUES (?, ?, 'admin', 1, 1, ?, ?, ?, ?)",
                (username, display_name.strip(), hash_password(password), now, now, now))
            record_event(conn, "auth_user", cur.lastrowid, "created", f"Administrator {username}")
    return get_user(db_path, cur.lastrowid)


def set_password(db_path: Path, user_id: int, new_password: str, *, keep_session_id: int | None = None,
                 username: str | None = None) -> None:
    """Set a new password (optionally a new username) and end every other session of the user."""
    user = get_user(db_path, user_id)
    if user is None:
        raise AuthError("Konto nicht gefunden.")
    username = _check_username(username) if username else user.username
    check_policy(new_password, username=username)
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            conn.execute("UPDATE auth_users SET username = ?, password_hash = ?, password_changed_at = ?, "
                         "password_change_required = 0, updated_at = ? WHERE id = ?",
                         (username, hash_password(new_password), now, now, user_id))
            conn.execute("UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL "
                         "AND id IS NOT ?", (now, user_id, keep_session_id))
            record_event(conn, "auth_user", user_id, "password_changed", "andere Sitzungen beendet")


# ── user administration (ADR-0020) ──────────────────────────────────────────

LEG_ROLE_NAMES = ("leg_admin", "billing", "read_only")


def list_users(db_path: Path) -> list[User]:
    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM auth_users ORDER BY username COLLATE NOCASE").fetchall()
    return [_row_user(r) for r in rows]


def all_leg_roles(db_path: Path) -> dict[int, dict[int, str]]:
    """user id -> (LEG row id -> role)."""
    found: dict[int, dict[int, str]] = {}
    with connect(db_path) as conn:
        for r in conn.execute("SELECT user_id, community_id, role FROM user_leg_roles"):
            found.setdefault(r["user_id"], {})[r["community_id"]] = r["role"]
    return found


def _admins_left(conn, without_user: int) -> int:
    """Enabled installation admins other than `without_user`."""
    return conn.execute("SELECT COUNT(*) FROM auth_users WHERE enabled = 1 AND (is_installation_admin = 1 OR "
                        "role = 'admin') AND id != ?", (without_user,)).fetchone()[0]


def create_user(db_path: Path, username: str, start_password: str, *, display_name: str = "",
                installation_admin: bool = False) -> User:
    """A further account with a start password; it has to set its own password at the first login."""
    username = _check_username(username)
    check_policy(start_password, username=username)
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            if conn.execute("SELECT 1 FROM auth_users WHERE username = ?", (username,)).fetchone():
                raise AuthError("Diesen Benutzernamen gibt es schon.")
            cur = conn.execute(
                "INSERT INTO auth_users (username, display_name, role, is_installation_admin, enabled, password_hash, "
                "password_changed_at, password_change_required, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?, 1, ?, ?)",
                (username, display_name.strip(), "admin" if installation_admin else "user", int(installation_admin),
                 hash_password(start_password), now, now, now))
            record_event(conn, "auth_user", cur.lastrowid, "created",
                         f"Benutzer {username}" + (" (Installations-Admin)" if installation_admin else ""))
    return get_user(db_path, cur.lastrowid)


def set_installation_admin(db_path: Path, user_id: int, admin: bool) -> None:
    """Give or take the rights of the whole installation; the last enabled admin keeps them."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            if not admin and _admins_left(conn, user_id) == 0:
                raise AuthError("Der letzte aktive Installations-Admin behält seine Rechte.")
            updated = conn.execute("UPDATE auth_users SET is_installation_admin = ?, role = ?, updated_at = ? "
                                   "WHERE id = ?", (int(admin), "admin" if admin else "user", now, user_id))
            if updated.rowcount != 1:
                raise AuthError("Konto nicht gefunden.")
            # Rights changed: the user logs in again (no session keeps the old rights).
            conn.execute("UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                         (now, user_id))
            record_event(conn, "auth_user", user_id, "rights_changed",
                         "Installations-Admin" if admin else "keine Installationsrechte")


def set_enabled(db_path: Path, user_id: int, enabled: bool) -> None:
    """Lock or unlock an account; locking ends its sessions. The last enabled admin can't be locked."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            if not enabled and _admins_left(conn, user_id) == 0:
                row = conn.execute("SELECT is_installation_admin, role FROM auth_users WHERE id = ?",
                                   (user_id,)).fetchone()
                if row and (row["is_installation_admin"] or row["role"] == "admin"):
                    raise AuthError("Der letzte aktive Installations-Admin lässt sich nicht sperren.")
            updated = conn.execute("UPDATE auth_users SET enabled = ?, updated_at = ? WHERE id = ?",
                                   (int(enabled), now, user_id))
            if updated.rowcount != 1:
                raise AuthError("Konto nicht gefunden.")
            if not enabled:
                conn.execute("UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                             (now, user_id))
            record_event(conn, "auth_user", user_id, "enabled" if enabled else "locked", "")


def reset_password(db_path: Path, user_id: int, start_password: str) -> None:
    """A new start password from the administrator: every session ends, the user sets their own next."""
    user = get_user(db_path, user_id)
    if user is None:
        raise AuthError("Konto nicht gefunden.")
    check_policy(start_password, username=user.username)
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            conn.execute("UPDATE auth_users SET password_hash = ?, password_changed_at = ?, "
                         "password_change_required = 1, updated_at = ? WHERE id = ?",
                         (hash_password(start_password), now, now, user_id))
            conn.execute("UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                         (now, user_id))
            record_event(conn, "auth_user", user_id, "password_reset", "Startpasswort gesetzt, alle Sitzungen beendet")


# ── login rules (ADR-0023) ──────────────────────────────────────────────────


def remember_allowed(db_path: Path) -> bool:
    """Whether "angemeldet bleiben" is offered (switch off for a server reachable from the internet)."""
    with connect(db_path) as conn:
        return _state_get(conn, "allow_remember") != "0"


def set_remember_allowed(db_path: Path, allowed: bool) -> int:
    """Switch "angemeldet bleiben" on or off; off ends every such session. Returns how many were ended."""
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            _state_set(conn, "allow_remember", "1" if allowed else "0")
            ended = 0
            if not allowed:
                ended = conn.execute("UPDATE auth_sessions SET revoked_at = ? WHERE remember = 1 AND revoked_at IS NULL",
                                     (now,)).rowcount
            record_event(conn, "auth", "remember", "allowed" if allowed else "not_allowed",
                         "Angemeldet bleiben erlaubt" if allowed else f"Angemeldet bleiben abgeschaltet, {ended} Sitzung(en) beendet")
    return ended


def prune_login_data(db_path: Path, *, now: datetime | None = None) -> tuple[int, int]:
    """Delete sessions ended more than 30 days ago and login attempts older than 90 days (concept 14.4).

    The audit log (audit_events) is never touched. Returns (sessions, attempts) deleted; the time of the
    run is kept in auth_state for the page «Benutzer».
    """
    moment = now or _now()
    ended_before = (moment - timedelta(days=KEEP_ENDED_SESSIONS_DAYS)).isoformat()
    attempts_before = (moment - timedelta(days=KEEP_ATTEMPTS_DAYS)).isoformat()
    with connect(db_path) as conn:
        with conn:
            sessions = conn.execute(
                "DELETE FROM auth_sessions WHERE (revoked_at IS NOT NULL AND revoked_at < ?) OR expires_at < ?",
                (ended_before, ended_before)).rowcount
            attempts = conn.execute("DELETE FROM auth_attempts WHERE attempted_at < ?", (attempts_before,)).rowcount
            _state_set(conn, "login_data_pruned_at", f"{moment.isoformat()}|{sessions}|{attempts}")
    return sessions, attempts


def last_prune(db_path: Path) -> tuple[datetime, int, int] | None:
    with connect(db_path) as conn:
        raw = _state_get(conn, "login_data_pruned_at")
    if not raw:
        return None
    moment, sessions, attempts = raw.split("|")
    return datetime.fromisoformat(moment), int(sessions), int(attempts)


def set_leg_role(db_path: Path, user_id: int, community_id: int, role: str | None) -> None:
    """The role of a user in one LEG (None: no access)."""
    if role is not None and role not in LEG_ROLE_NAMES:
        raise AuthError("Unbekannte Rolle.")
    with connect(db_path) as conn:
        with conn:
            if conn.execute("SELECT 1 FROM auth_users WHERE id = ?", (user_id,)).fetchone() is None:
                raise AuthError("Konto nicht gefunden.")
            if conn.execute("SELECT 1 FROM communities WHERE id = ?", (community_id,)).fetchone() is None:
                raise AuthError("Diese LEG gibt es nicht.")
            conn.execute("DELETE FROM user_leg_roles WHERE user_id = ? AND community_id = ?", (user_id, community_id))
            if role is not None:
                conn.execute("INSERT INTO user_leg_roles (user_id, community_id, role, created_at) VALUES (?, ?, ?, ?)",
                             (user_id, community_id, role, now_iso()))
            record_event(conn, "auth_user", user_id, "leg_role", f"LEG {community_id}: {role or 'kein Zugang'}")


def verify_user_password(db_path: Path, user_id: int, password: str) -> bool:
    with connect(db_path) as conn:
        r = conn.execute("SELECT password_hash FROM auth_users WHERE id = ?", (user_id,)).fetchone()
    return verify_password(r["password_hash"] if r else None, password)


# ── throttling ──────────────────────────────────────────────────────────────


def _record_attempt(conn, username: str, client: str, kind: str, success: bool) -> None:
    conn.execute("INSERT INTO auth_attempts (attempted_at, username, client, kind, success) VALUES (?, ?, ?, ?, ?)",
                 (now_iso(), username.lower()[:80], client[:80], kind, int(success)))


def _recent_failures(db_path: Path, kind: str, column: str, value: str) -> int:
    since = (_now() - timedelta(minutes=ATTEMPT_WINDOW_MINUTES)).isoformat()
    with connect(db_path) as conn:
        return conn.execute(
            f"SELECT COUNT(*) FROM auth_attempts WHERE kind = ? AND success = 0 AND attempted_at >= ? AND {column} = ?",
            (kind, since, value[:80])).fetchone()[0]


def throttled(db_path: Path, client: str, *, kind: str = "login") -> bool:
    """This client failed too often recently (sliding window). Other clients are not affected."""
    limit = MAX_SETUP_FAILURES_PER_CLIENT if kind == "setup" else MAX_FAILURES_PER_CLIENT
    return _recent_failures(db_path, kind, "client", client) >= limit


def account_delay_seconds(db_path: Path, username: str) -> float:
    """Slow-down for an account under attack: grows with recent failures, capped; never a lock."""
    failures = _recent_failures(db_path, "login", "username", username.lower())
    extra = failures - SLOWDOWN_AFTER_USER_FAILURES + 1
    return float(min(2 * extra, MAX_USER_DELAY_SECONDS)) if extra > 0 else 0.0


def authenticate_password(db_path: Path, username: str, password: str, client: str) -> User | None:
    """Check username/password; records the attempt. None for any failure (no hint which part was wrong)."""
    with connect(db_path) as conn:
        r = conn.execute("SELECT * FROM auth_users WHERE username = ?", (username.strip(),)).fetchone()
    ok = verify_password(r["password_hash"] if r else None, password) and bool(r and r["enabled"])
    with connect(db_path) as conn:
        with conn:
            _record_attempt(conn, username.strip(), client, "login", ok)
            if ok and needs_rehash(r["password_hash"]):
                conn.execute("UPDATE auth_users SET password_hash = ? WHERE id = ?", (hash_password(password), r["id"]))
            if ok:
                record_event(conn, "auth_user", r["id"], "login", "")
    return _row_user(r) if ok else None


# ── sessions ────────────────────────────────────────────────────────────────


def create_session(db_path: Path, user_id: int, *, remember: bool, user_agent: str = "") -> tuple[str, Session]:
    """New random session token (returned once, for the cookie) and its stored session."""
    token = secrets.token_urlsafe(32)
    now = _now()
    expires = now + (timedelta(days=REMEMBER_DAYS) if remember else timedelta(hours=SESSION_HOURS))
    with connect(db_path) as conn:
        with conn:
            cur = conn.execute(
                "INSERT INTO auth_sessions (token_hash, user_id, csrf_token, remember, created_at, last_seen_at, "
                "expires_at, auth_at, user_agent) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (token_hash(token), user_id, secrets.token_urlsafe(32), int(remember), now.isoformat(),
                 now.isoformat(), expires.isoformat(), now.isoformat(), user_agent[:200]))
    return token, get_session_by_id(db_path, cur.lastrowid)


def _row_session(r) -> Session:
    user = User(id=r["user_id"], username=r["username"], display_name=r["display_name"], role=r["role"],
                enabled=bool(r["enabled"]), password_changed_at=_ts(r["password_changed_at"]),
                is_installation_admin=bool(r["is_installation_admin"]),
                password_change_required=bool(r["password_change_required"]))
    return Session(id=r["id"], user=user, csrf_token=r["csrf_token"], remember=bool(r["remember"]),
                   created_at=_ts(r["created_at"]), last_seen_at=_ts(r["last_seen_at"]),
                   expires_at=_ts(r["expires_at"]), auth_at=_ts(r["auth_at"]), user_agent=r["user_agent"],
                   flash_msg=r["flash_msg"], flash_ok=bool(r["flash_ok"]))


_SESSION_SELECT = """
    SELECT s.*, u.username, u.display_name, u.role, u.enabled, u.password_changed_at, u.is_installation_admin,
           u.password_change_required
    FROM auth_sessions s JOIN auth_users u ON u.id = s.user_id
"""


def get_session_by_id(db_path: Path, session_id: int) -> Session | None:
    with connect(db_path) as conn:
        r = conn.execute(_SESSION_SELECT + " WHERE s.id = ?", (session_id,)).fetchone()
    return _row_session(r) if r else None


def resolve_session(db_path: Path, token: str) -> Session | None:
    """The valid session for a cookie token, or None (unknown, revoked, expired, idle, account disabled)."""
    if not token or len(token) > 200:
        return None
    with connect(db_path) as conn:
        r = conn.execute(_SESSION_SELECT + " WHERE s.token_hash = ? AND s.revoked_at IS NULL",
                         (token_hash(token),)).fetchone()
    if r is None:
        return None
    session = _row_session(r)
    now = _now()
    if session.remember:
        idle_limit = min(session.expires_at, session.last_seen_at + timedelta(days=REMEMBER_IDLE_DAYS))
    else:
        idle_limit = session.last_seen_at + timedelta(minutes=SESSION_IDLE_MINUTES)
    if not session.user.enabled or now >= session.expires_at or now >= idle_limit:
        return None
    if (now - session.last_seen_at).total_seconds() >= _TOUCH_SECONDS:
        with connect(db_path) as conn:
            with conn:
                conn.execute("UPDATE auth_sessions SET last_seen_at = ? WHERE id = ?", (now.isoformat(), session.id))
        session.last_seen_at = now
    return session


def revoke_session(db_path: Path, session_id: int) -> None:
    with connect(db_path) as conn:
        with conn:
            conn.execute("UPDATE auth_sessions SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                         (now_iso(), session_id))


def revoke_other_sessions(db_path: Path, user_id: int, keep_session_id: int) -> int:
    with connect(db_path) as conn:
        with conn:
            n = conn.execute("UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND id != ? "
                             "AND revoked_at IS NULL", (now_iso(), user_id, keep_session_id)).rowcount
            record_event(conn, "auth_user", user_id, "sessions_revoked", f"{n} andere Sitzung(en)")
    return n


def list_sessions(db_path: Path, user_id: int) -> list[Session]:
    """Active sessions of a user, newest first (for "Mein Konto")."""
    now = _now().isoformat()
    with connect(db_path) as conn:
        rows = conn.execute(_SESSION_SELECT + " WHERE s.user_id = ? AND s.revoked_at IS NULL AND s.expires_at > ? "
                            "ORDER BY s.last_seen_at DESC", (user_id, now)).fetchall()
    return [_row_session(r) for r in rows]


def mark_recent_auth(db_path: Path, session_id: int) -> None:
    with connect(db_path) as conn:
        with conn:
            conn.execute("UPDATE auth_sessions SET auth_at = ? WHERE id = ?", (now_iso(), session_id))


def set_session_flash(db_path: Path, session_id: int, message: str, ok: bool) -> None:
    with connect(db_path) as conn:
        with conn:
            conn.execute("UPDATE auth_sessions SET flash_msg = ?, flash_ok = ? WHERE id = ?",
                         (message, int(ok), session_id))


def pop_session_flash(db_path: Path, session_id: int) -> tuple[str, bool]:
    with connect(db_path) as conn:
        with conn:
            r = conn.execute("SELECT flash_msg, flash_ok FROM auth_sessions WHERE id = ?", (session_id,)).fetchone()
            if r is None or not r["flash_msg"]:
                return "", True
            conn.execute("UPDATE auth_sessions SET flash_msg = '', flash_ok = 1 WHERE id = ?", (session_id,))
    return r["flash_msg"], bool(r["flash_ok"])


# ── one-time setup code ─────────────────────────────────────────────────────


def _state_get(conn, key: str) -> str | None:
    r = conn.execute("SELECT value FROM auth_state WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else None


def _state_set(conn, key: str, value: str | None) -> None:
    if value is None:
        conn.execute("DELETE FROM auth_state WHERE key = ?", (key,))
    else:
        conn.execute("INSERT INTO auth_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, value))


def setup_needed(db_path: Path) -> bool:
    """No account yet, or a login reset was requested (add-on option "reset_login")."""
    if not has_users(db_path):
        return True
    with connect(db_path) as conn:
        return _state_get(conn, "reset_requested") == "1"


def request_login_reset(db_path: Path) -> None:
    """Allow setting a new password with a fresh setup code (the old password keeps working until then)."""
    with connect(db_path) as conn:
        with conn:
            _state_set(conn, "reset_requested", "1")
            record_event(conn, "auth", "setup", "reset_requested", "über Add-on-Option")


def issue_setup_code(db_path: Path) -> str | None:
    """Create a fresh one-time code (logged, never stored in clear) when setup is needed. Returns it or None."""
    if not setup_needed(db_path):
        with connect(db_path) as conn:
            with conn:
                _state_set(conn, "setup_code_hash", None)
                _state_set(conn, "setup_code_expires", None)
        return None
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    raw = "".join(secrets.choice(alphabet) for _ in range(12))
    code = f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"
    expires = _now() + timedelta(hours=SETUP_CODE_HOURS)
    with connect(db_path) as conn:
        with conn:
            _state_set(conn, "setup_code_hash", token_hash(code))
            _state_set(conn, "setup_code_expires", expires.isoformat())
    logger.warning("=" * 64)
    logger.warning("Shareomat Ersteinrichtung: Einmal-Code  %s  (gültig bis %s UTC)", code,
                   expires.strftime("%d.%m.%Y %H:%M"))
    logger.warning("Im Browser Shareomat öffnen und den Code eingeben, um das Passwort festzulegen.")
    logger.warning("=" * 64)
    return code


def setup_code_valid(db_path: Path, code: str) -> bool:
    with connect(db_path) as conn:
        stored = _state_get(conn, "setup_code_hash")
        expires = _ts(_state_get(conn, "setup_code_expires"))
    normalized = code.strip().upper().replace(" ", "")
    if len(normalized) == 12 and "-" not in normalized:
        normalized = f"{normalized[:4]}-{normalized[4:8]}-{normalized[8:]}"
    return bool(stored and expires and _now() < expires
                and hmac.compare_digest(stored, token_hash(normalized)))


def complete_setup(db_path: Path, code: str, username: str, password: str, client: str) -> User:
    """Use the one-time code: create the administrator, or (login reset) set a new password for it."""
    if throttled(db_path, client, kind="setup"):
        raise AuthError("Zu viele Versuche. Bitte in 15 Minuten erneut versuchen.")
    if not setup_needed(db_path) or not setup_code_valid(db_path, code):
        with connect(db_path) as conn:
            with conn:
                _record_attempt(conn, "__setup__", client, "setup", False)
        raise AuthError("Der Einmal-Code ist ungültig oder abgelaufen. Den aktuellen Code finden Sie im "
                        "Protokoll (Log) des Add-ons; nach einem Neustart gilt ein neuer Code.")
    admin = first_admin(db_path)
    if admin is None:
        user = create_admin(db_path, username, password)
    else:
        set_password(db_path, admin.id, password, username=username)
        user = get_user(db_path, admin.id)
    with connect(db_path) as conn:
        with conn:
            _state_set(conn, "setup_code_hash", None)
            _state_set(conn, "setup_code_expires", None)
            _state_set(conn, "reset_requested", None)
            _record_attempt(conn, "__setup__", client, "setup", True)
            record_event(conn, "auth", "setup", "completed", f"Konto {user.username}")
    return user
