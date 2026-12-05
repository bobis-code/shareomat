# -*- coding: utf-8 -*-
"""
File: shareomat/web/pages/dashboard.py

Purpose:
    "Übersicht" — the start page as a status page (ADR-0032): what the
    operator has to do, what waits for others, four areas, the monthly
    closing, dates and the system in one line. The content comes from
    shareomat.database.start_overview.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The energy card of the community follows once the daily values are stored;
    computing it from the raw deliveries on every call is too slow for a large
    LEG (ADR-0032).
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from zoneinfo import ZoneInfo

from shareomat.database.config_builder import get_setup_status
from shareomat.web.navigation import is_leg_route
from shareomat.web.rendering import RequestContext, render_page
from shareomat.web.state import get_state

_KNOWN_STATUS = {"ok", "error", "starting", "offline"}
_TZ = ZoneInfo("Europe/Zurich")

logger = logging.getLogger(__name__)


# ── Private helpers ─────────────────────────────────────────────────────────


def _today() -> date:
    return datetime.now(_TZ).date()


def _setup_tasks(setup_status) -> list[str]:
    tasks: list[str] = []
    if not setup_status.has_community:
        tasks.append("Gemeinschaft einrichten.")
    if not setup_status.has_participants:
        tasks.append("Mindestens einen aktiven Teilnehmer anlegen.")
    if not setup_status.has_meters:
        tasks.append("Mindestens einen aktiven Messpunkt anlegen.")
    if not setup_status.has_tariff:
        tasks.append("Einen für heute gültigen Tarif anlegen.")
    return tasks


def _installation_admin() -> bool:
    from shareomat.security.context import current_principal
    principal = current_principal()
    return principal is None or principal.is_installation_admin or principal.role == "admin"


def _mail_ready() -> bool | None:
    """True when this LEG's mailbox is set up; None when no runtime is loaded (tests without config)."""
    state = get_state()
    if state.runtime is None or state.db_path is None:
        return None
    from shareomat.config import smtp_problems
    from shareomat.database.smtp_profiles import sender_for_current_leg
    try:
        return not smtp_problems(sender_for_current_leg(state.db_path, state.runtime).config)
    except Exception:  # noqa: BLE001 — a broken mail profile must not break the start page
        logger.exception("Mail profile could not be read for the start page")
        return False


def _overview(ctx: RequestContext, today: date):
    from shareomat.database.start_overview import build_start_overview
    state = get_state()
    receiver = state.swisseldex
    snapshot = None
    if receiver is not None:
        try:
            snapshot = receiver.snapshot(run_limit=1, file_limit=1)
        except Exception:  # noqa: BLE001 — the receiver's state file may be unreadable; the page still renders
            logger.exception("Swisseldex state could not be read for the start page")
    return build_start_overview(ctx.db_path, today=today, swisseldex=snapshot, swisseldex_receiver=receiver,
                                emsomat_online=state.emsomat_online, mail_ready=_mail_ready())


def _guarded(what: str, compute):
    """A part of the start page that fails shows its own message; the rest still renders."""
    try:
        return compute(), ""
    except Exception:  # noqa: BLE001 — one broken part must not take the whole start page down
        logger.exception("Start page: %s could not be computed", what)
        return None, f"{what} konnte nicht berechnet werden (Details im Protokoll)."


# ── Public functions ────────────────────────────────────────────────────────


def handle_get(ctx: RequestContext) -> str:
    """Render the start page."""
    from shareomat.database.start_overview import month_name, weekday_name
    status = get_state().get()["status"]
    if status not in _KNOWN_STATUS:
        logger.warning("Unknown web status '%s'; using 'starting' CSS class", status)

    today = _today()
    setup_tasks: list[str] = []
    overview = None
    problems: list[str] = []
    if ctx.db_path is not None:
        setup_status = get_setup_status(ctx.db_path)
        setup_tasks = [] if setup_status.is_complete else _setup_tasks(setup_status)
        overview, problem = _guarded("Die Übersicht", lambda: _overview(ctx, today))
        problems = [problem] if problem else []

    admin = _installation_admin()
    return render_page(
        "dashboard.html", ctx, "dashboard",
        status=status, setup_tasks=setup_tasks, overview=overview, problems=problems,
        today=today, weekday_name=weekday_name, month_name=month_name,
        may_open=lambda route: bool(route) and (admin or is_leg_route(route)),
        now=datetime.now(_TZ).strftime("%H:%M"),
    )
