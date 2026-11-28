# -*- coding: utf-8 -*-
"""
File: shareomat/database/migration19/copy.py

Purpose:
    Build the schema-19 file from a schema-18 file. The old file is attached
    read-only; nothing in it is ever written. The rules are those of the
    concept, chapter 19.4.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    This is one of two independent ways through the mapping: verify.py
    derives every expected row again in Python and compares. Internal ids are
    kept, so every reference stays the same number.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from shareomat.database.migration19 import rules
from shareomat.database.migration19.schema19 import SCHEMA19_STATEMENTS as SCHEMA_STATEMENTS
from shareomat.database.migration19.schema19 import SCHEMA19_VERSION as SCHEMA_VERSION
from shareomat.database.schema import INSTALLATION_AUDIT_ENTITIES
from shareomat.database.setting_keys import SCOPE_COMMUNITY, SCOPE_INSTALLATION, scope_of

# Tables whose columns are the same in both schemas (every column of the new table exists in the old one).
SAME_COLUMN_TABLES = (
    "billing_periods", "billing_sources", "document_payments", "document_reminders", "document_deliveries",
    "reference_prices", "exchange_rates", "elcom_tariffs", "data_imports",
    "auth_sessions", "auth_attempts", "auth_state",
    "live_sources", "live_meter_states", "live_source_channels",
    "sdat_documents", "sdat_series", "meter_readings",
)


# ── Private helpers ──────────────────────────────────────────────────────────


def _columns(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA {schema}.table_info({table})")]


def _copy_same(conn: sqlite3.Connection, table: str) -> None:
    cols = ", ".join(_columns(conn, "main", table))
    conn.execute(f"INSERT INTO main.{table} ({cols}) SELECT {cols} FROM old.{table} ORDER BY rowid")


def _single_leg_id(conn: sqlite3.Connection) -> int | None:
    row = conn.execute("SELECT id FROM old.communities ORDER BY id LIMIT 1").fetchone()
    return row[0] if row else None


def _copy_master_data(conn: sqlite3.Connection, now: str) -> None:
    conn.execute(
        """
        INSERT INTO main.communities (id, key, display_name, name, community_ref, address_line, postal_code,
            city, eic_code, vnb_registered_at, vnb_confirmed_start, data_revision, archived_at, created_at, updated_at)
        SELECT id, printf('leg-%04d', id), name, name, community_id, address_line, postal_code, city, eic_code,
               vnb_registered_at, vnb_confirmed_start, 0, CASE WHEN active = 1 THEN NULL ELSE :now END,
               created_at, updated_at
        FROM old.communities ORDER BY id
        """, {"now": now})
    conn.execute(
        """
        INSERT INTO main.participants (id, community_id, participant_code, label, participant_type, email, phone,
            address_line, postal_code, city, archived_at, created_at, updated_at)
        SELECT id, community_id, participant_id, label, participant_type, email, phone, address_line, postal_code,
               city, CASE WHEN active = 1 THEN NULL ELSE :now END, created_at, updated_at
        FROM old.participants ORDER BY id
        """, {"now": now})
    member_cols = [c for c in _columns(conn, "main", "memberships") if c != "community_id"]
    conn.execute(
        f"""
        INSERT INTO main.memberships (community_id, {', '.join(member_cols)})
        SELECT p.community_id, {', '.join('m.' + c for c in member_cols)}
        FROM old.memberships m JOIN old.participants p ON p.id = m.participant_id ORDER BY m.id
        """)
    conn.execute(
        """
        INSERT INTO main.meters (id, community_id, mpid, label, role, generation_kwp, connection_power,
            valid_from, valid_until, archived_at, created_at, updated_at)
        SELECT id, community_id, meter_id, label, role, generation_kwp, connection_power, valid_from, valid_until,
               CASE WHEN active = 1 THEN NULL ELSE :now END, created_at, updated_at
        FROM old.meters ORDER BY id
        """, {"now": now})
    # One assignment per meter over the meter's lifetime (schema 18 had no dates), only when meter and
    # participant are active: an inactive one was billed on no day, and no date is invented (concept 19.3).
    conn.execute(
        """
        INSERT INTO main.meter_assignments (id, community_id, meter_id, participant_id, valid_from, valid_until,
            reason, created_by, created_at, updated_at)
        SELECT m.id, m.community_id, m.id, m.participant_id, m.valid_from, m.valid_until,
               :reason, :by, :now, :now
        FROM old.meters m JOIN old.participants p ON p.id = m.participant_id
        WHERE m.active = 1 AND p.active = 1 AND p.community_id = m.community_id
        ORDER BY m.id
        """, {"reason": rules.ASSIGNMENT_REASON, "by": rules.ASSIGNMENT_CREATED_BY, "now": now})


def _copy_contracts(conn: sqlite3.Connection, leg_id: int | None) -> None:
    version_cols = [c for c in _columns(conn, "main", "contract_versions")]
    conn.execute(
        f"INSERT INTO main.contract_versions ({', '.join(version_cols)}) "
        f"SELECT {', '.join(version_cols)} FROM old.contract_versions ORDER BY id")
    pc_cols = [c for c in _columns(conn, "main", "participant_contract") if c != "community_id"]
    conn.execute(
        f"""
        INSERT INTO main.participant_contract (community_id, {', '.join(pc_cols)})
        SELECT p.community_id, {', '.join('pc.' + c for c in pc_cols)}
        FROM old.participant_contract pc
        JOIN old.memberships m ON m.id = pc.membership_id
        JOIN old.participants p ON p.id = m.participant_id
        ORDER BY pc.id
        """)
    notice_cols = [c for c in _columns(conn, "main", "contract_notices")
                   if c not in ("community_id", "participant_code_snapshot")]
    conn.execute(
        f"""
        INSERT INTO main.contract_notices (community_id, participant_code_snapshot, {', '.join(notice_cols)})
        SELECT :leg, participant_id, {', '.join(notice_cols)} FROM old.contract_notices ORDER BY id
        """, {"leg": leg_id})


def _period_days(start: str, end: str):
    day, last = date.fromisoformat(start), date.fromisoformat(end)
    while day <= last:
        yield day
        day += timedelta(days=1)


def _copy_billing(conn: sqlite3.Connection) -> None:
    _copy_same(conn, "billing_periods")
    conn.execute(
        """
        INSERT INTO main.billing_runs (id, community_id, billing_period_id, version, status, community_ref_snapshot,
            community_name_snapshot, price_label, participant_count, total_local_kwh, total_leg_amount_chf,
            total_grid_kwh, total_grid_amount_chf, total_producer_credit_chf, quality_issues,
            release_override_reason, result_fingerprint, fingerprint_version, money_consumers_chf,
            money_producers_chf, money_admin_fee_chf, money_rounding_chf, computed_at, released_at,
            created_at, updated_at)
        SELECT r.id, bp.community_id, r.billing_period_id, r.version, r.status, r.community_id, r.community_name,
               r.tariff_name, r.participant_count, r.total_local_kwh, r.total_leg_amount_chf, r.total_grid_kwh,
               r.total_grid_amount_chf, r.total_producer_credit_chf, r.quality_issues, r.release_override_reason,
               r.result_fingerprint, :fp, r.money_consumers_chf, r.money_producers_chf, r.money_admin_fee_chf,
               r.money_rounding_chf, r.computed_at, r.released_at, r.created_at, r.updated_at
        FROM old.billing_runs r JOIN old.billing_periods bp ON bp.id = r.billing_period_id ORDER BY r.id
        """, {"fp": rules.FINGERPRINT_VERSION_SCHEMA18})
    _copy_run_prices(conn)
    conn.execute(
        """
        INSERT INTO main.billing_records (id, billing_run_id, participant_id, participant_code_snapshot,
            participant_label, recipient_snapshot, local_received_kwh, local_amount_chf, grid_import_kwh,
            grid_amount_chf, local_supplied_kwh, grid_export_kwh, producer_credit_chf, charge_chf, credit_chf,
            net_amount_chf, created_at)
        SELECT br.id, br.billing_run_id, p.id, br.participant_id, br.participant_label, br.recipient_snapshot,
               br.local_received_kwh, br.local_amount_chf, br.grid_import_kwh, br.grid_amount_chf,
               br.local_supplied_kwh, br.grid_export_kwh, br.producer_credit_chf, br.charge_chf, br.credit_chf,
               br.net_amount_chf, br.created_at
        FROM old.billing_records br
        JOIN old.billing_runs r ON r.id = br.billing_run_id
        JOIN old.billing_periods bp ON bp.id = r.billing_period_id
        LEFT JOIN old.participants p ON p.community_id = bp.community_id AND p.participant_id = br.participant_id
        ORDER BY br.id
        """)
    rows = conn.execute(
        """
        SELECT br.id, br.meter_ids, bp.community_id FROM old.billing_records br
        JOIN old.billing_runs r ON r.id = br.billing_run_id
        JOIN old.billing_periods bp ON bp.id = r.billing_period_id ORDER BY br.id
        """).fetchall()
    for record_id, meter_ids, leg in rows:
        for mpid in rules.split_meter_ids(meter_ids):
            meter = conn.execute("SELECT id FROM old.meters WHERE community_id = ? AND meter_id = ?",
                                 (leg, mpid)).fetchone()
            conn.execute(
                "INSERT INTO main.billing_record_meters (billing_record_id, meter_id, mpid_snapshot) VALUES (?, ?, ?)",
                (record_id, meter[0] if meter else None, mpid))
    _copy_same(conn, "billing_sources")


def _copy_run_prices(conn: sqlite3.Connection) -> None:
    """billing_run_prices of every run: the published contract version in force each day, in sections."""
    runs = conn.execute(
        """
        SELECT r.id, bp.community_id, bp.period_start, bp.period_end FROM old.billing_runs r
        JOIN old.billing_periods bp ON bp.id = r.billing_period_id ORDER BY r.id
        """).fetchall()
    for run_id, leg, start, end in runs:
        for section in rules.price_sections(conn, "old", leg, _period_days(start, end)):
            version = section["version"]
            conn.execute(
                """
                INSERT INTO main.billing_run_prices (community_id, billing_run_id, contract_version_id, valid_from,
                    valid_until, local_rate_chf_kwh, local_rate_nt_chf_kwh, feed_in_rate_chf_kwh,
                    feed_in_rate_nt_chf_kwh, admin_fee_chf_kwh, rate_mode)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (leg, run_id, version["id"], section["valid_from"], section["valid_until"],
                 version["local_rate_chf_kwh"], version["local_rate_nt_chf_kwh"], version["feed_in_rate_chf_kwh"],
                 version["feed_in_rate_nt_chf_kwh"], version["admin_fee_chf_kwh"], version["rate_mode"]))


