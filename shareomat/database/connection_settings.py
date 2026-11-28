# -*- coding: utf-8 -*-
"""
File: shareomat/database/connection_settings.py

Purpose:
    Connections set up in the web UI (step P7, concept 14.6): the outgoing
    mailbox (SMTP), the Swisseldex mailbox and the MQTT broker. Settings go
    into installation_settings / community_settings, passwords into the
    secret store (shareomat.secret_store), never into the database.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Order (operator's decision 28.11.2026): a section from the add-on
    options or the configuration file wins over the web UI. A section counts
    as set there when it is switched on or names a user; the add-on writes
    every section with its defaults, and a switched-off, empty section is no
    setting of the operator. A section that is set there is shown with its
    origin and can't be changed here; otherwise the web UI values apply.

    SMTP takes effect at once (every e-mail reads the current settings);
    Swisseldex and MQTT connect at startup and need a restart.
"""

from __future__ import annotations

from dataclasses import fields, replace
from pathlib import Path

from shareomat.config import (
    MqttConfig,
    RuntimeConfig,
    SMTP_SECURITY_MODES,
    SmtpConfig,
    SwisseldexConfig,
)
from shareomat.database.setting_store import read_settings, write_setting
from shareomat.database.sqlite import connect, now_iso
from shareomat.secret_store import (
    MQTT_PASSWORD,
    SMTP_PASSWORD,
    SWISSELDEX_PASSWORD,
    SecretStore,
    SecretStoreError,
    resolve,
    store_path,
)

# section -> (config class, editable fields, secret key)
SECTIONS: dict[str, tuple[type, tuple[str, ...], str]] = {
    "smtp": (SmtpConfig, ("enabled", "host", "port", "security", "username", "from_address", "from_name"),
             SMTP_PASSWORD),
    "swisseldex": (SwisseldexConfig, ("enabled", "host", "port", "username"), SWISSELDEX_PASSWORD),
    "mqtt": (MqttConfig, ("enabled", "broker", "port", "username", "topic_prefix", "tls_enabled"), MQTT_PASSWORD),
}
RESTART_NEEDED = frozenset({"swisseldex", "mqtt"})


class ConnectionSettingsError(ValueError):
    """A value can't be stored; the message is shown on the page."""


# ── Private helpers ──────────────────────────────────────────────────────────


def setting_key(section: str, name: str) -> str:
    return f"connection.{section}.{name}"


def all_setting_keys() -> frozenset[str]:
    return frozenset(setting_key(section, name) for section, (_, names, _) in SECTIONS.items() for name in names)


def _typed(config_class: type, name: str, raw: str):
    kind = {f.name: f.type for f in fields(config_class)}[name]
    if kind in (bool, "bool"):
        return raw == "1"
    if kind in (int, "int"):
        return int(raw)
    return raw


def _text(config_class: type, name: str, value) -> str:
    kind = {f.name: f.type for f in fields(config_class)}[name]
    if kind in (bool, "bool"):
        return "1" if value else "0"
    return str(value)


def _validate(section: str, values: dict) -> None:
    port = values.get("port")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConnectionSettingsError("Der Port muss eine Zahl zwischen 1 und 65535 sein.")
    host_field = "broker" if section == "mqtt" else "host"
    host = str(values.get(host_field, "")).strip()
    if values.get("enabled") and not host:
        raise ConnectionSettingsError("Ohne Server lässt sich die Verbindung nicht einschalten.")
    if any(ch.isspace() or ch in "/\\@" for ch in host):
        raise ConnectionSettingsError("Der Servername enthält unerlaubte Zeichen.")
    if section == "smtp":
        if values.get("security") not in SMTP_SECURITY_MODES:
            raise ConnectionSettingsError("Unbekannte Verschlüsselung.")
        if values.get("enabled") and "@" not in str(values.get("from_address", "")):
            raise ConnectionSettingsError("Bitte eine gültige Absenderadresse angeben.")


# ── Public functions ─────────────────────────────────────────────────────────


def stored_section(db_path: Path, section: str) -> dict | None:
    """The values saved in the web UI for a section (typed), or None if nothing was saved."""
    config_class, names, _ = SECTIONS[section]
    with connect(db_path) as conn:
        rows = read_settings(conn, [setting_key(section, n) for n in names])
    if not rows:
        return None
    values = {}
    for name in names:
        row = rows.get(setting_key(section, name))
        if row is not None and row["setting_value"] is not None:
            values[name] = _typed(config_class, name, row["setting_value"])
    return values


def save_section(db_path: Path, section: str, values: dict) -> None:
    """Validate and store the values of one section (no secret here)."""
    config_class, names, _ = SECTIONS[section]
    unknown = set(values) - set(names)
    if unknown:
        raise ConnectionSettingsError(f"Unbekannte Felder: {', '.join(sorted(unknown))}")
    complete = {name: getattr(config_class(), name) for name in names}
    complete.update(values)
    _validate(section, complete)
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            for name in names:
                write_setting(conn, setting_key(section, name), _text(config_class, name, complete[name]), now)


def section_from_options(runtime: RuntimeConfig, section: str) -> bool:
    """Whether the add-on options / configuration file set this section (then the web UI can't change it)."""
    return section in runtime.provided_sections


def effective_runtime(db_path: Path, runtime: RuntimeConfig) -> RuntimeConfig:
    """`runtime` with every section not set by the options/configuration file taken from the web UI."""
    changes = {}
    for section, (config_class, names, secret) in SECTIONS.items():
        if section_from_options(runtime, section):
            continue
        stored = stored_section(db_path, section)
        if stored is None:
            continue
        password, _ = resolve(db_path, secret)
        changes[section] = replace(getattr(runtime, section), **stored, password=password)
    return replace(runtime, **changes) if changes else runtime


def secret_is_set(db_path: Path, section: str) -> tuple[bool, str]:
    """(set?, source) of the password of a section; the value never leaves this module."""
    value, source = resolve(db_path, SECTIONS[section][2])
    return bool(value), source


def set_secret(db_path: Path, section: str, value: str) -> None:
    try:
        SecretStore(store_path(db_path)).set(SECTIONS[section][2], value)
    except SecretStoreError as exc:
        raise ConnectionSettingsError(str(exc)) from exc


def delete_secret(db_path: Path, section: str) -> bool:
    return SecretStore(store_path(db_path)).delete(SECTIONS[section][2])
