# -*- coding: utf-8 -*-
"""
File: shareomat/database/setting_keys.py

Purpose:
    The one list of setting keys Shareomat knows, and where each one lives
    since schema 19: installation_settings (one per installation) or
    community_settings (one per LEG). A key that is not on this list is
    refused on write; secrets are never a setting (ADR-0012 pt. 10).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The schema-19 migration (shareomat.database.migration19) uses the same
    list to move the rows of the old `settings` table, so a key always ends
    up where the code reads it.
"""

from __future__ import annotations

import re

from shareomat.core.email_templates import TEMPLATE_SPECS

SCOPE_INSTALLATION = "installation"
SCOPE_COMMUNITY = "community"
SCOPE_RETIRED = "retired"
SCOPE_SECRET = "secret"

# Write-once backup of the Swisseldex originals (ADR-0010): one network storage per installation.
# Connections set up in the web UI (shareomat.database.connection_settings, P7): SMTP and MQTT per
# installation, the Swisseldex account per LEG (E4).
_CONNECTION_FIELDS = {
    "smtp": ("enabled", "host", "port", "security", "username", "from_address", "from_name"),
    "mqtt": ("enabled", "broker", "port", "username", "topic_prefix", "tls_enabled"),
    "swisseldex": ("enabled", "host", "port", "username"),
}
INSTALLATION_KEYS = frozenset({"raw_backup_mode", "raw_backup_mount", "raw_backup_subdir",
                               # The automatic backup (ADR-0026, shareomat.database.auto_backup).
                               "auto_backup_enabled", "auto_backup_hour", "auto_backup_keep", "auto_backup_last_run"}
                              | {f"connection.{s}.{n}" for s in ("smtp", "mqtt") for n in _CONNECTION_FIELDS[s]})

# Further e-mail senders (E5, shareomat.database.smtp_profiles): smtp_profile.<id>.<field>, per installation.
SMTP_PROFILE_FIELDS = ("name", "enabled", "host", "port", "security", "username", "from_address", "from_name")
SMTP_PROFILE_ID = re.compile(r"smtp-[0-9]{2,}")
_SMTP_PROFILE_KEY = re.compile(r"smtp_profile\.(smtp-[0-9]{2,})\.(" + "|".join(SMTP_PROFILE_FIELDS) + ")")


def smtp_profile_key(profile_id: str, field: str) -> str:
    key = f"smtp_profile.{profile_id}.{field}"
    if not _SMTP_PROFILE_KEY.fullmatch(key):
        raise ValueError(f"Ungültiges Absenderprofil-Feld: {key!r}")
    return key


_COMMUNITY_FIXED_KEYS = frozenset({
    # OperationSettings of the LEG: automation switches (E8) and the HT/NT window.
    "auto_create_billing", "auto_create_invoices", "auto_send_invoices",
    "peak_start_hour", "peak_end_hour", "peak_weekdays_only",
    # Contract master data (shareomat.database.contract_settings).
    "contract_representative_name", "contract_representative_address_line",
    "contract_representative_postal_code", "contract_representative_city",
    "contract_representative_email", "contract_grid_operator", "contract_distribution_method",
    # Payment profile of the invoices (shareomat.database.invoicing).
    "invoice_payment_profile", "invoice_payment_profile_confirmed",
    # Swisseldex schedule (one account per LEG, E4) and the municipality for ElCom tariffs.
    "swisseldex_auto_sync", "swisseldex_sync_interval_hours", "municipality_bfs_number",
    *(f"connection.swisseldex.{n}" for n in _CONNECTION_FIELDS["swisseldex"]),
    # The e-mail sender of the LEG (E5): "" = the standard profile of the installation.
    "smtp_profile",
    # The automation of the LEG (ADR-0031, shareomat.database.automation).
    *(f"automation.{n}" for n in ("billing", "invoices", "email", "test_address", "from_month", "wait_hours",
                                  "installation", "sequence", "stopped", "test_round", "notify", "notify_address",
                                  "notified")),
})

# Settings of the CSV path, removed in 0.6.34 (ADR-0012 pt. 8): not taken over by the migration.
RETIRED_KEYS = frozenset({
    "archive_processed", "auto_scan_enabled", "cron_schedule", "meter_data_source",
    "scan_interval_seconds", "unknown_meter_policy",
})

# Stored as a setting until 0.6.34; lives in the secret store since 0.6.35 (shareomat.secret_store).
SECRET_KEYS = frozenset({"entsoe_api_token"})


def _email_template_keys() -> frozenset[str]:
    keys = set()
    for kind in TEMPLATE_SPECS:
        keys.add(f"email_template.{kind}.subject")
        keys.add(f"email_template.{kind}.body")
    return frozenset(keys)


COMMUNITY_KEYS = _COMMUNITY_FIXED_KEYS | _email_template_keys()


def scope_of(key: str) -> str | None:
    """Where a key lives (SCOPE_*), or None for a key Shareomat does not know."""
    if key in INSTALLATION_KEYS or _SMTP_PROFILE_KEY.fullmatch(key or ""):
        return SCOPE_INSTALLATION
    if key in COMMUNITY_KEYS:
        return SCOPE_COMMUNITY
    if key in RETIRED_KEYS:
        return SCOPE_RETIRED
    if key in SECRET_KEYS:
        return SCOPE_SECRET
    return None
