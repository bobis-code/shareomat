# -*- coding: utf-8 -*-
"""
File: shareomat/database/migration19/verify.py

Purpose:
    Compare every value of the schema-18 file with the migrated schema-19
    file (concept 15.4 step 4). Each expected row is derived here again in
    Python, independently of the SQL in copy.py, and compared column by
    column; plus row counts, foreign_key_check and integrity_check of the
    new file.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Findings name tables, columns and internal ids, never a value.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from shareomat.database.migration19.report import HARD, Finding, finding
from shareomat.database.migration19.rules import ASSIGNMENT_CREATED_BY, ASSIGNMENT_REASON, FINGERPRINT_VERSION_SCHEMA18
from shareomat.database.migration19.schema19 import SCHEMA19_VERSION as SCHEMA_VERSION
from shareomat.database.schema import INSTALLATION_AUDIT_ENTITIES, community_key
from shareomat.database.setting_keys import SCOPE_COMMUNITY, SCOPE_INSTALLATION, scope_of

_STREAMED_TABLES = ("sdat_series", "meter_readings")
_KEYS = {"auth_state": "key", "live_meter_states": "meter_id", "schema_migrations": "version",
         "installation_settings": "setting_key"}


# ── Private helpers ──────────────────────────────────────────────────────────


def _cols(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _rows(conn: sqlite3.Connection, table: str, key: str = "id") -> dict:
    return {r[key]: dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY {key}")}


def _compare(table: str, expected: dict, actual: dict, columns: list[str] | None = None) -> list[Finding]:
    """expected/actual: key -> {column: value}. Every column of actual (or `columns`) must match."""
    out = []
    missing = [k for k in expected if k not in actual]
    extra = [k for k in actual if k not in expected]
    if missing:
        out.append(finding("row_missing", HARD, "Zeile fehlt im neuen Bestand.", table=table, ids=missing))
    if extra:
        out.append(finding("row_extra", HARD, "Zeile im neuen Bestand ohne Gegenstück im alten.", table=table,
                           ids=extra))
    differing: dict[str, list] = {}
    for key, exp in expected.items():
        act = actual.get(key)
        if act is None:
            continue
        for column in columns or act.keys():
            if exp.get(column, _Absent) != act.get(column, _Absent):
                differing.setdefault(column, []).append(key)
    for column, keys in sorted(differing.items()):
        out.append(finding("value_differs", HARD, f"Wert der Spalte {column} weicht ab.", table=table, ids=keys))
    return out


class _Absent:
    """Marker for a column one side does not have (never equal to a stored value)."""


def _same_columns(old: sqlite3.Connection, new: sqlite3.Connection, table: str) -> list[Finding]:
    key = _KEYS.get(table, "id")
    expected = {k: {c: r[c] for c in _cols(new, table)} for k, r in _rows(old, table, key).items()}
    return _compare(table, expected, _rows(new, table, key))


def _streamed(old: sqlite3.Connection, new: sqlite3.Connection, table: str) -> list[Finding]:
    """Large tables: walk both in id order without loading them."""
    columns = _cols(new, table)
    select = f"SELECT {', '.join(columns)} FROM {table} ORDER BY id"
    a, b = old.execute(select), new.execute(select)
    differing, missing, extra = [], [], []
    while True:
        ra, rb = a.fetchmany(5000), b.fetchmany(5000)
        if not ra and not rb:
            break
        for x, y in zip(ra, rb):
            if tuple(x) != tuple(y):
                differing.append(x[0] if x[0] == y[0] else (x[0], y[0]))
        if len(ra) > len(rb):
            missing.extend(r[0] for r in ra[len(rb):])
        elif len(rb) > len(ra):
            extra.extend(r[0] for r in rb[len(ra):])
        if missing or extra:
            break
    out = []
    if differing:
        out.append(finding("value_differs", HARD, "Werte weichen ab.", table=table, ids=differing))
    if missing:
        out.append(finding("row_missing", HARD, "Zeilen fehlen im neuen Bestand.", table=table, ids=missing))
    if extra:
        out.append(finding("row_extra", HARD, "Zeilen im neuen Bestand ohne Gegenstück.", table=table, ids=extra))
    return out


def _archived(active, archived_at) -> bool:
    """active=1 ↔ archived_at NULL; inactive ↔ archived (the time is that of the migration)."""
    return (active == 1) == (archived_at is None)


def _master_data(old, new) -> list[Finding]:
    out = []
    communities = _rows(old, "communities")
    new_c = _rows(new, "communities")
    expected = {}
    for k, r in communities.items():
        expected[k] = {"id": r["id"], "key": community_key(r["id"]), "display_name": r["name"], "name": r["name"],
                       "community_ref": r["community_id"], "address_line": r["address_line"],
                       "postal_code": r["postal_code"], "city": r["city"], "eic_code": r["eic_code"],
                       "vnb_registered_at": r["vnb_registered_at"], "vnb_confirmed_start": r["vnb_confirmed_start"],
                       "data_revision": 0, "created_at": r["created_at"], "updated_at": r["updated_at"]}
    out += _compare("communities", expected, new_c, [c for c in _cols(new, "communities") if c != "archived_at"])
    out += _archive_flags("communities", communities, new_c)

    participants = _rows(old, "participants")
    new_p = _rows(new, "participants")
    expected = {k: {"id": r["id"], "community_id": r["community_id"], "participant_code": r["participant_id"],
                    "label": r["label"], "participant_type": r["participant_type"], "email": r["email"],
                    "phone": r["phone"], "address_line": r["address_line"], "postal_code": r["postal_code"],
                    "city": r["city"], "created_at": r["created_at"], "updated_at": r["updated_at"]}
                for k, r in participants.items()}
    out += _compare("participants", expected, new_p, [c for c in _cols(new, "participants") if c != "archived_at"])
    out += _archive_flags("participants", participants, new_p)

    memberships = _rows(old, "memberships")
    expected = {}
    for k, r in memberships.items():
        row = dict(r)
        owner = participants.get(r["participant_id"])
        row["community_id"] = owner["community_id"] if owner else None
        expected[k] = row
    out += _compare("memberships", expected, _rows(new, "memberships"))

    meters = _rows(old, "meters")
    new_m = _rows(new, "meters")
    expected = {k: {"id": r["id"], "community_id": r["community_id"], "mpid": r["meter_id"], "label": r["label"],
                    "role": r["role"], "generation_kwp": r["generation_kwp"],
                    "connection_power": r["connection_power"], "valid_from": r["valid_from"],
                    "valid_until": r["valid_until"], "created_at": r["created_at"], "updated_at": r["updated_at"]}
                for k, r in meters.items()}
    out += _compare("meters", expected, new_m, [c for c in _cols(new, "meters") if c != "archived_at"])
    out += _archive_flags("meters", meters, new_m)

    expected = {}
    for k, m in meters.items():
        owner = participants.get(m["participant_id"]) if m["participant_id"] is not None else None
        if owner is None or m["active"] != 1 or owner["active"] != 1 or owner["community_id"] != m["community_id"]:
            continue
        expected[k] = {"community_id": m["community_id"], "meter_id": m["id"], "participant_id": owner["id"],
                       "valid_from": m["valid_from"], "valid_until": m["valid_until"], "reason": ASSIGNMENT_REASON,
                       "created_by": ASSIGNMENT_CREATED_BY}
    actual = {r["meter_id"]: r for r in _rows(new, "meter_assignments").values()}
    if len(actual) != new.execute("SELECT COUNT(*) FROM meter_assignments").fetchone()[0]:
        out.append(finding("assignment_overlap", HARD, "Messpunkt mit mehr als einer Zuordnung.",
                           table="meter_assignments"))
    out += _compare("meter_assignments", expected, actual, list(next(iter(expected.values())).keys())
                    if expected else [])
    return out


def _archive_flags(table: str, old_rows: dict, new_rows: dict) -> list[Finding]:
    wrong = [k for k, r in old_rows.items() if k in new_rows and not _archived(r["active"], new_rows[k]["archived_at"])]
    return [finding("archive_flag_differs", HARD, "Aktiv/inaktiv nicht richtig als archiviert übernommen.",
                    table=table, ids=wrong)] if wrong else []


def _contracts(old, new, leg_id) -> list[Finding]:
    out = []
    versions = _rows(old, "contract_versions")
    new_cols = _cols(new, "contract_versions")
    out += _compare("contract_versions", {k: {c: r[c] for c in new_cols} for k, r in versions.items()},
                    _rows(new, "contract_versions"))
    participants = _rows(old, "participants")
    memberships = _rows(old, "memberships")
    expected = {}
    for k, r in _rows(old, "participant_contract").items():
        row = {c: r[c] for c in _cols(new, "participant_contract") if c != "community_id"}
        member = memberships.get(r["membership_id"])
        owner = participants.get(member["participant_id"]) if member else None
        row["community_id"] = owner["community_id"] if owner else None
        expected[k] = row
    out += _compare("participant_contract", expected, _rows(new, "participant_contract"))
    expected = {}
    for k, r in _rows(old, "contract_notices").items():
        row = {c: r[c] for c in _cols(new, "contract_notices") if c not in ("community_id", "participant_code_snapshot")}
        row["community_id"] = leg_id
        row["participant_code_snapshot"] = r["participant_id"]
        expected[k] = row
    out += _compare("contract_notices", expected, _rows(new, "contract_notices"))
    return out


def _expected_sections(versions: list, leg: int, start: str, end: str) -> list[tuple]:
    sections: list[list] = []
    day, last = date.fromisoformat(start), date.fromisoformat(end)
    previous = None
    while day <= last:
        text = day.isoformat()
        covering = [v for v in versions if v["community_id"] == leg and v["status"] == "published"
                    and v["valid_from"] is not None and v["valid_from"] <= text
                    and (v["valid_until"] is None or v["valid_until"] >= text)]
        version = max(covering, key=lambda v: v["valid_from"]) if covering else None
        if version is None:
            previous = None
        elif sections and previous is not None and sections[-1][0] == version["id"]:
            sections[-1][2] = text
        else:
            sections.append([version["id"], text, text])
        previous = version
        day += timedelta(days=1)
    by_id = {v["id"]: v for v in versions}
    return [(vid, a, b, by_id[vid]["local_rate_chf_kwh"], by_id[vid]["local_rate_nt_chf_kwh"],
             by_id[vid]["feed_in_rate_chf_kwh"], by_id[vid]["feed_in_rate_nt_chf_kwh"],
             by_id[vid]["admin_fee_chf_kwh"], by_id[vid]["rate_mode"]) for vid, a, b in sections]


def _billing(old, new) -> list[Finding]:
    out = []
    out += _same_columns(old, new, "billing_periods")
    periods = _rows(old, "billing_periods")
    runs = _rows(old, "billing_runs")
    expected = {}
    for k, r in runs.items():
        period = periods.get(r["billing_period_id"])
        expected[k] = {
            "id": r["id"], "community_id": period["community_id"] if period else None,
            "billing_period_id": r["billing_period_id"], "version": r["version"], "status": r["status"],
            "community_ref_snapshot": r["community_id"], "community_name_snapshot": r["community_name"],
            "price_label": r["tariff_name"], "participant_count": r["participant_count"],
            "total_local_kwh": r["total_local_kwh"], "total_leg_amount_chf": r["total_leg_amount_chf"],
            "total_grid_kwh": r["total_grid_kwh"], "total_grid_amount_chf": r["total_grid_amount_chf"],
            "total_producer_credit_chf": r["total_producer_credit_chf"], "quality_issues": r["quality_issues"],
            "release_override_reason": r["release_override_reason"], "result_fingerprint": r["result_fingerprint"],
            "fingerprint_version": FINGERPRINT_VERSION_SCHEMA18,
            "money_consumers_chf": r["money_consumers_chf"], "money_producers_chf": r["money_producers_chf"],
            "money_admin_fee_chf": r["money_admin_fee_chf"], "money_rounding_chf": r["money_rounding_chf"],
            "computed_at": r["computed_at"], "released_at": r["released_at"], "created_at": r["created_at"],
            "updated_at": r["updated_at"]}
    out += _compare("billing_runs", expected, _rows(new, "billing_runs"))

    versions = list(_rows(old, "contract_versions").values())
    expected_prices, actual_prices = {}, {}
    for k, r in runs.items():
        period = periods[r["billing_period_id"]]
        expected_prices[k] = _expected_sections(versions, period["community_id"], period["period_start"],
                                                period["period_end"])
        actual_prices[k] = [
            (p["contract_version_id"], p["valid_from"], p["valid_until"], p["local_rate_chf_kwh"],
             p["local_rate_nt_chf_kwh"], p["feed_in_rate_chf_kwh"], p["feed_in_rate_nt_chf_kwh"],
             p["admin_fee_chf_kwh"], p["rate_mode"])
            for p in new.execute("SELECT * FROM billing_run_prices WHERE billing_run_id = ? ORDER BY valid_from", (k,))]
    wrong = [k for k in runs if expected_prices[k] != actual_prices[k]]
    stray = new.execute("SELECT COUNT(*) FROM billing_run_prices WHERE billing_run_id NOT IN "
                        "(SELECT id FROM billing_runs)").fetchone()[0]
    if wrong or stray:
        out.append(finding("run_prices_differ", HARD, "Preisabschnitte des Laufs weichen vom Vertrag ab.",
                           table="billing_run_prices", ids=wrong))

    participant_ids = {(r["community_id"], r["participant_id"]): r["id"] for r in _rows(old, "participants").values()}
    meter_ids = {(r["community_id"], r["meter_id"]): r["id"] for r in _rows(old, "meters").values()}
    records = _rows(old, "billing_records")
    expected, record_leg = {}, {}
    for k, r in records.items():
        leg = periods[runs[r["billing_run_id"]]["billing_period_id"]]["community_id"]
        record_leg[k] = leg
        row = {c: r[c] for c in _cols(new, "billing_records")
               if c not in ("participant_id", "participant_code_snapshot")}
        row["participant_id"] = participant_ids.get((leg, r["participant_id"]))
        row["participant_code_snapshot"] = r["participant_id"]
        expected[k] = row
    expected_records = expected
    out += _compare("billing_records", expected_records, _rows(new, "billing_records"))

    meters_by_record: dict[int, list] = {}
    for r in new.execute("SELECT * FROM billing_record_meters ORDER BY id"):
        meters_by_record.setdefault(r["billing_record_id"], []).append(r)
    wrong_meters = []
    for k, r in records.items():
        rows = meters_by_record.pop(k, [])
        rejoined = ",".join(m["mpid_snapshot"] for m in rows)
        resolved_ok = all(m["meter_id"] == meter_ids.get((record_leg[k], m["mpid_snapshot"])) for m in rows)
        values_empty = all(m[c] is None for m in rows for c in
                           ("local_received_kwh", "grid_import_kwh", "local_supplied_kwh", "grid_export_kwh"))
        if rejoined != (r["meter_ids"] or "") or not resolved_ok or not values_empty:
            wrong_meters.append(k)
    if wrong_meters or meters_by_record:
        out.append(finding("record_meters_differ", HARD, "Messpunkte der Abrechnungszeile weichen ab.",
                           table="billing_record_meters", ids=wrong_meters + list(meters_by_record)))
    if new.execute("SELECT COUNT(*) FROM billing_meter_days").fetchone()[0]:
        out.append(finding("meter_days_invented", HARD, "Tageswerte für übernommene Läufe dürfen nicht entstehen.",
                           table="billing_meter_days"))
    out += _same_columns(old, new, "billing_sources")

    record_by_run_code = {(r["billing_run_id"], r["participant_id"]): k for k, r in records.items()}
    expected = {}
    for k, d in _rows(old, "billing_documents").items():
        row = {c: d[c] for c in _cols(new, "billing_documents")
               if c not in ("billing_record_id", "participant_id", "participant_code_snapshot")}
        record_id = record_by_run_code.get((d["billing_run_id"], d["participant_id"]))
        row["billing_record_id"] = record_id
        row["participant_id"] = expected_records[record_id]["participant_id"] if record_id in expected_records else None
        row["participant_code_snapshot"] = d["participant_id"]
        expected[k] = row
    out += _compare("billing_documents", expected, _rows(new, "billing_documents"))
    for table in ("document_payments", "document_reminders", "document_deliveries"):
        out += _same_columns(old, new, table)
    return out


def _settings(old, new) -> list[Finding]:
    installation, community = {}, {}
    for r in old.execute("SELECT * FROM settings ORDER BY id"):
        scope = scope_of(r["setting_key"])
        if scope == SCOPE_INSTALLATION:
            installation[r["setting_key"]] = {"setting_key": r["setting_key"], "setting_value": r["setting_value"],
                                              "updated_at": r["updated_at"]}
        elif scope == SCOPE_COMMUNITY:
            community[(r["community_id"], r["setting_key"])] = {
                "community_id": r["community_id"], "setting_key": r["setting_key"],
                "setting_value": r["setting_value"], "updated_at": r["updated_at"]}
    out = _compare("installation_settings", installation, _rows(new, "installation_settings", "setting_key"))
    actual = {(r["community_id"], r["setting_key"]): dict(r)
              for r in new.execute("SELECT * FROM community_settings")}
    out += _compare("community_settings", community, actual)
    return out


def _shared_and_auth(old, new, leg_id) -> list[Finding]:
    out = []
    supplier_cols = _cols(new, "supplier_tariffs")
    out += _compare("supplier_tariffs", {k: {c: r[c] for c in supplier_cols}
                                         for k, r in _rows(old, "supplier_tariffs").items()},
                    _rows(new, "supplier_tariffs"))
    for table in ("reference_prices", "exchange_rates", "elcom_tariffs", "data_imports"):
        out += _same_columns(old, new, table)
    expected = {}
    for k, r in _rows(old, "audit_events").items():
        row = dict(r)
        row["community_id"] = None if r["entity"] in INSTALLATION_AUDIT_ENTITIES else leg_id
        expected[k] = row
    out += _compare("audit_events", expected, _rows(new, "audit_events"))
    expected = {}
    for k, r in _rows(old, "auth_users").items():
        row = dict(r)
        row["is_installation_admin"] = 1 if r["role"] == "admin" else 0
        expected[k] = row
    out += _compare("auth_users", expected, _rows(new, "auth_users"))
    if new.execute("SELECT COUNT(*) FROM user_leg_roles").fetchone()[0]:
        out.append(finding("roles_invented", HARD, "Rechte pro LEG dürfen bei der Übernahme nicht entstehen.",
                           table="user_leg_roles"))
    for table in ("auth_sessions", "auth_attempts", "auth_state"):
        out += _same_columns(old, new, table)
    return out


def _counts(old, new) -> dict:
    old_tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    new_tables = {r[0] for r in new.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    counts = {}
    for table in sorted((old_tables | new_tables) - {"sqlite_sequence"}):
        entry = {}
        if table in old_tables:
            entry["old"] = old.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        if table in new_tables:
            entry["new"] = new.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        counts[table] = entry
    return counts


# ── Public interface ─────────────────────────────────────────────────────────


def verify_schema19(old: sqlite3.Connection, new: sqlite3.Connection) -> tuple[list[Finding], dict]:
    """(findings, counts) comparing the migrated file `new` with the schema-18 file `old` (both read-only)."""
    out: list[Finding] = []
    if new.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        out.append(finding("new_integrity", HARD, "Die neue Datenbank besteht die Integritätsprüfung nicht."))
    broken = new.execute("PRAGMA foreign_key_check").fetchall()
    if broken:
        tables = sorted({r[0] for r in broken})
        out.append(finding("new_foreign_keys", HARD,
                           f"Verweise ohne Ziel im neuen Bestand (Tabellen: {', '.join(tables)}).",
                           ids=[r[1] for r in broken]))
    leg = old.execute("SELECT id FROM communities ORDER BY id LIMIT 1").fetchone()
    leg_id = leg[0] if leg else None
    out += _master_data(old, new)
    out += _contracts(old, new, leg_id)
    out += _billing(old, new)
    out += _settings(old, new)
    out += _shared_and_auth(old, new, leg_id)
    for table in ("live_sources", "live_meter_states", "live_source_channels", "sdat_documents"):
        out += _same_columns(old, new, table)
    for table in _STREAMED_TABLES:
        out += _streamed(old, new, table)
    versions_old = [r[0] for r in old.execute("SELECT version FROM schema_migrations ORDER BY version")]
    versions_new = [r[0] for r in new.execute("SELECT version FROM schema_migrations ORDER BY version")]
    if versions_new != versions_old + [SCHEMA_VERSION]:
        out.append(finding("schema_versions_differ", HARD, "Versionsliste des Schemas weicht ab.",
                           table="schema_migrations"))
    return out, _counts(old, new)
