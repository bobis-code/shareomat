# -*- coding: utf-8 -*-
"""
File: shareomat/database/smtp_profiles.py

Purpose:
    E-mail senders per LEG (E5, step P8e): further named SMTP profiles next
    to the installation's own SMTP connection (the standard profile), and the
    choice of profile per LEG. One function answers which mailbox a LEG sends
    from: sender_for_current_leg().

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * The standard profile is the SMTP connection of the installation, as
      before (add-on option, configuration file or "Verbindungen"). A LEG
      without a choice sends from it, so an installation with one LEG and no
      profile behaves exactly as before.
    * A further profile lives in installation_settings
      (smtp_profile.<id>.<field>); its password in the secret store
      (smtp.password.<id>), never in the database. Several LEGs may use the
      same profile.
    * The choice of a LEG is the LEG setting smtp_profile ("" = standard).
      A profile in use can't be deleted. A LEG whose profile is missing sends
      nothing (never silently from another mailbox).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

from shareomat.config import RuntimeConfig, SmtpConfig
from shareomat.database.setting_keys import SMTP_PROFILE_FIELDS, SMTP_PROFILE_ID, smtp_profile_key
from shareomat.database.setting_store import delete_settings, read_setting, write_setting
from shareomat.database.sqlite import connect, now_iso
from shareomat.secret_store import SecretStore, resolve, smtp_profile_password_key, store_path

LEG_SETTING = "smtp_profile"
STANDARD = ""
STANDARD_LABEL = "Standardprofil der Installation"
_ID_NUMBER = re.compile(r"smtp-([0-9]+)")


class SmtpProfileError(ValueError):
    """A profile can't be saved, chosen or deleted; the message is shown on the page."""


@dataclass(frozen=True)
class SmtpProfile:
    id: str
    name: str
    config: SmtpConfig          # without password


@dataclass(frozen=True)
class MailSender:
    """The mailbox a LEG sends from: the config (with password) and a label for the page."""
    config: SmtpConfig
    profile_id: str
    label: str

    @property
    def shown(self) -> str:
        """«Name <adresse> (Profil)» for the preview; never the password."""
        address = self.config.from_address or "keine Absenderadresse"
        name = f"{self.config.from_name} " if self.config.from_name else ""
        return f"{name}<{address}> ({self.label})"


# ── Private helpers ──────────────────────────────────────────────────────────


def _typed(name: str, raw: str):
    if name == "enabled":
        return raw == "1"
    if name == "port":
        return int(raw)
    return raw


def _rows(conn) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for row in conn.execute("SELECT setting_key, setting_value FROM installation_settings "
                            "WHERE setting_key LIKE 'smtp_profile.%'"):
        _, profile_id, name = row["setting_key"].split(".", 2)
        if SMTP_PROFILE_ID.fullmatch(profile_id) and name in SMTP_PROFILE_FIELDS:
            found.setdefault(profile_id, {})[name] = row["setting_value"] or ""
    return found


def _profile(profile_id: str, values: dict[str, str]) -> SmtpProfile:
    config_values = {n: _typed(n, values[n]) for n in SMTP_PROFILE_FIELDS if n != "name" and n in values}
    return SmtpProfile(profile_id, values.get("name", profile_id), replace(SmtpConfig(), **config_values))


def _next_id(existing) -> str:
    """The next free id (a deleted profile's id may come again: its settings and password are gone with it)."""
    numbers = [int(m.group(1)) for m in (_ID_NUMBER.fullmatch(i) for i in existing) if m]
    return f"smtp-{max(numbers, default=0) + 1:02d}"


def _legs_using(conn, profile_id: str) -> list[str]:
    return [r["key"] for r in conn.execute(
        "SELECT c.key FROM community_settings s JOIN communities c ON c.id = s.community_id "
        "WHERE s.setting_key = ? AND s.setting_value = ? ORDER BY c.id", (LEG_SETTING, profile_id))]


# ── Public functions ─────────────────────────────────────────────────────────


def list_profiles(db_path: Path) -> list[SmtpProfile]:
    """The further profiles of the installation, by id (the standard profile is not among them)."""
    with connect(db_path) as conn:
        rows = _rows(conn)
    return [_profile(profile_id, rows[profile_id]) for profile_id in sorted(rows)]


