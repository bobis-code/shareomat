# -*- coding: utf-8 -*-
"""Regression tests for the billing quality findings of the 26.10.2026 review (S3, S5, S8, S12, S17, S-04..S-10).

Since P2b (ADR-0012) on official SDAT data: the meter values of each test are
delivered as the grid operator's monthly E66/E31 (tests/official_delivery.py).
The CSV-specific parts of the review are in tests/test_csv_path_quality.py.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from shareomat.config import PathConfig, RuntimeConfig
from shareomat.database.audit import list_events
from shareomat.database.billing import (
    BillingWorkflowError,
    _period_bounds,
    _slots_in_local_day,
    compute_billing_preview,
    get_billing_run,
    release_billing_run,
    save_draft,
)
from shareomat.database.community import save_community
from shareomat.database.meters import create_meter
from shareomat.database.participants import create_participant
from shareomat.database.sqlite import init_db
from tests.contract_price import enroll_all, publish_price, remove_contracts
from shareomat.models.community import Community
from shareomat.models.meter import Meter
from shareomat.models.participant import Participant
from shareomat.models.tariff import Tariff
from tests.official_delivery import deliver, mpid, use_official_data

ZURICH = ZoneInfo("Europe/Zurich")
M1, M2, M3, M4, M5 = (mpid(n) for n in range(1, 6))


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "shareomat.db"
    init_db(path)
    save_community(path, Community(community_id="ZEV-001", name="Test"))
    create_participant(path, Participant("solar", "Solar PV"))
    create_participant(path, Participant("cons_a", "Consumer A"))
    create_participant(path, Participant("prosumer", "Prosumer"))
    create_meter(path, Meter(M1, "solar", "PV", "producer"))
    create_meter(path, Meter(M2, "cons_a", "Bezug", "consumer"))
    create_meter(path, Meter(M3, "prosumer", "Haus", "producer_consumer"))
    publish_price(path, Tariff(
        local_rate_chf_kwh=Decimal("0.11"), grid_rate_chf_kwh=Decimal("0"),
        feed_in_rate_chf_kwh=Decimal("0.11"), valid_from=date(2020, 1, 1),
    ))
    use_official_data(path)
    return path


@pytest.fixture
def runtime(tmp_path):
    for name in ("inbox", "archive", "reports", "state"):
        (tmp_path / name).mkdir()
    return RuntimeConfig(paths=PathConfig(
        inbox=tmp_path / "inbox", archive=tmp_path / "archive",
        reports=tmp_path / "reports", state=tmp_path / "state",
    ))


_ALL_CHANNELS_ONE_SLOT = [
    ("2027-07-01T10:00:00+00:00", M1, "1.0", "export"),
    ("2027-07-01T10:00:00+00:00", M2, "1.0", "import"),
    ("2027-07-01T10:00:00+00:00", M3, "0", "import"),
    ("2027-07-01T10:00:00+00:00", M3, "0", "export"),
]
JULY_1 = date(2027, 7, 1)
JULY_1_START = datetime(2027, 6, 30, 22, 0, tzinfo=timezone.utc)   # 01.07.2027 00:00 local


def _all_channels_one_day() -> list[tuple]:
    """Every channel of every meter for all 96 quarter hours of 01.07.2027 (official data has no gaps)."""
    rows = []
    for slot in range(96):
        stamp = JULY_1_START + timedelta(minutes=15 * slot)
        rows += [(stamp, M1, "1.0", "export"), (stamp, M2, "1.0", "import"),
                 (stamp, M3, "0", "import"), (stamp, M3, "0", "export")]
    return rows


def _line(preview, pid):
    return next(i for i in preview.line_items if i.participant_id == pid)


# ── S5 local month bounds, DST quarter hours ────────────────────────────────


def test_month_starts_at_swiss_midnight():
    start, end = _period_bounds(date(2026, 11, 1), date(2026, 11, 30))
    assert start == datetime(2026, 10, 31, 23, 0, tzinfo=timezone.utc)
    assert end == datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc)
    start_summer, _ = _period_bounds(date(2027, 7, 1), date(2027, 7, 31))
    assert start_summer == datetime(2027, 6, 30, 22, 0, tzinfo=timezone.utc)


def test_dst_days_have_92_and_100_quarter_hours():
    assert _slots_in_local_day(date(2027, 3, 28)) == 92
    assert _slots_in_local_day(date(2026, 10, 25)) == 100
    assert _slots_in_local_day(date(2026, 11, 1)) == 96


def test_first_local_hour_of_november_is_billed_in_november(db_path, runtime):
    # 01.11.2026 00:30 local = 31.10.2026 23:30 UTC
    deliver(db_path, db_path.parent, [
        ("2026-10-31T23:30:00+00:00", M1, "1.0", "export"),
        ("2026-10-31T23:30:00+00:00", M2, "1.0", "import"),
        ("2026-10-31T23:30:00+00:00", M3, "0", "import"),     # every meter has a value in a billed quarter hour
        ("2026-10-31T23:30:00+00:00", M3, "0", "export"),
    ])
    november = compute_billing_preview(db_path, runtime, date(2026, 11, 1), date(2026, 11, 30))
    october = compute_billing_preview(db_path, runtime, date(2026, 10, 1), date(2026, 10, 31))
    assert _line(november, "cons_a").local_received_kwh == Decimal("1.0")
    assert not october.line_items


# ── S6 duplicates ───────────────────────────────────────────────────────────






# ── S3 / S12 producer credit, rounding, prosumer netting ────────────────────


def test_producer_credit_is_stored_and_prosumer_is_netted(db_path, runtime):
    deliver(db_path, db_path.parent, [
        ("2027-07-01T10:00:00+00:00", M1, "1.0", "export"),
        ("2027-07-01T10:00:00+00:00", M3, "0.333", "export"),
        ("2027-07-01T10:00:00+00:00", M3, "0", "import"),
        ("2027-07-01T10:00:00+00:00", M2, "1.0", "import"),
        ("2027-07-01T11:00:00+00:00", M3, "0.5", "import"),
        ("2027-07-01T11:00:00+00:00", M3, "0", "export"),
        ("2027-07-01T11:00:00+00:00", M2, "0", "import"),
        ("2027-07-01T11:00:00+00:00", M1, "0.5", "export"),
    ])
    preview = compute_billing_preview(db_path, runtime, date(2027, 7, 1), date(2027, 7, 31))
    solar, cons, pros = _line(preview, "solar"), _line(preview, "cons_a"), _line(preview, "prosumer")
    # Σ consumer charges == Σ producer credits (same price, no fee), before rounding.
    assert sum(i.local_amount_chf for i in preview.line_items) == sum(i.producer_credit_chf for i in preview.line_items)
    assert solar.producer_credit_chf > 0 and solar.charge_chf == Decimal("0.00")
    # Prosumer: separate charge and credit, net = charge - credit, all rounded to 0.01.
    assert pros.charge_chf == pros.local_amount_chf.quantize(Decimal("0.01"))
    assert pros.credit_chf == pros.producer_credit_chf.quantize(Decimal("0.01"))
    assert pros.net_amount_chf == pros.charge_chf - pros.credit_chf
    assert cons.net_amount_chf == cons.charge_chf

    run = save_draft(db_path, preview)
    stored = {i.participant_id: i for i in get_billing_run(db_path, run.id).line_items}
    assert stored["solar"].producer_credit_chf == solar.producer_credit_chf
    assert stored["prosumer"].net_amount_chf == pros.net_amount_chf
    assert get_billing_run(db_path, run.id).run.total_producer_credit_chf == preview.total_producer_credit_chf


# ── S8 quality gate ─────────────────────────────────────────────────────────


def test_a_missing_value_leaves_its_quarter_hour_out_for_the_whole_leg(db_path, runtime):
    """Operator's decision 28.11.2026: a quarter hour with a missing value is not billed for anyone.

    The grid operator allocated 1 kWh LEG energy from solar (M1) to cons_a (M2) at 10:00, but the
    delivery lacks cons_a's residual value there. Billing only solar's side would credit 1 kWh nobody
    pays for; the whole quarter hour goes, the money balance stays exact, release needs a reason.
    """
    gap = datetime(2027, 7, 1, 10, 0, tzinfo=timezone.utc)
    deliver(db_path, db_path.parent, _all_channels_one_day(), missing=[(gap, M2, "import", "residual")])
    preview = compute_billing_preview(db_path, runtime, JULY_1, JULY_1)
    availability = preview.availability
    assert availability.hard_issues == []
    soft = availability.blocking_issues
    assert any(f"Messpunkt {M2} (Bezug): 1 von 96 Viertelstunden ohne Messwert" in i for i in soft)
    assert any("Nicht abgerechnet: 1 Viertelstunde(n)" in i and "1.000 kWh LEG-Energie" in i for i in soft)
    assert _line(preview, "cons_a").local_received_kwh == Decimal("95")
    assert _line(preview, "solar").local_supplied_kwh == Decimal("95")
    assert preview.money.consumers - preview.money.producers == preview.money.admin_fee + preview.money.rounding
    run = save_draft(db_path, preview)
    with pytest.raises(BillingWorkflowError, match="Freigabe gesperrt"):
        release_billing_run(db_path, run.id)
    released = release_billing_run(db_path, run.id, override_reason="EBL liefert den Wert nach, Viertelstunde fehlt")
    assert released.status == "released"


def test_a_meter_without_any_value_stays_a_hard_issue(db_path, runtime):
    """Not a gap but a missing meter: never releasable."""
    deliver(db_path, db_path.parent, [r for r in _all_channels_one_day() if r[1] != M2])
    availability = compute_billing_preview(db_path, runtime, JULY_1, JULY_1).availability
    assert f"Messpunkt {M2}: keine Messwerte für Bezug im ganzen Zeitraum." in availability.hard_issues


def test_soft_issue_blocks_release_unless_a_reason_is_given(db_path, runtime):
    """Substitute values (quality 56) are releasable, but only with a written reason that is audited."""
    deliver(db_path, db_path.parent, _all_channels_one_day(), conditions={JULY_1_START: "56"})
    preview = compute_billing_preview(db_path, runtime, JULY_1, JULY_1)
    assert any("Ersatzwerte" in i for i in preview.availability.blocking_issues)
    assert preview.availability.hard_issues == []
    run = save_draft(db_path, preview)
    with pytest.raises(BillingWorkflowError, match="Freigabe gesperrt"):
        release_billing_run(db_path, run.id)
    released = release_billing_run(db_path, run.id, override_reason="Probelauf, Daten unvollständig")
    assert released.release_override_reason == "Probelauf, Daten unvollständig"
    assert "Begründung: Probelauf" in list_events(db_path, entity="billing_run", entity_id=run.id)[0].detail


def test_complete_month_passes_the_gate(db_path, runtime):
    rows = []
    t = datetime(2027, 1, 31, 23, 0, tzinfo=timezone.utc)   # 01.02.2027 00:00 local
    end = datetime(2027, 2, 28, 23, 0, tzinfo=timezone.utc)
    while t < end:
        stamp = t.isoformat()
        rows += [(stamp, M1, "0.5", "export"), (stamp, M2, "0.3", "import"),
                 (stamp, M3, "0", "import"), (stamp, M3, "0", "export")]
        t += timedelta(minutes=15)
    deliver(db_path, db_path.parent, rows)
    preview = compute_billing_preview(db_path, runtime, date(2027, 2, 1), date(2027, 2, 28))
    assert preview.availability.blocking_issues == []
    run = save_draft(db_path, preview)
    assert release_billing_run(db_path, run.id).status == "released"


# ── S13 / S14 input validation ──────────────────────────────────────────────








# ── S11 reports are never overwritten ───────────────────────────────────────





# ── S17 billed meters keep their participant ────────────────────────────────


def test_billed_meter_cannot_be_moved_to_another_participant(db_path, runtime):
    from shareomat.database.meters import update_meter
    deliver(db_path, db_path.parent, _all_channels_one_day())
    run = save_draft(db_path, compute_billing_preview(db_path, runtime, JULY_1, JULY_1))
    update_meter(db_path, M2, Meter(M2, "prosumer", "Bezug", "consumer"))   # draft only: still allowed
    update_meter(db_path, M2, Meter(M2, "cons_a", "Bezug", "consumer"))
    release_billing_run(db_path, run.id, override_reason="Test")
    with pytest.raises(ValueError, match="freigegebenen Abrechnung"):
        update_meter(db_path, M2, Meter(M2, "prosumer", "Bezug", "consumer"))
    update_meter(db_path, M2, Meter(M2, "cons_a", "Bezug neu", "consumer"))  # other edits stay possible



# ── v3 review: S-04/S-05/S-06/S-09/S-10/S-11/S-14 ───────────────────────────


def test_nothing_billable_is_a_hard_error(db_path, runtime):
    """S-04: a period without any LEG quantity can never be released, not even with a reason."""
    deliver(db_path, db_path.parent, [("2027-07-01T10:00:00+00:00", M2, "1.0", "import")])
    preview = compute_billing_preview(db_path, runtime, date(2027, 7, 1), date(2027, 7, 31))
    assert any("Keine abrechenbaren LEG-Mengen" in i for i in preview.availability.hard_issues)
    run = save_draft(db_path, preview)
    with pytest.raises(BillingWorkflowError, match="nicht übersteuerbare"):
        release_billing_run(db_path, run.id, override_reason="trotzdem")


def test_contract_without_signed_members_cannot_be_released(db_path, runtime, monkeypatch):
    """S-04 reproduced: published contract + confirmed start, but nobody signed -> hard block."""
    import shareomat.database.contract_versions as cv
    from shareomat.database.contract_versions import publish_version, save_draft_version
    from shareomat.models.contract import ContractVersion

    class _Today(date):
        @classmethod
        def today(cls):
            return date(2027, 5, 1)

    monkeypatch.setattr(cv, "date", _Today)
    remove_contracts(db_path)                    # this test publishes its own contract, nobody signed
    save_community(db_path, Community(community_id="ZEV-001", name="Test", vnb_confirmed_start=date(2027, 6, 1)))
    use_official_data(db_path)   # save_community replaced the community, its receiver EIC included
    publish_version(db_path, save_draft_version(db_path, ContractVersion(
        community_id="", version=0, status="draft", contract_text_snapshot="<p>v</p>",
        local_rate_chf_kwh=Decimal("0.11"), feed_in_rate_chf_kwh=Decimal("0.11"), grid_operator="EBL",
        representative_name="R", representative_address_line="A", representative_postal_code="1",
        representative_city="C", representative_email="e@x.ch", valid_from=date(2027, 6, 1))).id)
    monkeypatch.setattr(cv, "date", date)
    deliver(db_path, db_path.parent, _ALL_CHANNELS_ONE_SLOT)
    preview = compute_billing_preview(db_path, runtime, date(2027, 7, 1), date(2027, 7, 31))
    assert preview.line_items == []
    assert any("Keine abrechenbaren" in i for i in preview.availability.hard_issues)
    run = save_draft(db_path, preview)
    with pytest.raises(BillingWorkflowError):
        release_billing_run(db_path, run.id, override_reason="Probelauf")


def test_missing_export_channel_of_a_prosumer_is_detected(db_path, runtime):
    """S-09: an import value in the slot must not hide a missing export series."""
    deliver(db_path, db_path.parent, [
        ("2027-07-01T10:00:00+00:00", M1, "1.0", "export"),
        ("2027-07-01T10:00:00+00:00", M2, "1.0", "import"),
        ("2027-07-01T10:00:00+00:00", M3, "0.2", "import"),   # export series of M3 missing entirely
    ])
    preview = compute_billing_preview(db_path, runtime, date(2027, 7, 1), date(2027, 7, 31))
    assert f"Messpunkt {M3}: keine Messwerte für Einspeisung im ganzen Zeitraum." in preview.availability.hard_issues


def test_cents_reconcile_with_three_consumers(db_path, runtime):
    """S-10 reproduced: 3 x 0.0154 CHF and one producer 0.0462 CHF -> charges 0.05 total == credit 0.05."""
    create_participant(db_path, Participant("cons_b", "Consumer B"))
    create_participant(db_path, Participant("cons_c", "Consumer C"))
    create_meter(db_path, Meter(M4, "cons_b", "Bezug B", "consumer"))
    create_meter(db_path, Meter(M5, "cons_c", "Bezug C", "consumer"))
    enroll_all(db_path)                          # they join after the test price was published
    rows = [("2027-07-01T10:00:00+00:00", M1, "0.42", "export"),
            ("2027-07-01T10:00:00+00:00", M3, "0", "import"), ("2027-07-01T10:00:00+00:00", M3, "0", "export")]
    rows += [("2027-07-01T10:00:00+00:00", m, "0.14", "import") for m in (M2, M4, M5)]
    deliver(db_path, db_path.parent, rows)
    preview = compute_billing_preview(db_path, runtime, date(2027, 7, 1), date(2027, 7, 31))
    charges = sorted(i.charge_chf for i in preview.line_items if i.local_received_kwh > 0)
    assert charges == [Decimal("0.01"), Decimal("0.02"), Decimal("0.02")]
    assert sum(i.charge_chf for i in preview.line_items) == sum(i.credit_chf for i in preview.line_items) == Decimal("0.05")


def test_release_refuses_when_data_changed_since_draft(db_path, runtime):
    """S-06: a later delivery after saving the draft forces a recomputation."""
    deliver(db_path, db_path.parent, _all_channels_one_day())
    run = save_draft(db_path, compute_billing_preview(db_path, runtime, date(2027, 7, 1), date(2027, 7, 31)))
    deliver(db_path, db_path.parent, [("2027-07-02T10:00:00+00:00", M1, "1.0", "export"),
                                      ("2027-07-02T10:00:00+00:00", M2, "1.0", "import")], name="nachtrag")
    with pytest.raises(BillingWorkflowError, match="geändert"):
        release_billing_run(db_path, run.id, override_reason="Test", runtime=runtime)