def _copy_documents(conn: sqlite3.Connection) -> None:
    doc_cols = [c for c in _columns(conn, "main", "billing_documents")
                if c not in ("billing_record_id", "participant_id", "participant_code_snapshot")]
    conn.execute(
        f"""
        INSERT INTO main.billing_documents (billing_record_id, participant_id, participant_code_snapshot,
            {', '.join(doc_cols)})
        SELECT rec.id, rec.participant_id, d.participant_id, {', '.join('d.' + c for c in doc_cols)}
        FROM old.billing_documents d
        LEFT JOIN main.billing_records rec
               ON rec.billing_run_id = d.billing_run_id AND rec.participant_code_snapshot = d.participant_id
        ORDER BY d.id
        """)
    for table in ("document_payments", "document_reminders", "document_deliveries"):
        _copy_same(conn, table)


def _copy_settings(conn: sqlite3.Connection, now: str) -> None:
    rows = conn.execute(
        "SELECT community_id, setting_key, setting_value, updated_at FROM old.settings ORDER BY id").fetchall()
    for community_id, key, value, updated_at in rows:
        scope = scope_of(key)
        if scope == SCOPE_INSTALLATION:
            conn.execute(
                "INSERT INTO main.installation_settings (setting_key, setting_value, updated_at) VALUES (?, ?, ?)",
                (key, value, updated_at))
        elif scope == SCOPE_COMMUNITY:
            conn.execute(
                "INSERT INTO main.community_settings (community_id, setting_key, setting_value, updated_at) "
                "VALUES (?, ?, ?, ?)", (community_id, key, value, updated_at))
        # retired, secret and unknown keys are not taken over (report, concept 19.4)


