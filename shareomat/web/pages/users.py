# -*- coding: utf-8 -*-
"""
File: shareomat/web/pages/users.py

Purpose:
    "Benutzer" (System): the accounts of this installation and their rights
    (ADR-0020): create an account with a start password, give a role per
    LEG, give or take the installation admin rights, lock and unlock, set a
    new start password.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Routes (relative to /users):
        GET  /                      the list
        POST /new                   create (username, display name, start password, installation admin)
        POST /<id>/roles            the role in every LEG (role_<key> = leg_admin|billing|read_only|"")
        POST /<id>/admin            installation admin on/off (admin=1|0)
        POST /<id>/enabled          lock / unlock (enabled=1|0)
        POST /<id>/password         a new start password
        POST /remember              "angemeldet bleiben" allowed or not (allowed=1|0, ADR-0023)
    Everything needs users.manage: the installation admin, with the password
    again, audited. Nothing is deleted: a locked account keeps its history.
    Your own account can't be locked or lose its admin rights here, and the
    last enabled installation admin always stays.
"""

from __future__ import annotations

from shareomat.database.auth import (
    KEEP_ATTEMPTS_DAYS,
    KEEP_ENDED_SESSIONS_DAYS,
    LEG_ROLE_NAMES,
    REMEMBER_DAYS,
    REMEMBER_IDLE_DAYS,
    AuthError,
    all_leg_roles,
    last_prune,
    remember_allowed,
    set_remember_allowed,
    create_user,
    get_user,
    list_users,
    reset_password,
    set_enabled,
    set_installation_admin,
    set_leg_role,
)
from shareomat.database.community import list_legs
from shareomat.security.context import current_principal
from shareomat.security.passwords import PasswordPolicyError
from shareomat.security.permissions import ROLES
from shareomat.web.rendering import FormError, RequestContext, form_bool, render_page
from shareomat.web.state import get_state

_ROLE_CHOICES = [("", "kein Zugang")] + [(name, ROLES[name][0]) for name in LEG_ROLE_NAMES]


# ── Private helpers ──────────────────────────────────────────────────────────


def _user_or_error(ctx: RequestContext, raw_id: str):
    user = get_user(ctx.db_path, int(raw_id)) if raw_id.isdigit() else None
    if user is None:
        raise FormError("Dieses Konto gibt es nicht.")
    return user


def _not_self(user, action: str) -> None:
    principal = current_principal()
    if principal is not None and principal.user_id == user.id:
        raise FormError(f"Das eigene Konto lässt sich hier nicht {action}.")


def _start_password(ctx: RequestContext) -> str:
    password, repeat = ctx.form.get("password", ""), ctx.form.get("password_repeat", "")
    if password != repeat:
        raise FormError("Die beiden Startpasswörter sind nicht gleich.")
    return password


def _create(ctx: RequestContext) -> None:
    try:
        user = create_user(ctx.db_path, ctx.form.get("username", ""), _start_password(ctx),
                           display_name=ctx.form.get("display_name", ""),
                           installation_admin=form_bool(ctx, "installation_admin"))
    except (AuthError, PasswordPolicyError) as exc:
        raise FormError(str(exc))
    get_state().set_flash(f"Konto {user.username} angelegt. Beim ersten Anmelden setzt es ein eigenes Passwort. "
                          "Rollen pro LEG unten vergeben.", ok=True)


def _roles(ctx: RequestContext, user) -> None:
    changed = 0
    for leg in list_legs(ctx.db_path, include_archived=True):
        field = f"role_{leg['key']}"
        if field not in ctx.form:
            continue
        role = ctx.form.get(field) or None
        if role is not None and role not in LEG_ROLE_NAMES:
            raise FormError("Unbekannte Rolle.")
        set_leg_role(ctx.db_path, user.id, leg["id"], role)
        changed += 1
    get_state().set_flash(f"Rechte von {user.username} gespeichert ({changed} LEG). Gilt ab der nächsten Seite.",
                          ok=True)


# ── Public functions ─────────────────────────────────────────────────────────


def handle_get(ctx: RequestContext) -> str:
    roles = all_leg_roles(ctx.db_path)
    legs = list_legs(ctx.db_path, include_archived=True)
    principal = current_principal()
    rows = [{"user": user, "roles": roles.get(user.id, {}), "is_self": principal is not None and principal.user_id == user.id,
             "admin": user.is_installation_admin or user.role == "admin"} for user in list_users(ctx.db_path)]
    return render_page("users/list.html", ctx, "users", rows=rows, legs=legs, role_choices=_ROLE_CHOICES,
                       remember_allowed=remember_allowed(ctx.db_path), remember_days=REMEMBER_DAYS,
                       remember_idle_days=REMEMBER_IDLE_DAYS, last_prune=last_prune(ctx.db_path),
                       keep_sessions_days=KEEP_ENDED_SESSIONS_DAYS, keep_attempts_days=KEEP_ATTEMPTS_DAYS)


def handle_post(ctx: RequestContext) -> str | None:
    segments = ctx.segments
    if segments == ["new"]:
        _create(ctx)
        return None
    if segments == ["remember"]:
        allowed = ctx.form.get("allowed") == "1"
        ended = set_remember_allowed(ctx.db_path, allowed)
        get_state().set_flash("«Angemeldet bleiben» ist erlaubt." if allowed else
                              f"«Angemeldet bleiben» ist abgeschaltet; {ended} so angemeldete(s) Gerät(e) abgemeldet.",
                              ok=True)
        return None
    if len(segments) != 2:
        raise FormError("Unbekannte Aktion.")
    user = _user_or_error(ctx, segments[0])
    try:
        if segments[1] == "roles":
            _roles(ctx, user)
        elif segments[1] == "admin":
            _not_self(user, "ändern")
            set_installation_admin(ctx.db_path, user.id, ctx.form.get("admin") == "1")
            get_state().set_flash(f"Installationsrechte von {user.username} geändert. Das Konto wurde abgemeldet.",
                                  ok=True)
        elif segments[1] == "enabled":
            _not_self(user, "sperren")
            enabled = ctx.form.get("enabled") == "1"
            set_enabled(ctx.db_path, user.id, enabled)
            get_state().set_flash(f"Konto {user.username} {'entsperrt' if enabled else 'gesperrt und abgemeldet'}.",
                                  ok=True)
        elif segments[1] == "password":
            _not_self(user, "zurücksetzen (dafür «Mein Konto»)")
            reset_password(ctx.db_path, user.id, _start_password(ctx))
            get_state().set_flash(f"Neues Startpasswort für {user.username} gesetzt. Das Konto wurde abgemeldet und "
                                  "setzt beim nächsten Anmelden ein eigenes Passwort.", ok=True)
        else:
            raise FormError("Unbekannte Aktion.")
    except (AuthError, PasswordPolicyError) as exc:
        raise FormError(str(exc))
    return None
