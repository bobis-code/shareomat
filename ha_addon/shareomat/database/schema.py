# -*- coding: utf-8 -*-
"""
File: shareomat/database/schema.py

Purpose:
    The complete table layout of shareomat.db, schema 20 (ADR-0012). A new
    installation is created from these statements. Schema 18 is moved to 19
    by shareomat.database.migration19, 19 to 20 by
    shareomat.database.migration20 (the SDAT data to metering.db), never by
    ALTER TABLE.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * LEG-owned tables carry community_id and UNIQUE(community_id, id), the
      target of composite foreign keys: a row of one LEG can never point at a
      row of another LEG (ADR-0012 pt. 1).
    * References go through internal integer ids. Identifiers people can
      change (participant code, metering point id) are content; copies kept in
      billing results and documents are named *_snapshot (ADR-0012 pt. 5).
    * Money and energy are TEXT (exact decimal strings), never REAL.
    * Every foreign key has an index (B9).
    * The SDAT tables are in metering.db since schema 20
      (shareomat.database.metering); meter_readings stays until the forecast
      reads metering.db (P9).
"""

from __future__ import annotations

SCHEMA_VERSION = 20

# Audit entities that belong to the installation, not to one LEG (audit_events.community_id NULL).
INSTALLATION_AUDIT_ENTITIES = frozenset({"auth_user", "backup", "raw_backup", "restore", "secrets", "system"})

