# -*- coding: utf-8 -*-
"""
File: shareomat/web/state.py

Purpose:
    Shared state between the engine and the web server: dashboard
    status/counters, a one-shot flash message and the CSRF token (both per
    login session inside a web request), and the
    filesystem/database paths request handlers need. Replaces the old
    shareomat/ha/web_state.py.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The engine (main.py) updates this singleton after every run; the
    stdlib HTTP server (web/server.py) reads it to render pages. Runtime
    hooks and paths are registered once during app startup.
"""

from __future__ import annotations

import secrets
import threading
from pathlib import Path
from typing import Callable

from shareomat.config import RuntimeConfig
from shareomat.security.context import current_principal


class WebState:
    """Thread-safe shared state between the engine and the web server."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data = {
            "status": "starting",
            "warnings": [],
        }

        self._db_path: Path | None = None
        self._runtime: RuntimeConfig | None = None
        self._emsomat_online_getter: Callable[[], bool] | None = None
        self._live_service = None
        self._swisseldex: dict = {}  # LEG row id -> receiver; None = the original LEG (P8d)
        self._maintenance = None     # shareomat.web.maintenance.MaintenanceInfo while in maintenance mode

        self._flash_msg: str = ""
        self._flash_ok: bool = True

        # Fallback token for code running outside a logged-in web request
        # (unit tests calling page handlers directly). Inside a request the
        # session's own token is used — see csrf_token below.
        self._process_csrf_token: str = secrets.token_urlsafe(32)

    @property
    def csrf_token(self) -> str:
        """The CSRF token of the current login session (each session has its own)."""
        principal = current_principal()
        return principal.csrf_token if principal is not None else self._process_csrf_token

    @property
    def db_path(self) -> Path | None:
        """Return the configured SQLite database path, if the app has finished starting up."""
        with self._lock:
            return self._db_path

    @property
    def runtime(self) -> RuntimeConfig | None:
        """Return the technical runtime configuration (paths/mqtt/email/web)."""
        with self._lock:
            return self._runtime

    def update(self, **kwargs) -> None:
        """Update one or more state fields atomically."""
        with self._lock:
            self._data.update(kwargs)

    def get(self) -> dict:
        """Return a snapshot of the current state as a plain dict."""
        with self._lock:
            data = dict(self._data)
            data["warnings"] = list(self._data.get("warnings", []))
            return data

    def add_warning(self, message: str) -> None:
        """Add a persistent dashboard warning if it is not already shown."""
        with self._lock:
            warnings = list(self._data.get("warnings", []))
            if message not in warnings:
                warnings.append(message)
            self._data["warnings"] = warnings

    def discard_warning(self, message: str) -> None:
        """Remove one warning that no longer applies (e.g. Swisseldex synced again)."""
        with self._lock:
            self._data["warnings"] = [w for w in self._data.get("warnings", []) if w != message]

    def clear_warnings(self) -> None:
        """Clear persistent dashboard warnings."""
        with self._lock:
            self._data["warnings"] = []

    def enter_maintenance(self, info) -> None:
        """Maintenance mode: every page answers with `info` (database not usable, see main.py)."""
        with self._lock:
            self._maintenance = info

    @property
    def maintenance(self):
        with self._lock:
            return self._maintenance

    def register_db(self, db_path: Path) -> None:
        """Register the SQLite database path used by every admin page."""
        with self._lock:
            self._db_path = db_path

    def register_runtime(self, runtime: RuntimeConfig) -> None:
        """Register the technical runtime configuration (paths/mqtt/email/web)."""
        with self._lock:
            self._runtime = runtime

    def register_live_service(self, service) -> None:
        """Register the live layer (None while it is not running)."""
        with self._lock:
            self._live_service = service

    def register_swisseldex(self, receiver, leg_row_id: int | None = None) -> None:
        """Register the Swisseldex receiver of a LEG (None: of the original LEG). receiver=None removes it;
        register_swisseldex(None) without a LEG removes every receiver."""
        with self._lock:
            if receiver is not None:
                self._swisseldex[leg_row_id] = receiver
            elif leg_row_id is None:
                self._swisseldex = {}
            else:
                self._swisseldex.pop(leg_row_id, None)

    @property
    def swisseldex(self):
        """The SwisseldexReceiver of the current LEG, or None if it has none."""
        with self._lock:
            receivers = dict(self._swisseldex)
            db_path = self._db_path
        if not receivers:
            return None
        row_id = original = None
        if db_path is not None:
            from shareomat.database.community import current_community_row_id, original_leg_row_id
            from shareomat.database.sqlite import connect

            with connect(db_path) as conn:
                row_id = current_community_row_id(conn)
            original = original_leg_row_id(db_path)
        if row_id is None or row_id == original:
            return receivers.get(None, receivers.get(row_id))
        return receivers.get(row_id)

    def swisseldex_receivers(self) -> dict:
        """Every running receiver: LEG row id (None: the original LEG) -> receiver."""
        with self._lock:
            return dict(self._swisseldex)

    @property
    def live_service(self):
        """The LiveStatusService, or None if the live layer is not running."""
        with self._lock:
            return self._live_service

    def register_emsomat_online(self, getter: Callable[[], bool]) -> None:
        """Register where Emsomat's live online state comes from (the local Sparkplug host)."""
        with self._lock:
            self._emsomat_online_getter = getter

    @property
    def emsomat_online(self) -> bool | None:
        """True/False from the local Sparkplug channel, None if that channel is not running."""
        with self._lock:
            getter = self._emsomat_online_getter
        return bool(getter()) if getter is not None else None

    def set_flash(self, message: str, *, ok: bool = True) -> None:
        """Store a one-shot flash message shown on the next page load (redirect-after-POST).

        Inside a logged-in request it belongs to that session only, so one
        user never sees another user's message.
        """
        principal = current_principal()
        if principal is not None and self.db_path is not None:
            from shareomat.database.auth import set_session_flash
            set_session_flash(self.db_path, principal.session_id, message, ok)
            return
        with self._lock:
            self._flash_msg = message
            self._flash_ok = ok

    def pop_flash(self) -> tuple[str, bool]:
        """Return and clear the pending flash message (of the current session)."""
        principal = current_principal()
        if principal is not None and self.db_path is not None:
            from shareomat.database.auth import pop_session_flash
            return pop_session_flash(self.db_path, principal.session_id)
        with self._lock:
            msg, ok = self._flash_msg, self._flash_ok
            self._flash_msg = ""
            self._flash_ok = True
            return msg, ok


_state = WebState()


def get_state() -> WebState:
    """Return the process-wide WebState singleton shared by main.py and HTTP handlers."""
    return _state