def _copy_shared_and_auth(conn: sqlite3.Connection, leg_id: int | None) -> None:
    supplier_cols = _columns(conn, "main", "supplier_tariffs")
    conn.execute(f"INSERT INTO main.supplier_tariffs ({', '.join(supplier_cols)}) "
                 f"SELECT {', '.join(supplier_cols)} FROM old.supplier_tariffs ORDER BY id")
    for table in ("reference_prices", "exchange_rates", "elcom_tariffs", "data_imports"):
        _copy_same(conn, table)
    installation = sorted(INSTALLATION_AUDIT_ENTITIES)
    conn.execute(
        f"""
        INSERT INTO main.audit_events (id, community_id, occurred_at, entity, entity_id, action, detail, actor)
        SELECT id, CASE WHEN entity IN ({', '.join('?' * len(installation))}) THEN NULL ELSE ? END,
               occurred_at, entity, entity_id, action, detail, actor
        FROM old.audit_events ORDER BY id
        """, (*installation, leg_id))
    user_cols = [c for c in _columns(conn, "main", "auth_users") if c != "is_installation_admin"]
    conn.execute(
        f"""
        INSERT INTO main.auth_users (is_installation_admin, {', '.join(user_cols)})
        SELECT CASE WHEN role = 'admin' THEN 1 ELSE 0 END, {', '.join(user_cols)} FROM old.auth_users ORDER BY id
        """)
    for table in ("auth_sessions", "auth_attempts", "auth_state"):
        _copy_same(conn, table)