SCHEMA_STATEMENTS: tuple[str, ...] = (
    # ── LEG ──
    """
    CREATE TABLE IF NOT EXISTS communities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL UNIQUE CHECK (key GLOB 'leg-[0-9][0-9][0-9][0-9]*'),
        display_name TEXT NOT NULL,
        name TEXT NOT NULL,
        community_ref TEXT NOT NULL DEFAULT '',
        address_line TEXT NOT NULL DEFAULT '',
        postal_code TEXT NOT NULL DEFAULT '',
        city TEXT NOT NULL DEFAULT '',
        eic_code TEXT NOT NULL DEFAULT '',
        vnb_registered_at TEXT,
        vnb_confirmed_start TEXT,
        data_revision INTEGER NOT NULL DEFAULT 0,
        archived_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_communities_ref ON communities(community_ref) WHERE community_ref != ''",
    """
    CREATE TABLE IF NOT EXISTS participants (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        participant_code TEXT NOT NULL,
        label TEXT NOT NULL,
        participant_type TEXT NOT NULL,
        email TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        address_line TEXT NOT NULL DEFAULT '',
        postal_code TEXT NOT NULL DEFAULT '',
        city TEXT NOT NULL DEFAULT '',
        archived_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(community_id, participant_code),
        UNIQUE(community_id, id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memberships (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        participant_id INTEGER NOT NULL,
        joined_at TEXT,
        left_at TEXT,
        exit_reason TEXT NOT NULL DEFAULT '',
        vnb_notified_at TEXT,
        vnb_confirmed_at TEXT,
        effective_start_at TEXT,
        vnb_notified_paperless_id INTEGER,
        vnb_notified_paperless_asn INTEGER,
        vnb_confirmed_paperless_id INTEGER,
        vnb_confirmed_paperless_asn INTEGER,
        review_note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(community_id, id),
        FOREIGN KEY (community_id, participant_id) REFERENCES participants(community_id, id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_memberships_participant ON memberships(community_id, participant_id)",
    """
    CREATE TABLE IF NOT EXISTS meters (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        mpid TEXT NOT NULL,
        label TEXT NOT NULL,
        role TEXT NOT NULL,
        generation_kwp TEXT,
        connection_power TEXT NOT NULL DEFAULT '',
        valid_from TEXT,
        valid_until TEXT,
        archived_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(community_id, mpid),
        UNIQUE(community_id, id)
    )
    """,
    # Which participant a metering point belongs to, from when until when (ADR-0012 pt. 3).
    # No overlap per meter (checked in shareomat.database.meter_assignments); NULL = open end.
    """
    CREATE TABLE IF NOT EXISTS meter_assignments (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        meter_id INTEGER NOT NULL,
        participant_id INTEGER NOT NULL,
        valid_from TEXT,
        valid_until TEXT,
        reason TEXT NOT NULL,
        created_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK (valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until),
        FOREIGN KEY (community_id, meter_id) REFERENCES meters(community_id, id),
        FOREIGN KEY (community_id, participant_id) REFERENCES participants(community_id, id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_meter_assignments_meter ON meter_assignments(community_id, meter_id)",
    "CREATE INDEX IF NOT EXISTS idx_meter_assignments_participant ON meter_assignments(community_id, participant_id)",
    # ── Contract (the only source of the LEG price, ADR-0012 pt. 2) ──
    """
    CREATE TABLE IF NOT EXISTS contract_versions (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        version INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft',
        contract_text_snapshot TEXT NOT NULL,
        valid_from TEXT,
        valid_until TEXT,
        local_rate_chf_kwh TEXT NOT NULL DEFAULT '0',
        local_rate_nt_chf_kwh TEXT,
        feed_in_rate_chf_kwh TEXT NOT NULL DEFAULT '0',
        feed_in_rate_nt_chf_kwh TEXT,
        admin_fee_chf_kwh TEXT NOT NULL DEFAULT '0',
        rate_mode TEXT NOT NULL DEFAULT 'flat',
        representative_name TEXT NOT NULL DEFAULT '',
        representative_address_line TEXT NOT NULL DEFAULT '',
        representative_postal_code TEXT NOT NULL DEFAULT '',
        representative_city TEXT NOT NULL DEFAULT '',
        representative_email TEXT NOT NULL DEFAULT '',
        grid_operator TEXT NOT NULL DEFAULT '',
        distribution_method TEXT NOT NULL DEFAULT '',
        price_notice_period_months INTEGER NOT NULL DEFAULT 4,
        contract_notice_period_months INTEGER NOT NULL DEFAULT 6,
        termination_notice_period_months INTEGER NOT NULL DEFAULT 4,
        payment_term_days INTEGER NOT NULL DEFAULT 30,
        billing_cycle TEXT NOT NULL DEFAULT 'monthly',
        supersedes_version_id INTEGER,
        vnb_reference_price_chf_kwh TEXT NOT NULL DEFAULT '0',
        vnb_reference_price_nt_chf_kwh TEXT,
        reference_product TEXT NOT NULL DEFAULT '',
        template_sha256 TEXT NOT NULL DEFAULT '',
        text_sha256 TEXT NOT NULL DEFAULT '',
        published_at TEXT,
        consent_based INTEGER NOT NULL DEFAULT 0,
        prior_valid_until_before TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(community_id, version),
        UNIQUE(community_id, id),
        FOREIGN KEY (community_id, supersedes_version_id) REFERENCES contract_versions(community_id, id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS participant_contract (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        membership_id INTEGER NOT NULL,
        contract_version_id INTEGER NOT NULL,
        declaration_issued_at TEXT,
        declaration_snapshot TEXT NOT NULL DEFAULT '',
        declaration_sha256 TEXT NOT NULL DEFAULT '',
        accepted_at TEXT,
        accepted_version INTEGER,
        acceptance_method TEXT NOT NULL DEFAULT '',
        signed_at TEXT,
        signed_by TEXT NOT NULL DEFAULT '',
        signed_document_location TEXT NOT NULL DEFAULT '',
        signed_document_sha256 TEXT NOT NULL DEFAULT '',
        paper_original_location TEXT NOT NULL DEFAULT '',
        signed_paperless_id INTEGER,
        signed_paperless_asn INTEGER,
        recorded_by TEXT NOT NULL DEFAULT '',
        recorded_at TEXT,
        notified_at TEXT,
        notice_evidence TEXT NOT NULL DEFAULT '',
        notice_method TEXT NOT NULL DEFAULT '',
        notice_paperless_id INTEGER,
        notice_paperless_asn INTEGER,
        notice_batch_id TEXT NOT NULL DEFAULT '',
        notice_recorded_by TEXT NOT NULL DEFAULT '',
        notice_recorded_at TEXT,
        consent_at TEXT,
        consent_evidence TEXT NOT NULL DEFAULT '',
        consent_paperless_id INTEGER,
        consent_paperless_asn INTEGER,
        consent_batch_id TEXT NOT NULL DEFAULT '',
        consent_recorded_by TEXT NOT NULL DEFAULT '',
        consent_recorded_at TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(membership_id, contract_version_id),
        FOREIGN KEY (community_id, membership_id) REFERENCES memberships(community_id, id),
        FOREIGN KEY (community_id, contract_version_id) REFERENCES contract_versions(community_id, id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_participant_contract_version ON participant_contract(community_id, contract_version_id)",
    "CREATE INDEX IF NOT EXISTS idx_participant_contract_membership ON participant_contract(community_id, membership_id)",
    # One row per e-mail or letter. No foreign keys to the assignment on purpose: withdrawing a
    # contract version removes its assignments, the record of what was sent stays.
    """
    CREATE TABLE IF NOT EXISTS contract_notices (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        assignment_id INTEGER NOT NULL,
        participant_code_snapshot TEXT NOT NULL,
        participant_label TEXT NOT NULL,
        contract_version_id INTEGER NOT NULL,
        contract_version INTEGER NOT NULL,
        method TEXT NOT NULL,
        notice_date TEXT NOT NULL,
        recipient TEXT NOT NULL,
        subject TEXT NOT NULL,
        body TEXT NOT NULL,
        attachment_name TEXT NOT NULL,
        contract_sha256 TEXT NOT NULL,
        status TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        pdf_sha256 TEXT NOT NULL DEFAULT '',
        created_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        finished_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_contract_notices_assignment ON contract_notices(assignment_id)",
    "CREATE INDEX IF NOT EXISTS idx_contract_notices_version ON contract_notices(community_id, contract_version_id)",
    # ── Billing ──
    """
    CREATE TABLE IF NOT EXISTS billing_periods (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        period_start TEXT NOT NULL,
        period_end TEXT NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        UNIQUE(community_id, period_start, period_end),
        UNIQUE(community_id, id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS billing_runs (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        billing_period_id INTEGER NOT NULL,
        version INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft',
        community_ref_snapshot TEXT NOT NULL,
        community_name_snapshot TEXT NOT NULL,
        price_label TEXT NOT NULL,
        participant_count INTEGER NOT NULL DEFAULT 0,
        total_local_kwh TEXT NOT NULL DEFAULT '0',
        total_leg_amount_chf TEXT NOT NULL DEFAULT '0',
        total_grid_kwh TEXT NOT NULL DEFAULT '0',
        total_grid_amount_chf TEXT NOT NULL DEFAULT '0',
        total_producer_credit_chf TEXT NOT NULL DEFAULT '0',
        quality_issues TEXT NOT NULL DEFAULT '',
        release_override_reason TEXT NOT NULL DEFAULT '',
        result_fingerprint TEXT NOT NULL DEFAULT '',
        fingerprint_version INTEGER NOT NULL DEFAULT 2,
        money_consumers_chf TEXT NOT NULL DEFAULT '',
        money_producers_chf TEXT NOT NULL DEFAULT '',
        money_admin_fee_chf TEXT NOT NULL DEFAULT '',
        money_rounding_chf TEXT NOT NULL DEFAULT '',
        computed_at TEXT NOT NULL,
        released_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(billing_period_id, version),
        UNIQUE(community_id, id),
        FOREIGN KEY (community_id, billing_period_id) REFERENCES billing_periods(community_id, id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_billing_runs_period ON billing_runs(community_id, billing_period_id)",
    # Which contract price applied in which part of the run (ADR-0012 pt. 2).
    """
    CREATE TABLE IF NOT EXISTS billing_run_prices (
        id INTEGER PRIMARY KEY,
        community_id INTEGER NOT NULL REFERENCES communities(id),
        billing_run_id INTEGER NOT NULL,
        contract_version_id INTEGER NOT NULL,
        valid_from TEXT NOT NULL,
        valid_until TEXT NOT NULL,
        local_rate_chf_kwh TEXT NOT NULL,
        local_rate_nt_chf_kwh TEXT,
        feed_in_rate_chf_kwh TEXT NOT NULL,
        feed_in_rate_nt_chf_kwh TEXT,
        admin_fee_chf_kwh TEXT NOT NULL,
        rate_mode TEXT NOT NULL,
        CHECK (valid_from <= valid_until),
        UNIQUE(billing_run_id, valid_from),
        FOREIGN KEY (community_id, billing_run_id) REFERENCES billing_runs(community_id, id),
        FOREIGN KEY (community_id, contract_version_id) REFERENCES contract_versions(community_id, id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_billing_run_prices_version ON billing_run_prices(community_id, contract_version_id)",
    # participant_id is NULL only for a result taken over from schema 18 whose participant
    # code was changed afterwards (participant_code_snapshot keeps what was billed).
    """
    CREATE TABLE IF NOT EXISTS billing_records (
        id INTEGER PRIMARY KEY,
        billing_run_id INTEGER NOT NULL REFERENCES billing_runs(id),
        participant_id INTEGER REFERENCES participants(id),
        participant_code_snapshot TEXT NOT NULL,
        participant_label TEXT NOT NULL,
        recipient_snapshot TEXT NOT NULL DEFAULT '',
        local_received_kwh TEXT NOT NULL DEFAULT '0',
        local_amount_chf TEXT NOT NULL DEFAULT '0',
        grid_import_kwh TEXT NOT NULL DEFAULT '0',
        grid_amount_chf TEXT NOT NULL DEFAULT '0',
        local_supplied_kwh TEXT NOT NULL DEFAULT '0',
        grid_export_kwh TEXT NOT NULL DEFAULT '0',
        producer_credit_chf TEXT NOT NULL DEFAULT '0',
        charge_chf TEXT NOT NULL DEFAULT '0',
        credit_chf TEXT NOT NULL DEFAULT '0',
        net_amount_chf TEXT NOT NULL DEFAULT '0',
        created_at TEXT NOT NULL,
        UNIQUE(billing_run_id, participant_code_snapshot)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_billing_records_participant ON billing_records(participant_id)",
    # Frozen result per metering point (E7). The kWh are NULL for results taken over from
    # schema 18: they were never stored per meter, and a released run is never recomputed.
    """
    CREATE TABLE IF NOT EXISTS billing_record_meters (
        id INTEGER PRIMARY KEY,
        billing_record_id INTEGER NOT NULL REFERENCES billing_records(id),
        meter_id INTEGER REFERENCES meters(id),
        mpid_snapshot TEXT NOT NULL,
        local_received_kwh TEXT,
        grid_import_kwh TEXT,
        local_supplied_kwh TEXT,
        grid_export_kwh TEXT,
        UNIQUE(billing_record_id, mpid_snapshot)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_billing_record_meters_meter ON billing_record_meters(meter_id)",
    # Frozen daily values per metering point (E7); a day is a calendar day in Europe/Zurich.
    """
    CREATE TABLE IF NOT EXISTS billing_meter_days (
        id INTEGER PRIMARY KEY,
        billing_run_id INTEGER NOT NULL REFERENCES billing_runs(id),
        meter_id INTEGER NOT NULL REFERENCES meters(id),
        mpid_snapshot TEXT NOT NULL,
        day TEXT NOT NULL,
        slot_count INTEGER NOT NULL CHECK (slot_count IN (92, 96, 100)),
        billed_slot_count INTEGER NOT NULL,
        import_kwh TEXT NOT NULL,
        export_kwh TEXT NOT NULL,
        local_received_kwh TEXT NOT NULL,
        local_supplied_kwh TEXT NOT NULL,
        grid_import_kwh TEXT NOT NULL,
        grid_export_kwh TEXT NOT NULL,
        UNIQUE(billing_run_id, meter_id, day)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_billing_meter_days_meter ON billing_meter_days(meter_id, day)",
    """
    CREATE TABLE IF NOT EXISTS billing_sources (
        id INTEGER PRIMARY KEY,
        billing_run_id INTEGER NOT NULL REFERENCES billing_runs(id),
        filename TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        origin TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_billing_sources_run ON billing_sources(billing_run_id)",
    # ── Documents (shareomat.database.invoicing) ──
    """
    CREATE TABLE IF NOT EXISTS billing_documents (
        id INTEGER PRIMARY KEY,
        billing_run_id INTEGER NOT NULL REFERENCES billing_runs(id),
        billing_record_id INTEGER NOT NULL REFERENCES billing_records(id),
        participant_id INTEGER REFERENCES participants(id),
        participant_code_snapshot TEXT NOT NULL,
        doc_type TEXT NOT NULL,
        number TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'issued',
        amount_chf TEXT NOT NULL,
        issue_date TEXT NOT NULL,
        due_date TEXT,
        recipient_label TEXT NOT NULL,
        recipient_email TEXT NOT NULL DEFAULT '',
        recipient_address TEXT NOT NULL DEFAULT '',
        snapshot_html TEXT NOT NULL,
        snapshot_sha256 TEXT NOT NULL,
        reminder_block_reason TEXT NOT NULL DEFAULT '',
        cancel_reason TEXT NOT NULL DEFAULT '',
        cancelled_at TEXT,
        replaces_document_id INTEGER REFERENCES billing_documents(id),
        contract_versions TEXT NOT NULL DEFAULT '',
        cancel_number TEXT,
        cancel_snapshot_html TEXT NOT NULL DEFAULT '',
        cancel_sha256 TEXT NOT NULL DEFAULT '',
        qr_payload TEXT NOT NULL DEFAULT '',
        qr_reference TEXT NOT NULL DEFAULT '',
        qr_reference_type TEXT NOT NULL DEFAULT '',
        qr_render_version TEXT NOT NULL DEFAULT '',
        qr_iban_snapshot TEXT NOT NULL DEFAULT '',
        qr_account_holder_snapshot TEXT NOT NULL DEFAULT '',
        payment_profile_version TEXT NOT NULL DEFAULT '',
        record_sha256 TEXT NOT NULL DEFAULT '',
        cancel_record_sha256 TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_billing_documents_active
        ON billing_documents(billing_record_id) WHERE status != 'cancelled'
    """,
    "CREATE INDEX IF NOT EXISTS idx_billing_documents_run ON billing_documents(billing_run_id)",
    "CREATE INDEX IF NOT EXISTS idx_billing_documents_participant ON billing_documents(participant_id)",
    "CREATE INDEX IF NOT EXISTS idx_billing_documents_replaces ON billing_documents(replaces_document_id)",
    """
    CREATE TABLE IF NOT EXISTS document_payments (
        id INTEGER PRIMARY KEY,
        document_id INTEGER NOT NULL REFERENCES billing_documents(id),
        kind TEXT NOT NULL,
        amount_chf TEXT NOT NULL,
        booked_on TEXT NOT NULL,
        reference TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        recorded_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_document_payments_document ON document_payments(document_id)",
    """
    CREATE TABLE IF NOT EXISTS document_reminders (
        id INTEGER PRIMARY KEY,
        document_id INTEGER NOT NULL REFERENCES billing_documents(id),
        level INTEGER NOT NULL,
        issue_date TEXT NOT NULL,
        open_amount_chf TEXT NOT NULL,
        snapshot_html TEXT NOT NULL,
        snapshot_sha256 TEXT NOT NULL,
        new_due_date TEXT,
        discarded_at TEXT,
        qr_payload TEXT NOT NULL DEFAULT '',
        qr_reference TEXT NOT NULL DEFAULT '',
        record_sha256 TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_document_reminders_active
        ON document_reminders(document_id, level) WHERE discarded_at IS NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS document_deliveries (
        id INTEGER PRIMARY KEY,
        document_id INTEGER NOT NULL REFERENCES billing_documents(id),
        reminder_id INTEGER REFERENCES document_reminders(id),
        item TEXT NOT NULL DEFAULT 'document',
        method TEXT NOT NULL,
        status TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        sent_by TEXT NOT NULL DEFAULT 'manual',
        recorded_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_document_deliveries_document ON document_deliveries(document_id)",
    "CREATE INDEX IF NOT EXISTS idx_document_deliveries_reminder ON document_deliveries(reminder_id)",
    # ── Settings, without secrets (ADR-0012 pt. 10); keys are checked on write ──
    """
    CREATE TABLE IF NOT EXISTS installation_settings (
        setting_key TEXT PRIMARY KEY,
        setting_value TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS community_settings (
        community_id INTEGER NOT NULL REFERENCES communities(id),
        setting_key TEXT NOT NULL,
        setting_value TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (community_id, setting_key)
    )
    """,
    # ── Shared comparison data of the installation ──
    """
    CREATE TABLE IF NOT EXISTS supplier_tariffs (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL,
        product TEXT NOT NULL DEFAULT '',
        energy_rate_ht_chf_kwh TEXT,
        energy_rate_nt_chf_kwh TEXT,
        grid_rate_ht_chf_kwh TEXT,
        grid_rate_nt_chf_kwh TEXT,
        base_price_chf_year TEXT,
        metering_price_chf_year TEXT,
        feed_in_rate_chf_kwh TEXT,
        hkn_rate_chf_kwh TEXT,
        valid_from TEXT NOT NULL,
        valid_until TEXT,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reference_prices (
        id INTEGER PRIMARY KEY,
        technology TEXT NOT NULL,
        period_start TEXT NOT NULL,
        period_end TEXT NOT NULL,
        price_chf_kwh TEXT NOT NULL,
        source TEXT NOT NULL,
        is_official INTEGER NOT NULL DEFAULT 1,
        published_at TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(technology, period_start, source)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS exchange_rates (
        id INTEGER PRIMARY KEY,
        currency TEXT NOT NULL,
        period TEXT NOT NULL,
        rate_chf TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'SNB',
        fetched_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(currency, period)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS elcom_tariffs (
        id INTEGER PRIMARY KEY,
        municipality_bfs_number TEXT NOT NULL,
        year INTEGER NOT NULL,
        category TEXT NOT NULL,
        energy_chf_kwh TEXT NOT NULL,
        grid_chf_kwh TEXT NOT NULL,
        aidfee_chf_kwh TEXT NOT NULL,
        community_fees_chf_kwh TEXT NOT NULL,
        total_chf_kwh TEXT NOT NULL,
        fixcosts_chf_year TEXT NOT NULL,
        operator_name TEXT NOT NULL DEFAULT '',
        fetched_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(municipality_bfs_number, year, category)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS data_imports (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL,
        data_type TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        valid_from TEXT,
        status TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        checksum TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    # ── Audit (never deleted; community_id NULL for installation events) ──
    """
    CREATE TABLE IF NOT EXISTS audit_events (
        id INTEGER PRIMARY KEY,
        community_id INTEGER REFERENCES communities(id),
        occurred_at TEXT NOT NULL,
        entity TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        action TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_audit_events_entity ON audit_events(community_id, entity, entity_id)",
    # ── Login (shareomat.database.auth); sessions store only the SHA-256 of the cookie token ──
    """
    CREATE TABLE IF NOT EXISTS auth_users (
        id INTEGER PRIMARY KEY,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        display_name TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL DEFAULT 'admin',
        is_installation_admin INTEGER NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1,
        password_hash TEXT NOT NULL,
        password_changed_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    # Rights per LEG (E3), prepared for P8; until then the installation admin may do everything.
    """
    CREATE TABLE IF NOT EXISTS user_leg_roles (
        user_id INTEGER NOT NULL REFERENCES auth_users(id),
        community_id INTEGER NOT NULL REFERENCES communities(id),
        role TEXT NOT NULL CHECK (role IN ('leg_admin', 'billing', 'read_only')),
        created_at TEXT NOT NULL,
        PRIMARY KEY (user_id, community_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_user_leg_roles_community ON user_leg_roles(community_id)",
    """
    CREATE TABLE IF NOT EXISTS auth_sessions (
        id INTEGER PRIMARY KEY,
        token_hash TEXT NOT NULL UNIQUE,
        user_id INTEGER NOT NULL REFERENCES auth_users(id),
        csrf_token TEXT NOT NULL,
        remember INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        auth_at TEXT NOT NULL,
        revoked_at TEXT,
        user_agent TEXT NOT NULL DEFAULT '',
        flash_msg TEXT NOT NULL DEFAULT '',
        flash_ok INTEGER NOT NULL DEFAULT 1
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id)",
    """
    CREATE TABLE IF NOT EXISTS auth_attempts (
        id INTEGER PRIMARY KEY,
        attempted_at TEXT NOT NULL,
        username TEXT NOT NULL DEFAULT '',
        client TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'login',
        success INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_auth_attempts_time ON auth_attempts(attempted_at)",
    """
    CREATE TABLE IF NOT EXISTS auth_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    # ── Live sources (ADR-0007): configuration only; live values are in live.db ──
    """
    CREATE TABLE IF NOT EXISTS live_sources (
        id INTEGER PRIMARY KEY,
        meter_id INTEGER NOT NULL REFERENCES meters(id),
        source_type TEXT NOT NULL,
        adapter TEXT NOT NULL,
        source_key TEXT NOT NULL,
        measurement_mode TEXT NOT NULL CHECK (measurement_mode IN ('import_export', 'signed', 'import_only')),
        sign_convention TEXT CHECK (sign_convention IS NULL OR sign_convention IN ('positive_is_import', 'positive_is_export')),
        no_export_note TEXT NOT NULL DEFAULT '',
        adapter_config TEXT NOT NULL DEFAULT '{}',
        max_power_w REAL NOT NULL CHECK (max_power_w > 0),
        freshness_evidence TEXT NOT NULL CHECK (freshness_evidence IN ('A', 'B', 'C')),
        identity_basis TEXT NOT NULL DEFAULT '',
        identity_note TEXT NOT NULL DEFAULT '',
        identity_verified_at TEXT,
        state TEXT NOT NULL CHECK (state IN ('testing', 'active', 'retired')),
        activated_at TEXT,
        retired_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK (
            (source_type = 'emsomat' AND adapter = 'emsomat_local')
            OR (source_type = 'home_assistant' AND adapter = 'ha_mqtt')
            OR (source_type = 'external' AND adapter IN ('wan_sparkplug', 'gateway_mqtt'))
        ),
        CHECK ((measurement_mode = 'signed') = (sign_convention IS NOT NULL)),
        CHECK (measurement_mode != 'import_only' OR no_export_note != '')
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_live_sources_meter_active ON live_sources(meter_id) WHERE state = 'active'",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_live_sources_key_open ON live_sources(source_key) WHERE state IN ('testing', 'active')",
    "CREATE INDEX IF NOT EXISTS idx_live_sources_meter ON live_sources(meter_id)",
    """
    CREATE TABLE IF NOT EXISTS live_meter_states (
        meter_id INTEGER PRIMARY KEY REFERENCES meters(id) ON DELETE CASCADE,
        state TEXT NOT NULL CHECK (state IN ('no_measurement')),
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS live_source_channels (
        id INTEGER PRIMARY KEY,
        live_source_id INTEGER NOT NULL REFERENCES live_sources(id) ON DELETE CASCADE,
        quantity TEXT NOT NULL CHECK (quantity IN ('import', 'export', 'signed')),
        channel_ref TEXT NOT NULL,
        UNIQUE(live_source_id, quantity)
    )
    """,
    # Copy of the quarter-hour values used by the forecast for Emsomat (B5); goes with P9.
    """
    CREATE TABLE IF NOT EXISTS meter_readings (
        id INTEGER PRIMARY KEY,
        meter_id TEXT NOT NULL,
        slot_start TEXT NOT NULL,
        direction TEXT NOT NULL,
        value_kwh REAL NOT NULL,
        quality TEXT NOT NULL DEFAULT 'valid',
        source_file TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,
        UNIQUE(meter_id, slot_start, direction)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_meter_readings_slot ON meter_readings(slot_start)",
    # ── Revision counter per LEG (ADR-0012 pt. 7): every change of data the billing of the LEG depends on
    # raises communities.data_revision in the same transaction; a release compares it before and after its
    # recomputation. Logins, billing runs and documents don't count, neither does another LEG.
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_participants_insert AFTER INSERT ON participants
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_participants_update AFTER UPDATE ON participants
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_participants_delete AFTER DELETE ON participants
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = OLD.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_memberships_insert AFTER INSERT ON memberships
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_memberships_update AFTER UPDATE ON memberships
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_memberships_delete AFTER DELETE ON memberships
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = OLD.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_meters_insert AFTER INSERT ON meters
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_meters_update AFTER UPDATE ON meters
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_meters_delete AFTER DELETE ON meters
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = OLD.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_meter_assignments_insert AFTER INSERT ON meter_assignments
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_meter_assignments_update AFTER UPDATE ON meter_assignments
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_meter_assignments_delete AFTER DELETE ON meter_assignments
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = OLD.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_contract_versions_insert AFTER INSERT ON contract_versions
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_contract_versions_update AFTER UPDATE ON contract_versions
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_contract_versions_delete AFTER DELETE ON contract_versions
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = OLD.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_participant_contract_insert AFTER INSERT ON participant_contract
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_participant_contract_update AFTER UPDATE ON participant_contract
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_participant_contract_delete AFTER DELETE ON participant_contract
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = OLD.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_community_settings_insert AFTER INSERT ON community_settings
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_community_settings_update AFTER UPDATE ON community_settings
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_community_settings_delete AFTER DELETE ON community_settings
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = OLD.community_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_revision_communities_update
    AFTER UPDATE OF community_ref, vnb_confirmed_start, eic_code, archived_at ON communities
    BEGIN
        UPDATE communities SET data_revision = data_revision + 1 WHERE id = NEW.id;
    END
    """,
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    )
    """,
)


# Additive column changes after schema 19: table -> {column: DDL fragment with a fixed default}.
# CREATE TABLE IF NOT EXISTS above only helps new installations; init_db() adds a missing column to an
# existing table with ALTER TABLE ... ADD COLUMN (AGENTS.md: schema changes are additive). Empty in 19.
COLUMN_ADDITIONS: dict[str, dict[str, str]] = {
    # User administration (0.6.42, ADR-0020): an account with a start password must set its own first.
    "auth_users": {"password_change_required": "INTEGER NOT NULL DEFAULT 0"},
}


def community_key(row_id: int) -> str:
    """The LEG key Shareomat gives the community with this row id (E1): leg-0001, never reused."""
    return f"leg-{row_id:04d}"
