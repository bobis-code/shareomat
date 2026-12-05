# -*- coding: utf-8 -*-
"""
File: shareomat/web/rendering.py

Purpose:
    Jinja2 environment, the per-request context object, and small
    exceptions page handlers use to signal a redirect or a validation
    error. Kept separate from web/server.py only to avoid a circular
    import (server.py dispatches to web/pages/*, and every page needs
    these same few things) — this is not a general request/response
    framework, just the shared plumbing every page template needs.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import jinja2

from shareomat.config import RuntimeConfig
from shareomat.core.price_validation import PriceValidationError, finite_decimal
from shareomat.security.context import current_principal
from shareomat.version import installed_version
from shareomat.web.navigation import PLACEHOLDER_ROUTES, NavGroup, nav_group_for, nav_groups_for
from shareomat.web.navigation import url_for as _url_for
from shareomat.web.state import get_state

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

_env = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(_TEMPLATES_DIR)),
    autoescape=True,
)
_env.filters["path_segment"] = lambda value: quote(str(value), safe="")
_LOCAL_TZ = ZoneInfo(os.environ.get("SHAREOMAT_TZ", "Europe/Zurich"))


def _local(moment: datetime) -> datetime:
    """A stored moment (UTC) in the reader's zone. Never the server's own zone: a container runs in UTC."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(_LOCAL_TZ)


def _local_time(moment: datetime | None) -> str:
    return _local(moment).strftime("%d.%m.%Y %H:%M") if moment is not None else "–"


def _local_date(value: date | datetime | None) -> str:
    """The reader's day of a stored moment; a plain date stays as it is."""
    if value is None:
        return "–"
    return (_local(value) if isinstance(value, datetime) else value).strftime("%d.%m.%Y")


_env.filters["local_time"] = _local_time
_env.filters["local_date"] = _local_date


def _asset_version() -> str:
    """Checksum of app.css: part of its URL, so a browser never keeps the style of an older version.

    The file is cached for a day (web/server.py); a new add-on version changes the URL.
    """
    try:
        return hashlib.sha256((Path(__file__).parent / "static" / "app.css").read_bytes()).hexdigest()[:12]
    except OSError:
        return "0"


_env.globals["asset_version"] = _asset_version()


def _mail_sender() -> str:
    """The sender the current LEG's e-mails go out from, for the previews (E5: visible before sending)."""
    from shareomat.database.smtp_profiles import sender_for_current_leg
    return sender_for_current_leg(get_state().db_path, get_state().runtime).shown


_env.globals["mail_sender"] = _mail_sender
_env.globals["installed_version"] = installed_version

@dataclass
class RequestContext:
    """Everything a page handler needs about the current request."""

    method: str
    ingress_path: str
    segments: list[str] = field(default_factory=list)
    query: dict[str, str] = field(default_factory=dict)
    form: dict[str, str] = field(default_factory=dict)

    @property
    def db_path(self) -> Path | None:
        """The active SQLite database path, or None before startup registers it."""
        return get_state().db_path

    @property
    def runtime(self) -> RuntimeConfig | None:
        """The active technical runtime config, or None before startup registers it."""
        return get_state().runtime


class FormError(Exception):
    """Raise from a POST handler to redirect back with a flash error message."""


class Redirect(Exception):
    """Raise from a POST handler to redirect somewhere other than its own page."""

    def __init__(self, location: str) -> None:
        super().__init__(location)
        self.location = location


def check_csrf(ctx: RequestContext) -> None:
    """Raise FormError if the submitted CSRF token does not match the process token."""
    if ctx.form.get("csrf_token") != get_state().csrf_token:
        raise FormError(
            "Ungültige Anfrage (Sicherheits-Token fehlt oder ist abgelaufen). "
            "Bitte die Seite neu laden und erneut versuchen."
        )


