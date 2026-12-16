# -*- coding: utf-8 -*-
"""0.6.63 (operator, 13.12.2026): the check table of the billing preview and the billing page (ADR-0036).

Check points grouped by cause, a reason per row taken over with «Übernehmen» and editable until the
release, hard rows never overridable, notes without a reason; the stored release reason still names every
original check point. Synthetic data only.
"""
from __future__ import annotations

import dataclasses
import sqlite3
from datetime import date, datetime

import pytest

from shareomat.database import billing, billing_review
from shareomat.database.billing_review import HARD, NOTE, SOFT
from shareomat.web.pages import billing as billing_page
from shareomat.web.rendering import FormError, Redirect, RequestContext
from shareomat.web.state import get_state
from tests.sdat_fixtures import PRODUCER, Document, leg_day
from tests.test_billing_release_points_0662 import FIRST, LAST, _draft, _get, _gappy_month, _post, _soft
from tests.test_sdat_import_and_billing import MONTH_END, MONTH_START, SLOTS, _import, leg  # noqa: F401


def _run(db, run_id):
    return billing.get_billing_run(db, run_id).run


def _reason_events(db, run_id) -> int:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT COUNT(*) FROM audit_events WHERE entity = 'billing_run' AND entity_id = ? "
                            "AND action = 'review_reason'", (str(run_id),)).fetchone()[0]
    finally:
        conn.close()


# ── grouping ──


def test_the_check_points_of_a_gappy_month_become_three_rows_and_none_is_lost(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp, e31_value="1.510")
    soft = _soft(db, runtime)
    review = billing_review.build_review([], soft, [])
    assert [(r.key, r.title) for r in review.rows] == [
        ("missing", "Fehlende Messdaten"), ("e31_diff", "E31-/E66-Abweichungen"),
        ("e31_missing", "E31-Kontrolle nicht möglich")]
    in_rows = [m for row in review.rows for m in row.messages]
    assert sorted(in_rows) == sorted(soft)                    # every original point in exactly one row

    missing = review.rows[0]
    assert len(missing.messages) == 4                         # 2 metering points, «Nicht abgerechnet», E31
    assert missing.period == "ganze Tage 01.12.–02.12.; teilweise 04.12. (46 Viertelstunden)"
    assert missing.description == ("Der Netzbetreiber hat für diese Zeit bei 2 Messpunkt(en) keine Werte geliefert. "
                                   "Die betroffenen Viertelstunden werden für alle Teilnehmer nicht abgerechnet.")
    # each source with its own days: E31 knows only the days without any E66 value
    assert missing.effect == ("Menge: 288.000 kWh LEG-Energie laut E31 für 01.12.–02.12.; übrige Viertelstunden "
                              "laut Einzelwerten (E66) mindestens 69.000 kWh.")
    assert review.rows[1].period == "1 betroffener Tag" and "0.010 kWh" in review.rows[1].effect
    assert review.rows[2].period == "04.12."
    assert review.open_rows == review.soft_rows and not review.releasable


def test_an_unknown_point_keeps_its_own_row_and_text_hard_and_notes_too():
    review = billing_review.build_review(
        ["Messpunkt CH9999: keine Messwerte für Bezug im ganzen Zeitraum.", "Etwas ganz Neues sperrt."],
        ["Ein neuer Prüfpunkt, den die Tabelle nicht kennt."],
        ["Rundung A", "Rundung B", "Ein anderer Hinweis."])
    rows = [(r.key, r.severity, r.title, r.messages) for r in review.rows]
    assert rows == [
        ("hard:1", HARD, "Keine Messdaten", ["Messpunkt CH9999: keine Messwerte für Bezug im ganzen Zeitraum."]),
        ("hard:2", HARD, "Sperrender Fehler", ["Etwas ganz Neues sperrt."]),
        ("other:1", SOFT, "Prüfpunkt", ["Ein neuer Prüfpunkt, den die Tabelle nicht kennt."]),
        ("note:rounding", NOTE, "Rundung des Netzbetreibers", ["Rundung A", "Rundung B"]),
        ("note:1", NOTE, "Hinweis", ["Ein anderer Hinweis."]),
    ]
    titles = billing_review.build_review([
        "Messpunkt CH9999: in 3 Viertelstunde(n) ist Total ≠ LEG-Energie + Restenergie (Daten des Netzbetreibers "
        "widersprüchlich).",
        "Kein gültiger LEG-Preis für 2 Tag(e) ab 01.12.2026 — diese Tage wurden nicht abgerechnet.",
        "Tarif „Test“: Bezugspreis ≠ Produzentenvergütung + Verwaltungsgebühr — Differenz ohne vertragliche Grundlage.",
    ], [], []).rows
    assert [r.title for r in titles] == ["Widersprüchliche Werte des Netzbetreibers", "Kein LEG-Preis",
                                         "LEG-Preis widersprüchlich"]
    # a hard row is never done and blocks even with every soft row given a reason
    review.rows[2].reason = "Grund"
    assert not review.releasable and billing_review.release_reason(None, review) == ""