# ── Public interface ─────────────────────────────────────────────────────────


def build_schema19(new_path, old_path, now: str) -> None:
    """Create `new_path` with schema 19 and fill it from the schema-18 file `old_path` (read-only).

    Raises sqlite3.Error when a row can't be taken over (e.g. a NOT NULL
    reference that can't be resolved); the runner turns that into a hard
    finding. Foreign keys are checked afterwards as a whole (foreign_key_check).
    """
    # uri=True: the old file is attached as a read-only URI (mode=ro), which needs URI filenames.
    conn = sqlite3.connect(f"file:{new_path.as_posix()}?mode=rwc", uri=True, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("ATTACH DATABASE ? AS old", (f"file:{old_path.as_posix()}?mode=ro",))
        conn.execute("BEGIN")
        for statement in SCHEMA_STATEMENTS:
            conn.execute(statement)
        leg_id = _single_leg_id(conn)
        _copy_master_data(conn, now)
        _copy_contracts(conn, leg_id)
        _copy_billing(conn)
        _copy_documents(conn)
        _copy_settings(conn, now)
        _copy_shared_and_auth(conn, leg_id)
        for table in ("live_sources", "live_meter_states", "live_source_channels",
                      "sdat_documents", "sdat_series", "meter_readings"):
            _copy_same(conn, table)
        conn.execute("INSERT INTO main.schema_migrations (version, applied_at) "
                     "SELECT version, applied_at FROM old.schema_migrations ORDER BY version")
        conn.execute("INSERT INTO main.schema_migrations (version, applied_at) VALUES (?, ?)", (SCHEMA_VERSION, now))
        conn.execute("COMMIT")
        conn.execute("DETACH DATABASE old")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