def form_date(ctx: RequestContext, field_name: str) -> date | None:
    """Parse an optional <input type=date> field; '' or missing -> None."""
    raw = (ctx.form.get(field_name) or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise FormError(f"Ungültiges Datum bei '{field_name}': {raw}")


def form_bool(ctx: RequestContext, field_name: str) -> bool:
    """A checkbox is present in form data only when checked."""
    return field_name in ctx.form


def form_decimal(ctx: RequestContext, field_name: str, *, label: str) -> Decimal:
    """Parse a required decimal money/rate field, raising a friendly FormError on bad input."""
    value = ctx.form.get(field_name, "")
    if not isinstance(value, str):
        raise FormError(f"Ungültiger Wert bei '{label}': Dezimalzahl als Text erwartet.")
    raw = value.strip().replace(",", ".")
    try:
        return finite_decimal(raw, label=label)
    except PriceValidationError:
        raise FormError(f"Ungültiger Wert bei '{label}': '{raw}'")


def form_required(ctx: RequestContext, field_name: str, *, label: str) -> str:
    """Return a required text field, stripped, raising a friendly FormError if empty."""
    value = (ctx.form.get(field_name) or "").strip()
    if not value:
        raise FormError(f"'{label}' darf nicht leer sein.")
    return value


def _needs_password_confirm() -> bool:
    """True when a bank-account change would ask for the password again (see web/login.py)."""
    from shareomat.web.login import recent_auth_required
    principal = current_principal()
    return principal is not None and recent_auth_required(principal)


def render_page(template_name: str, ctx: RequestContext, active_route: str, **extra) -> str:
    """Render a Jinja2 template with the shared admin-UI context (nav, flash, CSRF, ...)."""
    state = get_state()
    flash_message, flash_ok = state.pop_flash()
    # Even a Markup subclass must not grant arbitrary flash messages HTML trust.
    flash_message = str(flash_message)
    snapshot = state.get()

    community_name = ""
    if ctx.db_path is not None:
        try:
            from shareomat.database.community import get_community
            community = get_community(ctx.db_path)
            if community:
                community_name = community.name
        except Exception:
            community_name = ""

    def _url_for_bound(route_name: str, *, suffix: str = "") -> str:
        return _url_for(ctx.ingress_path, route_name, suffix=suffix)

    legs, current_leg_key = [], ""
    if ctx.db_path is not None:
        try:
            from shareomat.database.community import get_community_key, list_legs
            from shareomat.security.permissions import visible_legs
            legs = visible_legs(current_principal(), list_legs(ctx.db_path))
            current_leg_key = get_community_key(ctx.db_path) or ""
        except Exception:
            legs = []
    from shareomat.web.navigation import ROUTE_PATHS, is_leg_route
    leg_switch_path = ROUTE_PATHS.get(active_route, "/") if is_leg_route(active_route) else "/"

    principal = current_principal()
    installation_admin = principal is None or principal.is_installation_admin or principal.role == "admin"
    readonly_leg = False
    hidden: frozenset[str] = frozenset()
    if not installation_admin and ctx.db_path is not None:
        from shareomat.database.community import current_community_row_id
        from shareomat.database.sqlite import connect
        from shareomat.security.permissions import has_permission
        with connect(ctx.db_path) as conn:
            leg_id = current_community_row_id(conn)
        readonly_leg = is_leg_route(active_route) and principal.leg_roles.get(leg_id) == "read_only"
        if not has_permission(principal, "data.export", leg_id):
            hidden = frozenset({"data_export"})
    nav_groups = nav_groups_for(installation_admin, hidden=hidden)
    nav_group = nav_group_for(active_route)
    nav_group = next((g for g in nav_groups if g.key == nav_group.key),
                     NavGroup(nav_group.key, nav_group.label, nav_group.short_label, nav_group.icon, ()))

    template = _env.get_template(template_name)
    context = dict(
        url_for=_url_for_bound,
        nav_groups=nav_groups,
        nav_group=nav_group,
        readonly_leg=readonly_leg,
        may_export="data_export" not in hidden,
        placeholder_routes=PLACEHOLDER_ROUTES,
        active_route=active_route,
        community_name=community_name,
        legs=legs,
        may_manage_legs=installation_admin,
        current_leg_key=current_leg_key,
        leg_switch_path=leg_switch_path,
        flash_message=flash_message,
        flash_ok=flash_ok,
        warnings=snapshot.get("warnings", []),
        csrf_token=state.csrf_token,
        current_user=current_principal(),
        needs_password_confirm=_needs_password_confirm(),
        ctx=ctx,
    )
    context.update(extra)
    return template.render(**context)