def test_the_period_title_and_the_completeness_per_day(leg):
    db, runtime, tmp = leg
    assert billing_review.period_label(date(2026, 11, 1), date(2026, 11, 30)) == "November 2026"
    assert billing_review.period_label(date(2026, 11, 2), date(2026, 11, 30)) == "02.11.2026 – 30.11.2026"
    _gappy_month(db, tmp, e31_value="1.510")
    preview = billing.compute_billing_preview(db, runtime, FIRST, LAST)
    done = billing_review.completeness(preview.meter_days, FIRST, LAST)
    assert (done.days, done.complete, done.percent) == (4, 1, 25)
    assert done.incomplete_text == "01.12.–02.12., 04.12."


def test_a_day_is_incomplete_as_soon_as_one_metering_point_lacks_a_quarter_hour():
    from types import SimpleNamespace

    def day(meter, d, billed, slots=96):
        return SimpleNamespace(meter_id=meter, day=date(2026, 12, d), slot_count=slots, billed_slot_count=billed)

    days = [day("A", 1, 96), day("B", 1, 95), day("A", 2, 96), day("B", 2, 96), day("A", 3, 0), day("B", 3, 0)]
    done = billing_review.completeness(days, date(2026, 12, 1), date(2026, 12, 4))
    assert (done.days, done.complete, done.incomplete) == (3, 1, [date(2026, 12, 1), date(2026, 12, 3)])


def test_each_fact_of_missing_data_is_said_once(leg):
    """Operator, 13.12.2026 (November: whole days without E66, E31 covers them): «sind Infos doppelt»."""
    db, runtime, tmp = leg
    _gappy_month(db, tmp, producer_gap=0, e31_value="1.510")
    [missing] = [r for r in billing_review.build_review([], _soft(db, runtime), []).rows if r.key == "missing"]
    assert missing.period == "ganze Tage 01.12.–02.12."
    assert missing.effect == "Menge: 288.000 kWh LEG-Energie (laut E31)."
    shown = " ".join((missing.period, missing.description, missing.effect, missing.measure))
    assert shown.count("01.12.–02.12.") == 1 and shown.count("nicht abgerechnet") == 1
    assert "keine Werte geliefert" not in missing.effect


def test_amounts_from_the_e66_alone():
    def row(amount):
        return billing_review.build_review([], [
            "Messpunkt CH9999 (Bezug): 4 von 96 Viertelstunden ohne Messwert (teilweise 08.11. (4)). Beim "
            "Netzbetreiber nachfordern oder Beitritt / bestätigten LEG-Start prüfen.",
            f"Nicht abgerechnet: 4 Viertelstunde(n) mit fehlenden Werten des Netzbetreibers (teilweise 08.11. (4)), "
            f"für alle Teilnehmer ({amount}). Freigabe nur mit Begründung."], []).rows[0]
    assert row("zusammen 1.500 kWh LEG-Energie").effect == "Menge: 1.500 kWh LEG-Energie."
    assert row("mindestens 1.500 kWh LEG-Energie, für 2 Viertelstunde(n) unbekannt").effect == \
        "Menge: mindestens 1.500 kWh LEG-Energie, für 2 Viertelstunde(n) unbekannt."
    unknown = row("LEG-Energie unbekannt, der Netzbetreiber hat keine Werte geliefert")
    assert unknown.effect == "Menge unbekannt: keine Werte und keine E31-Summen des Netzbetreibers für diese Zeit."
    assert unknown.period == "teilweise 08.11. (4 Viertelstunden)"


