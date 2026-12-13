# -*- coding: utf-8 -*-
"""0.6.62 (operator, 13.12.2026): check points name their days, the E31 check compares per day, release
point by point with a reason each, and a discarded draft can be deleted (ADR-0035). Synthetic data only."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest

from shareomat.database import billing
from shareomat.web.pages import billing as billing_page
from shareomat.web.rendering import FormError, Redirect, RequestContext
from shareomat.web.state import get_state
from tests.sdat_fixtures import CONSUMER, PRODUCER, Document, leg_day
from tests.test_sdat_import_and_billing import MONTH_END, MONTH_START, SLOTS, _import, leg  # noqa: F401

FIRST, LAST = date(2026, 12, 1), date(2026, 12, 4)
THIRD = MONTH_START + timedelta(days=2)          # 03.12.2026 00:00 local
AREA = "12Y-TESTAREA000X"


def _gappy_month(db, tmp, producer_gap: int = 46, e31_differs: bool = True) -> None:
    """Monthly delivery with values for 03.–04.12. only, the producer lacks the last `producer_gap` quarter
    hours of 04.12.; E31 for 01.–03.12., one quarter hour of 03.12. 0.001 kWh more LEG energy than E66."""
    n = 2 * SLOTS
    series = leg_day(["2.000"] * n, ["1.500"] * n, ["3.000"] * n, ["1.500"] * n, start=THIRD)
    for s in series:
        if s.point == PRODUCER and producer_gap:
            s.values = s.values[:n - producer_gap]
    _import(db, tmp, "month.xml", Document(series=series, report_start=MONTH_START, report_end=MONTH_END))
    m = 3 * SLOTS
    consumer_local = ["1.500"] * m
    if e31_differs:
        consumer_local[2 * SLOTS + 5] = "1.501"
    e31 = leg_day(["2.000"] * m, consumer_local, ["3.000"] * m, ["1.500"] * m, start=MONTH_START)
    for s in e31:
        s.point = AREA
    _import(db, tmp, "e31.xml", Document(document_type="E31", document_id="E31", series=e31,
                                         report_start=MONTH_START, report_end=MONTH_END))


def _soft(db, runtime) -> list[str]:
    availability = billing.compute_billing_preview(db, runtime, FIRST, LAST).availability
    assert availability.hard_issues == []
    return [i for i in availability.blocking_issues if i not in availability.hard_issues]


# ── the check points say which days ──


def test_check_points_name_the_missing_days(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp)
    soft = _soft(db, runtime)
    assert (f"Messpunkt {CONSUMER} (Bezug): 192 von 384 Viertelstunden ohne Messwert (ganze Tage 01.12.–02.12.). "
            "Beim Netzbetreiber nachfordern oder Beitritt / bestätigten LEG-Start prüfen.") in soft
    assert any(i.startswith(f"Messpunkt {PRODUCER} (Einspeisung): 238 von 384 Viertelstunden ohne Messwert "
                            "(ganze Tage 01.12.–02.12.; teilweise 04.12. (46)).") for i in soft)
    assert ("Nicht abgerechnet: 238 Viertelstunde(n) mit fehlenden Werten des Netzbetreibers (ganze Tage "
            "01.12.–02.12.; teilweise 04.12. (46)), für alle Teilnehmer (mindestens 69.000 kWh LEG-Energie, für "
            "192 Viertelstunde(n) unbekannt). Freigabe nur mit Begründung.") in soft


def test_left_out_energy_without_any_value_is_unknown_not_zero(leg):
    """Until 0.6.61 the page said «zusammen 0.000 kWh LEG-Energie» for days the grid operator never delivered."""
    db, runtime, tmp = leg
    _gappy_month(db, tmp, producer_gap=0)
    [left_out] = [i for i in _soft(db, runtime) if i.startswith("Nicht abgerechnet")]
    assert "(ganze Tage 01.12.–02.12.)" in left_out
    assert "LEG-Energie unbekannt, der Netzbetreiber hat keine Werte geliefert" in left_out
    assert "0.000 kWh" not in left_out


def test_day_ranges_are_short_and_carry_the_year_only_across_a_year():
    assert billing._day_ranges([date(2026, 11, d) for d in (6, 1, 2, 3, 4, 5, 9)]) == "01.11.–06.11., 09.11."
    assert billing._day_ranges([date(2026, 12, 31), date(2027, 1, 1)]) == "31.12.2026–01.01.2027"
    assert billing._where_missing({date(2026, 11, 1): 96}) == "ganzer Tag 01.11."
    many = {date(2026, 11, d): 1 for d in range(1, 13)}
    assert billing._where_missing(many).endswith("10.11. (1) und 2 weitere Tage")


# ── E31 per day ──


def test_e31_check_compares_per_day(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp)
    e31 = [i for i in _soft(db, runtime) if i.startswith("E31-Kontrolle")]
    assert e31 == [
        "E31-Kontrolle: Für 01.12.–02.12. fehlen die E66-Werte; laut E31 gab es dort LEG-Energie "
        "(Verbrauch 288.000 kWh, Einspeisung 288.000 kWh). Sie wird nicht abgerechnet.",
        "E31-Kontrolle: Für 04.12. fehlen die E31-Summen (Kontrolle dort nicht möglich).",
        "E31-Kontrolle: An 1 Tag(en) mit E66-Werten weicht die Summe der E66 von E31 ab, grösste Abweichung "
        "0.001 kWh (Verbrauch/LEG-Energie, Verbrauch/Restenergie): 03.12. (0.001 kWh).",
    ]


def test_e31_equal_on_the_days_with_e66_gives_no_difference_point(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp, e31_differs=False)
    e31 = [i for i in _soft(db, runtime) if i.startswith("E31-Kontrolle")]
    assert len(e31) == 2 and not any("weicht" in i for i in e31)


# ── release point by point ──


def _draft(db, runtime) -> int:
    return billing.save_draft(db, billing.compute_billing_preview(db, runtime, FIRST, LAST)).id


def _post(run_id: int, action: str, **form):
    ctx = RequestContext(method="POST", ingress_path="", segments=[str(run_id), action],
                         form={"csrf_token": get_state().csrf_token, **form})
    return billing_page.handle_post(ctx)


def _get(*segments) -> str:
    return billing_page.handle_get(RequestContext(method="GET", ingress_path="", segments=[str(s) for s in segments]))


def test_release_needs_every_point_ticked_and_reasoned(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp)
    run_id = _draft(db, runtime)
    points = billing.get_billing_run(db, run_id).run.quality_issues
    assert len(points) >= 4
    page = _get(run_id)
    assert "Freigabe Punkt für Punkt" in page and 'name="checked_1"' in page and f'name="reason_{len(points)}"' in page

    form = {f"checked_{n}": "1" for n in range(1, len(points) + 1)}
    form |= {f"reason_{n}": f"Grund {n}" for n in range(1, len(points) + 1)}
    for missing in ({"checked_2": ""}, {"reason_3": "  "}):
        with pytest.raises(FormError) as refused:
            _post(run_id, "release", **(form | missing))
        assert "Prüfpunkt" in str(refused.value) and billing.get_billing_run(db, run_id).run.status == "draft"
    with pytest.raises(FormError) as refused:
        _post(run_id, "release")
    assert ", ".join(str(n) for n in range(1, len(points) + 1)) in str(refused.value)

    with pytest.raises(Redirect):
        _post(run_id, "release", **form)
    run = billing.get_billing_run(db, run_id).run
    assert run.status == "released"
    for number, point in enumerate(points, start=1):
        assert f"{number}. {point}\n   Begründung: Grund {number}" in run.release_override_reason
    page = _get(run_id)
    assert "Grund 1" in page and "Freigabe Punkt für Punkt" not in page and "<ul><li>" not in page


def test_an_old_single_reason_still_lists_its_points(leg):
    """Released before 0.6.62: one sentence for all points; the page lists the points below it."""
    db, runtime, tmp = leg
    _gappy_month(db, tmp)
    run_id = _draft(db, runtime)
    billing.release_billing_run(db, run_id, override_reason="Ein Grund für alles")
    page = _get(run_id)
    assert "Ein Grund für alles" in page and "<ul><li>" in page


# ── delete a discarded draft (ADR-0035) ──


def _rows(db, run_id: int) -> dict[str, int]:
    conn = sqlite3.connect(db)
    try:
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t} WHERE billing_run_id = ?", (run_id,)).fetchone()[0]
                  for t in ("billing_records", "billing_meter_days", "billing_sources", "billing_run_prices")}
        counts["billing_record_meters"] = conn.execute("SELECT COUNT(*) FROM billing_record_meters").fetchone()[0]
        counts["billing_runs"] = conn.execute("SELECT COUNT(*) FROM billing_runs WHERE id = ?",
                                              (run_id,)).fetchone()[0]
        counts["deleted_events"] = conn.execute(
            "SELECT COUNT(*) FROM audit_events WHERE entity = 'billing_run' AND entity_id = ? AND action = 'deleted'",
            (str(run_id),)).fetchone()[0]
    finally:
        conn.close()
    return counts


def test_a_discarded_draft_is_deleted_with_everything_stored_for_it(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp)
    run_id = _draft(db, runtime)
    before = _rows(db, run_id)
    assert all(before[t] for t in ("billing_records", "billing_meter_days", "billing_sources", "billing_run_prices",
                                   "billing_record_meters", "billing_runs"))
    with pytest.raises(Redirect):
        _post(run_id, "cancel")
    assert "Verworfen" in _get(run_id) and "Löschen" in _get()

    with pytest.raises(Redirect) as done:
        _post(run_id, "delete")
    assert done.value.location.rstrip("/").endswith("billing")
    after = _rows(db, run_id)
    assert after == {"billing_records": 0, "billing_meter_days": 0, "billing_sources": 0, "billing_run_prices": 0,
                     "billing_record_meters": 0, "billing_runs": 0, "deleted_events": 1}
    assert "Noch keine Abrechnungen erstellt." in _get()


def test_a_draft_or_a_run_that_was_ever_released_is_never_deleted(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp)
    run_id = _draft(db, runtime)
    with pytest.raises(billing.BillingWorkflowError, match="Nur verworfene Entwürfe"):
        billing.delete_discarded_draft(db, run_id)
    billing.release_billing_run(db, run_id, override_reason="Test")
    with pytest.raises(billing.BillingWorkflowError, match="Nur verworfene Entwürfe"):
        billing.delete_discarded_draft(db, run_id)
    billing.cancel_billing_run(db, run_id)
    with pytest.raises(FormError, match="je freigegeben"):
        _post(run_id, "delete")
    assert _rows(db, run_id)["billing_runs"] == 1
    listing = _get()
    assert "Storniert" in listing and "Verworfen" not in listing and "/delete" not in listing
