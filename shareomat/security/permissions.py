# -*- coding: utf-8 -*-
"""
File: shareomat/security/permissions.py

Purpose:
    Role model and the central route -> permission map. Prepared for
    several users and roles; for now there is one role, "admin", which
    holds every permission.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The web server asks `allowed(principal, method, route, segments)` for
    EVERY request after login (pages, downloads, prints, uploads,
    actions). Adding a role later means: add it to ROLES with its
    permission set — no change to the login or the server.
"""

from __future__ import annotations

from shareomat.security.context import Principal

PERMISSIONS = {
    "view": "Ansehen",
    "billing.approve": "Abrechnungen berechnen und freigeben",
    "invoice.manage": "Belege erstellen, versenden, stornieren, mahnen",
    "payment.record": "Zahlungseingänge und Rückerstattungen erfassen",
    "payout.record": "Auszahlungen erfassen",
    "payment_profile.change": "Bankkonto ändern",
    "meterdata.import": "Messdaten hochladen und verarbeiten",
    "masterdata.edit": "Gemeinschaft, Teilnehmer, Messpunkte, Tarife bearbeiten",
    "contract.manage": "Vertrag bearbeiten und veröffentlichen",
    "system.configure": "System und Automatisierung einstellen",
    "backup.manage": "Sicherungen erstellen und herunterladen",
    "raw_backup.configure": "Rohdatensicherung (Netzwerkspeicher) einstellen",
    "secrets.change": "Zugangsdaten (Token, Passwörter) ändern",
    "account.self": "Eigenes Konto (Passwort, Geräte)",
}

ROLES = {
    "admin": ("Administrator", frozenset(PERMISSIONS)),
}

_POST_PERMISSIONS = {
    "billing": "billing.approve",
    "meter_data": "meterdata.import",
    "community": "masterdata.edit",
    "participants": "masterdata.edit",
    "meters": "masterdata.edit",
    "live_energy": "masterdata.edit",
    "tariffs": "masterdata.edit",
    "contract": "contract.manage",
    "checklist": "contract.manage",
    "email_templates": "masterdata.edit",
    "settings": "system.configure",
    "automation": "system.configure",
    "external_data": "system.configure",
    "connections": "system.configure",
    "setup": "system.configure",
    "account": "account.self",
}


def required_permission(method: str, route: str, segments: list[str]) -> str:
    """The permission an action needs. Unknown POST routes need the strongest one."""
    if route == "settings" and segments[:1] == ["backup"]:
        return "backup.manage"   # a backup holds all business data: never just "view"
    if route == "connections" and (segments[:1] == ["credentials"] or segments[1:2] == ["secret"]):
        return "secrets.change"         # a password or the credentials file: password again, audit log
    if method != "POST":
        return "account.self" if route == "account" else "view"
    if route == "settings" and segments[:1] == ["raw_backup"]:
        return "raw_backup.configure"   # where the untouched originals go: password again, audit log
    if route == "external_data" and segments[:1] == ["entsoe_token"]:
        return "secrets.change"         # a secret: password again, audit log without the value
    if route == "invoices":
        if segments[:1] == ["settings"]:
            return "payment_profile.change"
        action = segments[1] if len(segments) == 2 else ""
        if action in ("payment", "refund"):
            return "payment.record"
        if action == "payout":
            return "payout.record"
        return "invoice.manage"
    return _POST_PERMISSIONS.get(route, "system.configure")


def has_permission(principal: Principal | None, permission: str) -> bool:
    if principal is None:
        return False
    role = ROLES.get(principal.role)
    return role is not None and permission in role[1]