def test_rounding_between_e31_and_e66_is_a_note_more_is_a_check_point(leg):
    """0.6.64 (ADR-0037), per quarter hour since 0.6.67 (ADR-0040): with one metering point per direction at
    most 0.001 kWh."""
    db, runtime, tmp = leg
    _gappy_month(db, tmp)                                      # 03.12.: 0.001 kWh
    availability = billing.compute_billing_preview(db, runtime, FIRST, LAST).availability
    assert not any("weicht die Summe der E66" in i for i in availability.blocking_issues)
    assert ("E31-Kontrolle: An 1 Tag(en) weicht die Summe der E66 nur um Rundung von E31 ab, höchstens 0.001 kWh pro "
            "Tag (Verbrauch/LEG-Energie, Verbrauch/Restenergie; Rundung des Netzbetreibers, abgerechnet werden die "
            "E66-Werte): 03.12. (0.001 kWh).") in availability.notes
    review = billing_review.build_review([], _soft(db, runtime), availability.notes)
    assert "e31_diff" not in [r.key for r in review.rows]
    [rounding] = [r for r in review.rows if r.key == "note:rounding"]
    assert any(m.startswith("E31-Kontrolle") for m in rounding.messages)

    _gappy_month(db, tmp, e31_value="1.502")                   # same days imported again: 0.002 kWh
    availability = billing.compute_billing_preview(db, runtime, FIRST, LAST).availability
    assert any("grösste Abweichung 0.002 kWh" in i for i in availability.blocking_issues)
    assert not any(n.startswith("E31-Kontrolle") for n in availability.notes)


def test_an_empty_reason_field_says_what_belongs_there(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp, e31_value="1.510")
    page = _get(_draft(db, runtime))
    assert 'placeholder="z. B. Für diese Tage hat der Netzbetreiber keine Werte geliefert; nachgefordert am …"' in page
    rows = billing_review.build_review([], ["Etwas Neues."], ["Hinweis"]).rows
    assert rows[0].hint == "Warum wird trotzdem freigegeben?" and rows[1].hint == ""


# ── preview ──


def test_the_preview_shows_the_table_without_reason_fields(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp, e31_value="1.510")
    page = billing_page.handle_get(RequestContext(method="GET", ingress_path="", segments=["preview"],
                                                  query={"period_start": str(FIRST), "period_end": str(LAST)}))
    assert "Fehlende Messdaten" in page and "E31-/E66-Abweichungen" in page and "E31-Kontrolle nicht möglich" in page
    assert "<textarea" not in page and "Übernehmen" not in page
    assert "3 Prüfpunkt(e) brauchen eine Begründung." in page
    assert all(f"<li>{point}</li>" in page for point in _soft(db, runtime))
    assert "1 von 4 Tagen vollständig" in page


def test_a_hard_point_is_shown_and_never_gets_a_reason_field(leg):
    """Only the consumer delivered: the producer has no values at all (hard)."""
    db, runtime, tmp = leg
    n = 4 * SLOTS
    series = [s for s in leg_day(["2.000"] * n, ["1.500"] * n, ["3.000"] * n, ["1.500"] * n, start=MONTH_START)
              if s.point != PRODUCER]
    _import(db, tmp, "month.xml", Document(series=series, report_start=MONTH_START, report_end=MONTH_END))
    preview = billing.compute_billing_preview(db, runtime, FIRST, LAST)
    assert preview.availability.hard_issues
    run_id = billing.save_draft(db, preview).id
    page = _get(run_id)
    assert "Sperrt die Freigabe" in page and "Nicht übersteuerbar" in page and "sperrende(r) Fehler" in page
    assert 'name="reason__hard:1"' not in page and 'value="hard:1"' not in page
    assert "<button type=\"submit\" disabled>Abrechnung freigeben</button>" in page
    with pytest.raises(FormError):
        _post(run_id, "review", **{"reason__hard:1": "Trotzdem", "apply": "hard:1"})
    with pytest.raises(FormError):
        _post(run_id, "release")
    assert _run(db, run_id).status == "draft" and _reason_events(db, run_id) == 0


# ── reasons on the draft and the release ──


