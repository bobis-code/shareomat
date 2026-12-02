# -*- coding: utf-8 -*-
"""
File: shareomat/security/context.py

Purpose:
    The authenticated principal of the current web request (thread-local)
    and the actor recorded in the audit log.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The web server handles each request in its own thread
    (ThreadingHTTPServer), so a thread-local is exactly "this request".
    Outside a web request (scheduled runs, imports, CLI) there is no
    principal and the audit actor is "system".
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterator

_local = threading.local()


@dataclass
class Principal:
    """Who is making the current request, as established by the login session."""

    user_id: int
    username: str
    display_name: str
    role: str
    session_id: int
    csrf_token: str
    auth_at: datetime
    remember: bool = False
    flash: dict = field(default_factory=dict)   # {"msg": str, "ok": bool} — persisted per session
    is_installation_admin: bool = False         # every permission in every LEG (E3)
    leg_roles: dict = field(default_factory=dict)   # LEG row id -> role, for everyone else (P8c)
    password_change_required: bool = False      # start password: only "Mein Konto" until changed (ADR-0020)

    @property
    def label(self) -> str:
        return self.display_name or self.username

    @property
    def actor(self) -> str:
        return f"user:{self.user_id}:{self.username}"


def set_principal(principal: Principal | None) -> None:
    _local.principal = principal


def current_principal() -> Principal | None:
    return getattr(_local, "principal", None)


@contextmanager
def background_actor(name: str) -> Iterator[None]:
    """What this thread does now is done by `name` (e.g. the automation), for the audit log."""
    before = getattr(_local, "background", "")
    _local.background = name
    try:
        yield
    finally:
        _local.background = before


def current_actor() -> str:
    principal = current_principal()
    return principal.actor if principal is not None else getattr(_local, "background", "") or "system"
