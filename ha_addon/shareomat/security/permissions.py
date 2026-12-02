# -*- coding: utf-8 -*-
"""
File: shareomat/security/permissions.py

Purpose:
    Role model and the central route -> permission map (E3, step P8c).
    The installation admin holds every permission in every LEG. Everyone
    else has a role per LEG (user_leg_roles): «LEG-Verwaltung» (leg_admin),
    «Abrechnung» (billing) or «Nur lesen» (read_only); permissions of the
    whole installation (system, backups, credentials, LEGs, bank account)
    belong to the installation admin only.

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
    "data.export": "Daten exportieren",
    "automation.manage": "Automatik einstellen und ausführen",
    "system.configure": "System und Automatisierung einstellen",
    "backup.manage": "Sicherungen erstellen und herunterladen",
    "raw_backup.configure": "Rohdatensicherung (Netzwerkspeicher) einstellen",
    "secrets.change": "Zugangsdaten (Token, Passwörter) ändern",
    "legs.manage": "LEGs anlegen und archivieren",
    "users.manage": "Benutzer und Rechte verwalten",
    "account.self": "Eigenes Konto (Passwort, Geräte)",
}

# Permissions only the installation admin has (concept 11.3).
INSTALLATION_PERMISSIONS = frozenset({
    "system.configure", "backup.manage", "raw_backup.configure", "secrets.change", "legs.manage", "users.manage",
    "payment_profile.change",
})
_LEG_BILLING = frozenset({"view", "account.self", "billing.approve", "invoice.manage", "payment.record",
                          "payout.record"})
ROLES = {
    "admin": ("Administrator", frozenset(PERMISSIONS)),
    "leg_admin": ("LEG-Verwaltung", _LEG_BILLING | {"masterdata.edit", "contract.manage", "meterdata.import",
                                                     "data.export", "automation.manage"}),
    "billing": ("Abrechnung", _LEG_BILLING),
    "read_only": ("Nur lesen", frozenset({"view", "account.self"})),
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
    "automation": "automation.manage",
    "external_data": "system.configure",
    "connections": "system.configure",
    "setup": "system.configure",
    "account": "account.self",
}


def required_permission(method: str, route: str, segments: list[str]) -> str:
    """The permission an action needs. Unknown POST routes need the strongest one."""
    if route == "settings" and segments[:1] == ["backup"]:
        return "backup.manage"   # a backup holds all business data: never just "view"
    if route == "data_export":
        return "data.export"     # all values of the LEG in one file: a right of its own (E7), also to look and fetch
    if route == "legs" and method == "POST":
        return "legs.manage"            # a whole LEG: password again, audit log
    if route == "users" and method == "POST":
        return "users.manage"           # accounts and rights: password again, audit log
    if route == "connections" and (segments[:1] == ["credentials"] or segments[1:2] == ["secret"]
                                   or segments[2:3] == ["secret"]):     # also smtp_profile/<id>/secret
        return "secrets.change"         # a password or the credentials file: password again, audit log
    if method != "POST":
        return "account.self" if route == "account" else "view"
    if route == "settings" and segments[:1] == ["raw_backup"]:
        return "raw_backup.configure"   # where the untouched originals go: password again, audit log
    if route == "automation" and segments == ["stop"]:
        return "billing.approve"        # stopping must be quick: no password, everybody who bills may do it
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


def has_permission(principal: Principal | None, permission: str, leg_id: int | None = None) -> bool:
    """Whether `principal` may do `permission` in the LEG `leg_id` (None: the installation)."""
    if principal is None:
        return False
    if principal.is_installation_admin or principal.role == "admin":
        return permission in ROLES["admin"][1]
    if permission in INSTALLATION_PERMISSIONS:
        return False
    if permission == "account.self":
        return True
    role = ROLES.get(principal.leg_roles.get(leg_id, "")) if leg_id is not None else None
    return role is not None and permission in role[1]


def visible_legs(principal: Principal | None, legs: list[dict]) -> list[dict]:
    """The LEGs the principal may open (for the LEG selector)."""
    if principal is None:
        return []
    if principal.is_installation_admin or principal.role == "admin":
        return legs
    return [leg for leg in legs if leg["id"] in principal.leg_roles]