def test_take_over_edit_and_release_row_by_row(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp, e31_value="1.510")
    run_id = _draft(db, runtime)
    page = _get(run_id)
    for key in ("missing", "e31_diff", "e31_missing"):
        assert f'name="reason__{key}"' in page and f'name="apply" value="{key}"' in page
    assert "0 von 3 Prüfpunkten begründet" in page
    assert "<button type=\"submit\" disabled>Abrechnung freigeben</button>" in page

    with pytest.raises(Redirect) as moved:
        _post(run_id, "review", reason__missing="Daten vor dem\r\nLEG-Start", reason__e31_diff="",
              reason__e31_missing="", apply="missing")
    assert moved.value.location.endswith("#pruefung")
    assert get_state().pop_flash()[0] == "Begründung übernommen: Fehlende Messdaten"
    page = _get(run_id)
    assert "1 von 3 Prüfpunkten begründet" in page and "Begründet" in page
    assert "Daten vor dem\nLEG-Start</textarea>" in page

    with pytest.raises(FormError) as refused:                 # two rows still open: the release refuses
        _post(run_id, "release")
    assert "2 Prüfpunkt(e) ohne Begründung: E31-/E66-Abweichungen, E31-Kontrolle nicht möglich" in str(refused.value)
    assert _run(db, run_id).status == "draft"

    with pytest.raises(Redirect):                             # a typed reason of another row is kept as well
        _post(run_id, "review", reason__missing="Daten vor dem\r\nLEG-Start", reason__e31_diff="Rundung",
              reason__e31_missing="Kommt mit der nächsten E31", apply="e31_diff")
    assert "3 von 3 Prüfpunkten begründet" in _get(run_id)
    with pytest.raises(Redirect):                             # still editable until the release
        _post(run_id, "review", reason__e31_diff="Rundung des Netzbetreibers", apply="e31_diff")
    assert get_state().pop_flash()[0] == "Begründung übernommen: E31-/E66-Abweichungen"
    assert _reason_events(db, run_id) == 4                    # every change is in the log

    page = _get(run_id)
    assert "<button type=\"submit\" >Abrechnung freigeben</button>" in page
    points = _soft(db, runtime)
    with pytest.raises(Redirect):
        _post(run_id, "release")
    run = _run(db, run_id)
    assert run.status == "released"
    review = billing_review.build_review([], points, [])
    row_of = {m: row.key for row in review.rows for m in row.messages}
    stored = {"missing": "Daten vor dem\n   LEG-Start",       # further lines indented like «Begründung:»
              "e31_diff": "Rundung des Netzbetreibers", "e31_missing": "Kommt mit der nächsten E31"}
    for number, point in enumerate(points, start=1):          # every original point with the reason of its row
        assert f"{number}. {point}\n   Begründung: {stored[row_of[point]]}" in run.release_override_reason

    page = _get(run_id)
    assert "<textarea" not in page and "Übernehmen" not in page and "Abrechnung freigeben" not in page
    assert "Daten vor dem\nLEG-Start" in page and "Rundung des Netzbetreibers" in page
    assert "ein Text für alle Prüfpunkte" not in page
    with pytest.raises(FormError, match="nur bei einem Entwurf"):
        _post(run_id, "review", reason__missing="später", apply="missing")


def test_an_empty_reason_takes_it_back_and_only_rows_with_a_reason_field_take_one(leg):
    db, runtime, tmp = leg
    _gappy_month(db, tmp, e31_value="1.510")
    run_id = _draft(db, runtime)
    with pytest.raises(Redirect):
        _post(run_id, "review", reason__missing="Grund", apply="missing")
    with pytest.raises(Redirect):
        _post(run_id, "review", reason__missing="  ", apply="missing")
    assert billing_review.saved_reasons(db, _run(db, run_id)) == {}
    assert "0 von 3 Prüfpunkten begründet" in _get(run_id)
    with pytest.raises(Redirect):                             # unchanged: nothing logged
        _post(run_id, "review", reason__missing="", apply="missing")
    assert get_state().pop_flash()[0] == "Keine Änderung."
    for key in ("note:rounding", "hard:1", "other:1", "unbekannt"):
        with pytest.raises(FormError, match="braucht keine Begründung"):
            _post(run_id, "review", **{f"reason__{key}": "x", "apply": key})
    assert _reason_events(db, run_id) == 2


def test_reasons_belong_to_this_very_computation(leg):
    """A later draft with the same id (SQLite may reuse it after a delete) never inherits reasons."""
    db, runtime, tmp = leg
    _gappy_month(db, tmp, e31_value="1.510")
    run_id = _draft(db, runtime)
    with pytest.raises(Redirect):
        _post(run_id, "review", reason__missing="Grund", apply="missing")
    run = _run(db, run_id)
    assert billing_review.saved_reasons(db, run) == {"missing": "Grund"}
    later = dataclasses.replace(run, computed_at=datetime(2030, 1, 1, 12, 0))
    assert billing_review.saved_reasons(db, later) == {}


def test_a_reason_from_0662_reads_back_per_row(leg):
    """Released with 0.6.62's per-point form: «N. point / Begründung: …» shows in the rows."""
    db, runtime, tmp = leg
    _gappy_month(db, tmp, e31_value="1.510")
    run_id = _draft(db, runtime)
    points = _soft(db, runtime)
    text = "\n".join(f"{n}. {p}\n   Begründung: Grund {n}" for n, p in enumerate(points, start=1))
    billing.release_billing_run(db, run_id, override_reason=text)
    review = billing_review.review_for_run(db, _run(db, run_id))
    assert all(row.reason.startswith("Grund ") for row in review.soft_rows)
    page = _get(run_id)
    assert "ein Text für alle Prüfpunkte" not in page and "Grund 1" in page
