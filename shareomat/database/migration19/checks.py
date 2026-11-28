# -*- coding: utf-8 -*-
"""
File: shareomat/database/migration19/checks.py

Purpose:
    Check a schema-18 file before it is migrated: integrity, single LEG,
    prices (tariffs against contract versions, per day of every run) and the
    special states the report has to name (concept 19.3/19.4).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Reads only. The price check repeats the rule schema 18 used to pick a
    tariff for a day (shareomat.database.tariffs.get_tariff_for_date before
    schema 19) and compares it with the contract version schema 19 uses:
    a run whose billed days would get another price stops the migration.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from shareomat.database.migration19.report import HARD, INFO, SOFT, Finding, finding
from shareomat.database.migration19.rules import split_meter_ids
from shareomat.database.setting_keys import SCOPE_COMMUNITY, SCOPE_INSTALLATION, SCOPE_RETIRED, SCOPE_SECRET, scope_of

DROPPED_TABLES = ("tariffs", "settings", "settlement_cycle_records", "consumption_forecasts",
                  "day_ahead_prices", "price_forecasts")

_PRICE_FIELDS = ("local_rate_chf_kwh", "local_rate_nt_chf_kwh", "feed_in_rate_chf_kwh", "feed_in_rate_nt_chf_kwh",
                 "admin_fee_chf_kwh")
_BILLED_STATUSES = ("draft", "released")


# ── Private helpers ──────────────────────────────────────────────────────────


def _same_amount(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except InvalidOperation:
        return str(a) == str(b)


def _is_zero(value) -> bool:
    return value is None or _same_amount(value, "0")


def _days(start: str, end: str):
    day, last = date.fromisoformat(start), date.fromisoformat(end)
    while day <= last:
        yield day
        day += timedelta(days=1)


def _old_tariff_for_day(tariffs: list, day: str):
    """Schema 18: the active tariff covering the day, latest valid_from wins, then the highest id."""
    matching = [t for t in tariffs if t["active"] == 1 and t["valid_from"] <= day
                and (t["valid_until"] is None or t["valid_until"] >= day)]
    matching.sort(key=lambda t: (t["valid_from"], t["id"]), reverse=True)
    return matching[0] if matching else None


def _version_for_day(versions: list, day: str):
    """Schema 19: the published version covering the day, latest valid_from wins."""
    matching = [v for v in versions if v["status"] == "published" and v["valid_from"] is not None
                and v["valid_from"] <= day and (v["valid_until"] is None or v["valid_until"] >= day)]
    matching.sort(key=lambda v: v["valid_from"], reverse=True)
    return matching[0] if matching else None


def _check_structure(conn: sqlite3.Connection) -> list[Finding]:
    out = []
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        out.append(finding("old_integrity", HARD, "Die bisherige Datenbank besteht die Integritätsprüfung nicht."))
    broken = conn.execute("PRAGMA foreign_key_check").fetchall()
    if broken:
        tables = sorted({r[0] for r in broken})
        out.append(finding("old_foreign_keys", HARD,
                           f"Verweise ohne Ziel in der bisherigen Datenbank (Tabellen: {', '.join(tables)}).",
                           ids=[r[1] for r in broken]))
    legs = conn.execute("SELECT id FROM communities ORDER BY id").fetchall()
    if len(legs) > 1:
        out.append(finding("several_legs", HARD, "Schema 18 kennt nur eine LEG, die Datenbank enthält mehrere.",
                           table="communities", ids=[r[0] for r in legs]))
    other = conn.execute(
        "SELECT m.id FROM meters m JOIN participants p ON p.id = m.participant_id "
        "WHERE p.community_id != m.community_id").fetchall()
    if other:
        out.append(finding("meter_participant_other_leg", HARD,
                           "Messpunkt einem Teilnehmer einer anderen LEG zugeordnet.", table="meters",
                           ids=[r[0] for r in other]))
    mismatch = conn.execute(
        "SELECT pc.id FROM participant_contract pc JOIN memberships m ON m.id = pc.membership_id "
        "WHERE pc.participant_id != m.participant_id").fetchall()
    if mismatch:
        out.append(finding("contract_participant_mismatch", HARD,
                           "Vertragszuordnung und Mitgliedschaft nennen verschiedene Teilnehmer.",
                           table="participant_contract", ids=[r[0] for r in mismatch]))
    duplicate = conn.execute(
        "SELECT MIN(id) FROM billing_records GROUP BY billing_run_id, participant_id HAVING COUNT(*) > 1").fetchall()
    if duplicate:
        out.append(finding("record_duplicate", HARD, "Ein Teilnehmer steht in einem Lauf mehrfach.",
                           table="billing_records", ids=[r[0] for r in duplicate]))
    return out


def _check_prices(conn: sqlite3.Connection) -> list[Finding]:
    out = []
    tariffs = [dict(r) for r in conn.execute("SELECT * FROM tariffs ORDER BY id")]
    by_id = {t["id"]: t for t in tariffs}
    versions = [dict(r) for r in conn.execute("SELECT * FROM contract_versions ORDER BY id")]

    differs, validity, missing = [], [], []
    for version in versions:
        if version["tariff_id"] is None:
            continue
        tariff = by_id.get(version["tariff_id"])
        if tariff is None:
            missing.append(version["id"])
            continue
        if not all(_same_amount(version[f], tariff[f]) for f in _PRICE_FIELDS) \
                or (version["rate_mode"] or "flat") != (tariff["rate_mode"] or "flat"):
            differs.append(version["id"])
        if version["status"] == "published" and (version["valid_from"], version["valid_until"]) != \
                (tariff["valid_from"], tariff["valid_until"]):
            validity.append(version["id"])
    if missing:
        out.append(finding("tariff_missing", HARD, "Vertragsversion verweist auf einen Tarif, den es nicht gibt.",
                           table="contract_versions", ids=missing))
    if differs:
        out.append(finding("tariff_price_differs", HARD,
                           "Tarifpreis ungleich dem Preis der Vertragsversion. Schema 19 rechnet nur noch mit dem "
                           "Vertragspreis, die Abrechnung würde sich ändern.", table="contract_versions", ids=differs))
    if validity:
        out.append(finding("tariff_validity_differs", HARD,
                           "Gültigkeit des Tarifs ungleich der Gültigkeit der Vertragsversion.",
                           table="contract_versions", ids=validity))

    referenced = {v["tariff_id"] for v in versions if v["tariff_id"] is not None}
    unreferenced = [t["id"] for t in tariffs if t["id"] not in referenced]
    if unreferenced:
        out.append(finding("tariff_without_contract", SOFT,
                           "Tarif ohne Vertragsversion (B3): nicht übernommen, bleibt in der Sicherung vor der "
                           "Migration. Der Preis kommt nur noch aus dem Vertrag.", table="tariffs", ids=unreferenced))
    grid = [t["id"] for t in tariffs if not _is_zero(t["grid_rate_chf_kwh"])]
    if grid:
        out.append(finding("grid_rate_dropped", SOFT,
                           "Netztarif (nur Kontrollwert, nie verrechnet) wird nicht mehr geführt.",
                           table="tariffs", ids=grid))
    reduction = [v["id"] for v in versions
                 if not _is_zero(v["price_reduction_chf_kwh"]) or not _is_zero(v["price_reduction_nt_chf_kwh"])]
    if reduction:
        out.append(finding("price_reduction_dropped", SOFT,
                           "Preisabschlag der Vertragsversion wird nicht mehr geführt; er steht im Vertragstext.",
                           table="contract_versions", ids=reduction))
    assignment_tariff = conn.execute(
        "SELECT pc.id FROM participant_contract pc JOIN contract_versions v ON v.id = pc.contract_version_id "
        "WHERE pc.tariff_id IS NOT NULL AND (v.tariff_id IS NULL OR pc.tariff_id != v.tariff_id)").fetchall()
    if assignment_tariff:
        out.append(finding("assignment_tariff_differs", SOFT,
                           "Vertragszuordnung mit eigenem Tarif; die Abrechnung nahm immer den Tarif des Tages.",
                           table="participant_contract", ids=[r[0] for r in assignment_tariff]))

    contract_mode = any(v["status"] in ("published", "withdrawn") for v in versions)
    runs = [dict(r) for r in conn.execute(
        "SELECT r.id, r.status, r.local_rate_chf_kwh, r.feed_in_rate_chf_kwh, r.grid_rate_chf_kwh, "
        "bp.period_start, bp.period_end FROM billing_runs r JOIN billing_periods bp ON bp.id = r.billing_period_id "
        "ORDER BY r.id")]
    billed = [r for r in runs if r["status"] in _BILLED_STATUSES]
    if billed and not contract_mode:
        out.append(finding("billing_without_contract", HARD,
                           "Abrechnungsläufe ohne veröffentlichten Vertrag: Schema 19 hat dafür keinen Preis.",
                           table="billing_runs", ids=[r["id"] for r in billed]))
        return out

    price_differs, header_differs, cancelled_differs = [], [], []
    for run in runs:
        first_version = None
        run_differs = False
        for day in _days(run["period_start"], run["period_end"]):
            text = day.isoformat()
            version = _version_for_day(versions, text)
            if version is None:
                continue
            first_version = first_version or version
            old = _old_tariff_for_day(tariffs, text)
            if old is None or old["id"] != version["tariff_id"]:
                run_differs = True
        if run_differs:
            (price_differs if run["status"] in _BILLED_STATUSES else cancelled_differs).append(run["id"])
        if run["status"] in _BILLED_STATUSES and first_version is not None and not (
                _same_amount(run["local_rate_chf_kwh"], first_version["local_rate_chf_kwh"])
                and _same_amount(run["feed_in_rate_chf_kwh"], first_version["feed_in_rate_chf_kwh"])):
            header_differs.append(run["id"])
    if price_differs:
        out.append(finding("run_price_differs", HARD,
                           "Lauf mit Tagen, an denen Schema 18 einen anderen Tarif nahm als den Vertragspreis.",
                           table="billing_runs", ids=price_differs))
    if cancelled_differs:
        out.append(finding("cancelled_run_price_differs", SOFT,
                           "Stornierter Lauf mit Tagen ausserhalb des Vertragspreises; übernommen wie gespeichert.",
                           table="billing_runs", ids=cancelled_differs))
    if header_differs:
        out.append(finding("run_header_price_differs", SOFT,
                           "Kopfpreis des Laufs ungleich dem ersten Vertragsabschnitt (nur Anzeige, B11).",
                           table="billing_runs", ids=header_differs))
    grid_runs = [r["id"] for r in runs if not _is_zero(r["grid_rate_chf_kwh"])]
    if grid_runs:
        out.append(finding("run_grid_rate_dropped", SOFT, "Netztarif im Kopf des Laufs wird nicht mehr geführt.",
                           table="billing_runs", ids=grid_runs))
    return out


def _check_states(conn: sqlite3.Connection) -> list[Finding]:
    out = []

    def ids(sql: str) -> list:
        return [r[0] for r in conn.execute(sql)]

    validity = ids("SELECT id FROM participants WHERE valid_from IS NOT NULL OR valid_until IS NOT NULL")
    if validity:
        out.append(finding("participant_validity_dropped", SOFT,
                           "Gültigkeit am Teilnehmer wird nicht mehr geführt (Mitgliedschaft und Zuordnung).",
                           table="participants", ids=validity))
    inactive_p = ids("SELECT id FROM participants WHERE active = 0")
    if inactive_p:
        out.append(finding("inactive_participant", INFO,
                           "Inaktiver Teilnehmer: archiviert, seine Messpunkte ohne Zuordnung (wie bisher an "
                           "keinem Tag abgerechnet).", table="participants", ids=inactive_p))
    inactive_m = ids("SELECT id FROM meters WHERE active = 0")
    if inactive_m:
        out.append(finding("inactive_meter", INFO, "Inaktiver Messpunkt: archiviert, ohne Zuordnung.",
                           table="meters", ids=inactive_m))
    of_inactive = ids("SELECT m.id FROM meters m JOIN participants p ON p.id = m.participant_id "
                      "WHERE m.active = 1 AND p.active = 0")
    if of_inactive:
        out.append(finding("meter_of_inactive_participant", INFO,
                           "Aktiver Messpunkt eines inaktiven Teilnehmers: ohne Zuordnung.", table="meters",
                           ids=of_inactive))
    unresolved = ids(
        "SELECT br.id FROM billing_records br JOIN billing_runs r ON r.id = br.billing_run_id "
        "JOIN billing_periods bp ON bp.id = r.billing_period_id "
        "WHERE NOT EXISTS (SELECT 1 FROM participants p WHERE p.community_id = bp.community_id "
        "AND p.participant_id = br.participant_id)")
    if unresolved:
        out.append(finding("record_participant_unresolved", SOFT,
                           "Abrechnungszeile mit später geänderter Teilnehmerkennung: Kennung bleibt als Kopie, "
                           "ohne Verweis auf den Teilnehmer.", table="billing_records", ids=unresolved))
    no_record = ids(
        "SELECT d.id FROM billing_documents d WHERE NOT EXISTS (SELECT 1 FROM billing_records br "
        "WHERE br.billing_run_id = d.billing_run_id AND br.participant_id = d.participant_id)")
    if no_record:
        out.append(finding("document_without_record", HARD, "Beleg ohne zugehörige Abrechnungszeile.",
                           table="billing_documents", ids=no_record))
    meter_unresolved = []
    for record_id, meter_ids, leg in conn.execute(
            "SELECT br.id, br.meter_ids, bp.community_id FROM billing_records br "
            "JOIN billing_runs r ON r.id = br.billing_run_id JOIN billing_periods bp ON bp.id = r.billing_period_id"):
        for mpid in split_meter_ids(meter_ids):
            if conn.execute("SELECT 1 FROM meters WHERE community_id = ? AND meter_id = ?", (leg, mpid)).fetchone() \
                    is None:
                meter_unresolved.append(record_id)
                break
    if meter_unresolved:
        out.append(finding("record_meter_unresolved", SOFT,
                           "Abrechnungszeile mit später geänderter Messpunkt-ID: ID bleibt als Kopie.",
                           table="billing_records", ids=meter_unresolved))

    by_scope: dict[str | None, list] = {}
    for row_id, key in conn.execute("SELECT id, setting_key FROM settings ORDER BY id"):
        by_scope.setdefault(scope_of(key), []).append(row_id)
    if by_scope.get(None):
        out.append(finding("unknown_setting", SOFT, "Unbekannte Einstellung: nicht übernommen.", table="settings",
                           ids=by_scope[None]))
    if by_scope.get(SCOPE_RETIRED):
        out.append(finding("retired_setting", INFO,
                           "Einstellung des CSV-Wegs (seit 0.6.34 ohne Wirkung): nicht übernommen.",
                           table="settings", ids=by_scope[SCOPE_RETIRED]))
    if by_scope.get(SCOPE_SECRET):
        out.append(finding("secret_not_copied", INFO,
                           "Zugangsdaten in den Einstellungen: nicht in die Datenbank übernommen, sondern in den "
                           "Geheimnisspeicher.", table="settings", ids=by_scope[SCOPE_SECRET]))
    for table in DROPPED_TABLES:
        if table == "settings":
            continue
        count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        if count:
            out.append(finding("table_dropped", INFO, f"Tabelle {table} entfällt; Zeilen bleiben in der Sicherung "
                               "vor der Migration.", table=table, count=count))
    kept = sum(len(by_scope.get(s, [])) for s in (SCOPE_INSTALLATION, SCOPE_COMMUNITY))
    if kept:
        out.append(finding("settings_split", INFO, "Einstellungen auf Installation und LEG aufgeteilt.",
                           table="settings", count=kept))
    return out


# ── Public interface ─────────────────────────────────────────────────────────


def check_schema18(conn: sqlite3.Connection) -> list[Finding]:
    """All findings about a schema-18 file before it is migrated (conn: read-only, row_factory sqlite3.Row)."""
    return _check_structure(conn) + _check_prices(conn) + _check_states(conn)