def get_profile(db_path: Path, profile_id: str) -> SmtpProfile | None:
    return next((p for p in list_profiles(db_path) if p.id == profile_id), None)


def save_profile(db_path: Path, profile_id: str | None, name: str, values: dict) -> str:
    """Create (profile_id None) or change a profile; returns its id. Validated like the SMTP connection."""
    from shareomat.database.connection_settings import ConnectionSettingsError, _validate

    name = (name or "").strip()
    if not name:
        raise SmtpProfileError("Bitte einen Namen für das Absenderprofil angeben.")
    complete = {n: getattr(SmtpConfig(), n) for n in SMTP_PROFILE_FIELDS if n != "name"}
    complete.update(values)
    try:
        _validate("smtp", complete)
    except ConnectionSettingsError as exc:
        raise SmtpProfileError(str(exc)) from exc
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            existing = _rows(conn)
            if profile_id is None:
                profile_id = _next_id(existing)
            elif profile_id not in existing:
                raise SmtpProfileError("Dieses Absenderprofil gibt es nicht.")
            if any(v.get("name", "").strip().casefold() == name.casefold()
                   for other, v in existing.items() if other != profile_id):
                raise SmtpProfileError("Ein Absenderprofil mit diesem Namen gibt es schon.")
            write_setting(conn, smtp_profile_key(profile_id, "name"), name, now)
            for field, value in complete.items():
                text = ("1" if value else "0") if field == "enabled" else str(value)
                write_setting(conn, smtp_profile_key(profile_id, field), text, now)
    return profile_id


def delete_profile(db_path: Path, profile_id: str) -> None:
    """Delete a profile and its password; refused while a LEG uses it."""
    with connect(db_path) as conn:
        with conn:
            if profile_id not in _rows(conn):
                raise SmtpProfileError("Dieses Absenderprofil gibt es nicht.")
            users = _legs_using(conn, profile_id)
            if users:
                raise SmtpProfileError(f"Das Profil wird noch verwendet ({', '.join(users)}). "
                                       "Zuerst diesen LEGs ein anderes Profil geben.")
            delete_settings(conn, [smtp_profile_key(profile_id, f) for f in SMTP_PROFILE_FIELDS])
    SecretStore(store_path(db_path)).delete(smtp_profile_password_key(profile_id))


def legs_using(db_path: Path, profile_id: str) -> list[str]:
    with connect(db_path) as conn:
        return _legs_using(conn, profile_id)


def leg_profile_id(db_path: Path) -> str:
    """The profile chosen for the current LEG ("" = standard profile)."""
    with connect(db_path) as conn:
        return (read_setting(conn, LEG_SETTING) or "").strip()


def choose_leg_profile(db_path: Path, profile_id: str) -> None:
    """Choose the profile of the current LEG ("" = standard profile)."""
    profile_id = (profile_id or "").strip()
    with connect(db_path) as conn:
        with conn:
            if profile_id and profile_id not in _rows(conn):
                raise SmtpProfileError("Dieses Absenderprofil gibt es nicht.")
            write_setting(conn, LEG_SETTING, profile_id, now_iso())


def sender_for_current_leg(db_path: Path | None, runtime: RuntimeConfig | None) -> MailSender:
    """The mailbox the current LEG sends from (standard profile unless the LEG chose another one)."""
    standard = runtime.smtp if runtime is not None else SmtpConfig()
    if db_path is None:
        return MailSender(standard, STANDARD, STANDARD_LABEL)
    profile_id = leg_profile_id(db_path)
    if not profile_id:
        return MailSender(standard, STANDARD, STANDARD_LABEL)
    profile = get_profile(db_path, profile_id)
    if profile is None:
        # Never fall back to another mailbox: the LEG sends nothing until it gets a profile again.
        return MailSender(SmtpConfig(), profile_id, f"Profil {profile_id} fehlt")
    password, _ = resolve(db_path, smtp_profile_password_key(profile_id))
    return MailSender(replace(profile.config, password=password), profile_id, f"Profil «{profile.name}»")
