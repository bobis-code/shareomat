# -*- coding: utf-8 -*-
"""
File: tests/contract_price.py

Purpose:
    Test helper: give a test installation a LEG price. Since schema 19 the
    price exists only in a published contract version (ADR-0012 pt. 2), so
    this writes one (with the prices of the given Tariff) and makes every
    participant an effective member of it: membership, signature, grid
    operator confirmation, and the confirmed LEG start. That is what billing
    needs before it counts a participant.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine (tests)

Notes:
    Written directly with SQL on purpose: the publishing workflow enforces
    notice periods from today, while tests bill fixed past dates. The admin
    fee is local - feed-in when the Tariff gives none, so that every version
    keeps "Bezugspreis = Produzentenvergütung + Verwaltungsgebühr" (the
    billing check for contract prices). grid_rate_chf_kwh of the Tariff is
    ignored: the contract has no grid price.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from shareomat.database.community import ensure_community_row_id
from shareomat.database.sqlite import connect
from shareomat.models.tariff import Tariff

_EARLY = "2000-01-01"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def enroll_all(db_path: Path, *, joined_at: date | None = None) -> None:
    """Every participant without one gets a membership, signed and confirmed, on every published version."""
    now = _now()
    with connect(db_path) as conn:
        with conn:
            leg = ensure_community_row_id(conn)
            conn.execute("UPDATE communities SET vnb_confirmed_start = COALESCE(vnb_confirmed_start, ?), "
                         "community_ref = CASE WHEN community_ref = '' THEN 'TEST-LEG' ELSE community_ref END "
                         "WHERE id = ?", (_EARLY, leg))
            for p in conn.execute("SELECT id FROM participants WHERE community_id = ?", (leg,)).fetchall():
                membership = conn.execute("SELECT id FROM memberships WHERE participant_id = ? ORDER BY id LIMIT 1",
                                          (p["id"],)).fetchone()
                if membership is None:
                    membership_id = conn.execute(
                        "INSERT INTO memberships (community_id, participant_id, joined_at, vnb_notified_at, "
                        "vnb_confirmed_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (leg, p["id"], joined_at.isoformat() if joined_at else None, _EARLY, _EARLY, now, now),
                    ).lastrowid
                else:
                    membership_id = membership["id"]
                for v in conn.execute("SELECT id, version FROM contract_versions WHERE community_id = ? AND status = "
                                      "'published'", (leg,)).fetchall():
                    exists = conn.execute("SELECT 1 FROM participant_contract WHERE membership_id = ? AND "
                                          "contract_version_id = ?", (membership_id, v["id"])).fetchone()
                    if exists:
                        continue
                    conn.execute(
                        "INSERT INTO participant_contract (community_id, membership_id, contract_version_id, "
                        "accepted_at, accepted_version, acceptance_method, signed_at, signed_by, created_at) "
                        "VALUES (?, ?, ?, ?, ?, 'paper', ?, 'Test', ?)",
                        (leg, membership_id, v["id"], _EARLY, v["version"], _EARLY, now),
                    )


def remove_contracts(db_path: Path) -> None:
    """No contract at all (and no memberships): for a test that publishes its own through the workflow."""
    with connect(db_path) as conn:
        with conn:
            for table in ("participant_contract", "memberships", "contract_versions"):
                conn.execute(f"DELETE FROM {table}")


def publish_price(db_path: Path, tariff: Tariff) -> int:
    """A published contract version with the prices and validity of `tariff`; returns its id."""
    admin_fee = tariff.admin_fee_chf_kwh
    if not admin_fee:
        admin_fee = max(tariff.local_rate_chf_kwh - tariff.feed_in_rate_chf_kwh, Decimal(0))
    now = _now()
    with connect(db_path) as conn:
        with conn:
            leg = ensure_community_row_id(conn)
            version = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM contract_versions WHERE community_id = ?",
                                   (leg,)).fetchone()[0]
            version_id = conn.execute(
                """
                INSERT INTO contract_versions (community_id, version, status, contract_text_snapshot, valid_from,
                    valid_until, local_rate_chf_kwh, local_rate_nt_chf_kwh, feed_in_rate_chf_kwh,
                    feed_in_rate_nt_chf_kwh, admin_fee_chf_kwh, rate_mode, published_at, created_at, updated_at)
                VALUES (?, ?, 'published', 'Testvertrag', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (leg, version, (tariff.valid_from or date(2000, 1, 1)).isoformat(),
                 tariff.valid_until.isoformat() if tariff.valid_until else None,
                 str(tariff.local_rate_chf_kwh),
                 str(tariff.local_rate_nt_chf_kwh) if tariff.local_rate_nt_chf_kwh is not None else None,
                 str(tariff.feed_in_rate_chf_kwh),
                 str(tariff.feed_in_rate_nt_chf_kwh) if tariff.feed_in_rate_nt_chf_kwh is not None else None,
                 str(admin_fee), tariff.rate_mode, now, now, now),
            ).lastrowid
    enroll_all(db_path)
    return version_id
