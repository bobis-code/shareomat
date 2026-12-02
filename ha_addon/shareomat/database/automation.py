# -*- coding: utf-8 -*-
"""
File: shareomat/database/automation.py

Purpose:
    The automation of one LEG (ADR-0031): one independent switch per step
    (create the billing draft, create the documents, send them by e-mail),
    the stop, and the protection against sending twice after a restore or
    from a copy of the database.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * New keys on purpose: the old switches auto_create_billing,
      auto_create_invoices and auto_send_invoices were stored without any
      effect. An old value must never switch something on.
    * The marker file lies in the state folder, not next to the database and
      not in the backup. It holds the id of this installation and, per LEG,
      how many e-mails the automation has started. A database from another
      installation has another id; a restored older one a smaller number.
      Either stops the automation until somebody confirms.
    * Limit: copying or restoring the state folder together with the
      database is not noticed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from shareomat.database.setting_store import read_settings, write_setting
from shareomat.database.sqlite import connect, now_iso

STEP_BILLING = "billing"
STEP_INVOICES = "invoices"
STEP_EMAIL = "email"
STEPS = (STEP_BILLING, STEP_INVOICES, STEP_EMAIL)

EMAIL_OFF = "off"
EMAIL_TEST = "test"
EMAIL_REAL = "real"
EMAIL_MODES = (EMAIL_OFF, EMAIL_TEST, EMAIL_REAL)

MARKER_NAME = "automation-marker.json"
DEFAULT_WAIT_HOURS = 24
MAX_WAIT_HOURS = 168
STOPPED_BY_HAND = "Von Hand angehalten."
STOPPED_BY_RESTORE = "Eine Sicherung wurde wiederhergestellt."

_PREFIX = "automation."
_FIELDS = ("billing", "invoices", "email", "test_address", "from_month", "wait_hours", "installation", "sequence",
           "stopped", "test_round", "notify", "notify_address", "notified")
AUTOMATION_KEYS = frozenset(_PREFIX + name for name in _FIELDS)
_MONTH = re.compile(r"^(20[0-9]{2})-(0[1-9]|1[0-2])$")


class AutomationError(Exception):
    """A setting is refused; the message is shown on the page."""


@dataclass(frozen=True)
class AutomationSettings:
    billing: bool = False
    invoices: bool = False
    email: str = EMAIL_OFF
    test_address: str = ""
    from_month: str = ""                 # "YYYY-MM": months before are never touched
    wait_hours: int = DEFAULT_WAIT_HOURS # between creating a document and really sending it
    installation: str = ""
    sequence: int = 0
    stopped: str = ""                    # why it stands still; "" = it runs
    test_round: int = 0
    notify: bool = False                 # an e-mail to the operator when it stopped by itself
    notify_address: str = ""
    notified: str = ""                   # the stop reason the operator was already told

    @property
    def any_on(self) -> bool:
        return self.billing or self.invoices or self.email != EMAIL_OFF

    def is_on(self, step: str) -> bool:
        return self.email != EMAIL_OFF if step == STEP_EMAIL else bool(getattr(self, step))

    @property
    def first_day(self) -> date | None:
        match = _MONTH.match(self.from_month)
        return date(int(match.group(1)), int(match.group(2)), 1) if match else None


# ── Private helpers ──────────────────────────────────────────────────────────


def _int(raw: str | None, default: int, high: int) -> int:
    return int(raw) if raw is not None and raw.isascii() and raw.isdigit() and int(raw) <= high else default


def _write(db_path: Path, **values) -> None:
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            for name, value in values.items():
                write_setting(conn, _PREFIX + name, str(value), now)


def _read_marker(state_dir: Path) -> dict:
    """{"installation": str, "sequence": {leg key: int}}; {} when there is none or it is unreadable."""
    try:
        data = json.loads((Path(state_dir) / MARKER_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("installation"), str) \
            or not isinstance(data.get("sequence"), dict):
        return {}
    return data


def _write_marker(state_dir: Path, marker: dict) -> None:
    path = Path(state_dir) / MARKER_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with part.open("w", encoding="utf-8") as handle:
        json.dump(marker, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, path)


def _marker_sequence(marker: dict, leg_key: str) -> int:
    value = marker["sequence"].get(leg_key, 0)
    return value if isinstance(value, int) and value >= 0 else 0


# ── Public functions ─────────────────────────────────────────────────────────


def last_closed_month(today: date) -> date:
    """First day of the calendar month before `today`."""
    return (today.replace(day=1) - timedelta(days=1)).replace(day=1)


def get_automation(db_path: Path) -> AutomationSettings:
    """The settings of the current LEG. Anything unreadable counts as off."""
    with connect(db_path) as conn:
        rows = read_settings(conn, sorted(AUTOMATION_KEYS))
    raw = {key[len(_PREFIX):]: row["setting_value"] for key, row in rows.items()}
    email = raw.get("email") or EMAIL_OFF
    return AutomationSettings(
        billing=raw.get("billing") == "1", invoices=raw.get("invoices") == "1",
        email=email if email in EMAIL_MODES else EMAIL_OFF, test_address=raw.get("test_address") or "",
        from_month=raw.get("from_month") or "",
        wait_hours=_int(raw.get("wait_hours"), DEFAULT_WAIT_HOURS, MAX_WAIT_HOURS),
        installation=raw.get("installation") or "", sequence=_int(raw.get("sequence"), 0, 10**9),
        stopped=raw.get("stopped") or "", test_round=_int(raw.get("test_round"), 0, 10**9),
        notify=raw.get("notify") == "1", notify_address=raw.get("notify_address") or "",
        notified=raw.get("notified") or "")


def set_from_month(db_path: Path, month: str, *, today: date) -> None:
    """The first month the automation may touch."""
    if not _MONTH.match(month or ""):
        raise AutomationError("Bitte einen Monat wählen (JJJJ-MM).")
    if date.fromisoformat(month + "-01") > today:
        raise AutomationError("Der erste Monat darf nicht in der Zukunft liegen.")
    _write(db_path, from_month=month)


def switch(db_path: Path, state_dir: Path, leg_key: str, step: str, on: bool, *, today: date) -> None:
    """Switch one of the steps billing/invoices on or off. The steps are independent of each other."""
    if step not in (STEP_BILLING, STEP_INVOICES):
        raise AutomationError("Unbekannter Schritt.")
    if on:
        prepare(db_path, state_dir, leg_key, today=today)
    _write(db_path, **{step: "1" if on else "0"})


def set_email(db_path: Path, state_dir: Path, leg_key: str, mode: str, *, test_address: str, wait_hours: int,
              today: date) -> None:
    """The e-mail step: off, test (everything to one address) or real."""
    from shareomat.core.delivery.mail import valid_address

    if mode not in EMAIL_MODES:
        raise AutomationError("Unbekannte Stellung.")
    test_address = (test_address or "").strip()
    if test_address and not valid_address(test_address):
        raise AutomationError("Die Testadresse ist keine gültige E-Mail-Adresse.")
    if mode == EMAIL_TEST and not test_address:
        raise AutomationError("Für den Test bitte eine Testadresse eintragen.")
    if not 0 <= wait_hours <= MAX_WAIT_HOURS:
        raise AutomationError(f"Die Wartezeit muss zwischen 0 und {MAX_WAIT_HOURS} Stunden liegen.")
    if mode != EMAIL_OFF:
        prepare(db_path, state_dir, leg_key, today=today)
    _write(db_path, email=mode, test_address=test_address, wait_hours=wait_hours)


def set_notify(db_path: Path, on: bool, address: str) -> None:
    """The e-mail to the operator when the automation stopped by itself."""
    from shareomat.core.delivery.mail import valid_address

    address = (address or "").strip()
    if address and not valid_address(address):
        raise AutomationError("Die Adresse ist keine gültige E-Mail-Adresse.")
    if on and not address:
        raise AutomationError("Bitte eine Adresse für die Meldung eintragen.")
    _write(db_path, notify="1" if on else "0", notify_address=address)


def mark_notified(db_path: Path, reason: str) -> None:
    _write(db_path, notified=reason)


def prepare(db_path: Path, state_dir: Path, leg_key: str, *, today: date) -> None:
    """Before the first switch is on: bind the LEG to this installation and set the first month."""
    settings = get_automation(db_path)
    if not settings.installation:
        bind(db_path, state_dir, leg_key)
    if settings.first_day is None:
        _write(db_path, from_month=last_closed_month(today).strftime("%Y-%m"))


def bind(db_path: Path, state_dir: Path, leg_key: str) -> None:
    """This database now belongs to this installation; neither side may be behind the other."""
    marker = _read_marker(state_dir) or {"installation": secrets.token_hex(16), "sequence": {}}
    sequence = max(get_automation(db_path).sequence, _marker_sequence(marker, leg_key))
    marker["sequence"][leg_key] = sequence
    _write_marker(state_dir, marker)
    _write(db_path, installation=marker["installation"], sequence=sequence)


def binding_problem(db_path: Path, state_dir: Path, leg_key: str) -> str:
    """Why this database must not act by itself here, or ""."""
    settings = get_automation(db_path)
    marker = _read_marker(state_dir)
    if not marker or marker["installation"] != settings.installation:
        return ("Die Datenbank stammt von einer anderen Installation, oder die Kennung dieser Installation fehlt. Auf "
                "dem anderen Rechner könnte die Automatik auch laufen.")
    if settings.sequence < _marker_sequence(marker, leg_key):
        return "Die Datenbank ist älter als der letzte automatische Versand (zurückgespielter Stand)."
    return ""


def next_sequence(db_path: Path, state_dir: Path, leg_key: str) -> int:
    """Count one e-mail that is about to be sent, in the database first and then in the marker file."""
    number = get_automation(db_path).sequence + 1
    _write(db_path, sequence=number)
    marker = _read_marker(state_dir)
    if not marker:
        raise AutomationError("Die Kennung dieser Installation fehlt.")
    marker["sequence"][leg_key] = number
    _write_marker(state_dir, marker)
    return number


def stop(db_path: Path, reason: str) -> None:
    """Stand still until somebody resumes; the switches stay as they are."""
    _write(db_path, stopped=reason)


def resume(db_path: Path, state_dir: Path, leg_key: str) -> None:
    """Go on after a stop; the database counts as the one of this installation from now on."""
    bind(db_path, state_dir, leg_key)
    _write(db_path, stopped="", notified="")


def new_test_round(db_path: Path) -> int:
    """Send every test e-mail once more."""
    number = get_automation(db_path).test_round + 1
    _write(db_path, test_round=number)
    return number


def stop_all_after_restore(conn) -> None:
    """On a restored database copy (plain connection): every LEG that ever used the automation stands still."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "community_settings" not in tables:
        return
    now = now_iso()
    for (community_id,) in conn.execute("SELECT DISTINCT community_id FROM community_settings "
                                        "WHERE setting_key LIKE 'automation.%'").fetchall():
        conn.execute(
            "INSERT INTO community_settings (community_id, setting_key, setting_value, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(community_id, setting_key) DO UPDATE SET setting_value = excluded.setting_value, "
            "updated_at = excluded.updated_at", (community_id, _PREFIX + "stopped", STOPPED_BY_RESTORE, now))
