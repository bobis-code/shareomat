# -*- coding: utf-8 -*-
"""Start page as a status page (ADR-0032): shareomat.database.start_overview and the dashboard page.

Synthetic data only (Haus 1–4, Testweg, @example.ch, CH1000… meters).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from shareomat.database.auto_backup import AutoBackupSettings, record_run, save_auto_backup
from shareomat.database.automation import stop
from shareomat.database.participant_checklist import build_checklist
from shareomat.database.participant_contract import assign_contract, mark_consent
from shareomat.database.sdat_day_values import process_pending
from shareomat.database.start_overview import (
    ERROR,
    IDLE,
    TODO,
    WAIT,
    Closing,
    Step,
    _closing_waiting,
    _gap_ranges,
    _payments_area,
    build_start_overview,
    fifth_working_day,
)
from shareomat.web.pages import dashboard
from shareomat.web.rendering import RequestContext
from shareomat.database.community import create_community, save_community
from shareomat.models.community import Community
from tests.test_auth import _setup_admin, server  # noqa: F401  (HTTP fixture)
from tests.test_participant_workflow_0613 import _sign, _successor, _v1, db  # noqa: F401  (fixture)
from tests.test_sdat_import_and_billing import DAY, MONTH_START, _import, _official_day, leg  # noqa: F401

NEXT_DAY = date(2026, 12, 2)


def _page(**query) -> str:
    return dashboard.handle_get(RequestContext(method="GET", ingress_path="", query=query))


@pytest.fixture
def consent_v2(db, monkeypatch):  # noqa: F811
    """p2 and p3 signed v1; v2 «mit Zustimmung aller» from 01.12.2026 needs both consents."""
    v1 = _v1(db, monkeypatch)
    for p in ("p2", "p3"):
        _sign(db, assign_contract(db, p, v1.id, joined_at=date(2026, 1, 1)).id)
    return _successor(db, monkeypatch, date(2026, 11, 1), date(2026, 12, 1), consent_of_all=True)


# ── tasks, waiting, dates ──


def test_open_consents_are_one_task_with_progress(db, consent_v2):  # noqa: F811
    today = date(2026, 12, 6)
    [task] = [t for t in build_checklist(db, today=today).version_tasks if t.kind == "consent"]
    assert (len(task.assignments), task.total) == (2, 2)

    overview = build_start_overview(db, today=today)
    [consent] = [t for t in overview.tasks if t.title.startswith("Zustimmungen")]
    assert consent.title == "Zustimmungen zu Vertrag Version 2 erfassen" and consent.progress == (0, 2)
    assert "Haus 2" in consent.text and "Haus 3" in consent.text
    assert consent.link.route == "checklist" and consent.link.query == f"?batch=consent&v={consent_v2.id}#sammel"
    area = next(a for a in overview.areas if a.name == "Teilnehmer & Vertrag")
    assert (area.state, area.value) == (TODO, "2 Zustimmungen fehlen")

    ids = {a.participant_id: a.id for a in task.assignments}
    mark_consent(db, ids["p2"], date(2026, 12, 5), evidence="Test-Antwort")
    overview = build_start_overview(db, today=today)
    [consent] = [t for t in overview.tasks if t.title.startswith("Zustimmungen")]
    assert consent.progress == (1, 2) and "Haus 2" not in consent.text
    assert next(a for a in overview.areas if a.name == "Teilnehmer & Vertrag").value == "1 Zustimmung fehlt"

    mark_consent(db, ids["p3"], date(2026, 12, 5), evidence="Test-Antwort")
    overview = build_start_overview(db, today=today)
    assert not [t for t in overview.tasks if t.title.startswith("Zustimmungen")]


def test_a_later_join_waits_and_is_a_date(db, monkeypatch):  # noqa: F811
    v1 = _v1(db, monkeypatch)
    _sign(db, assign_contract(db, "p2", v1.id, joined_at=date(2026, 1, 1)).id)
    assign_contract(db, "p4", v1.id, joined_at=date(2027, 1, 1))
    overview = build_start_overview(db, today=date(2026, 12, 6))
    [join] = [w for w in overview.waiting if w.title == "Beitritt Haus 4"]
    assert join.state == WAIT and "01.01.2027" in join.text and "nichts abgerechnet" in join.why
    assert any(d.day == date(2027, 1, 1) and d.title == "Haus 4 tritt bei" and d.note == "fest" for d in overview.dates)
    assert all(d.day >= date(2026, 12, 6) for d in overview.dates)


def test_nothing_to_do_says_so_and_is_not_an_empty_list(db, monkeypatch):  # noqa: F811
    overview = build_start_overview(db, today=date(2026, 12, 6))
    state, title, _ = overview.verdict
    assert overview.tasks and state == TODO                  # a fresh LEG: contract, price, payment data missing
    empty = SimpleNamespace(tasks=[], waiting=[])
    assert type(overview).verdict.fget(empty)[1] == "Alles in Ordnung"


def test_system_faults_are_tasks_at_the_top(db):  # noqa: F811
    save_auto_backup(db, AutoBackupSettings(enabled=True, hour=2, keep=14))
    record_run(db, False, "Ziel nicht erreichbar", at=datetime(2026, 12, 6, 1, 0, tzinfo=timezone.utc))
    stop(db, "Test-Halt")
    overview = build_start_overview(db, today=date(2026, 12, 6),
                                    swisseldex={"configured": True, "overdue_days": 4, "state_error": None})
    errors = [t for t in overview.tasks if t.state == ERROR]
    assert [t.title for t in errors] == ["Seit Tagen keine Messdaten abgeholt", "Automatische Sicherung fehlgeschlagen",
                                         "Automatik angehalten"]
    assert overview.tasks[:3] == errors and not overview.system_ok
    assert overview.verdict[0] == ERROR


# ── monthly closing ──


def test_the_month_waits_for_the_monthly_delivery_then_asks_to_compute(leg):  # noqa: F811
    db, _, tmp = leg
    daily = _official_day(report_start=MONTH_START, report_end=datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc))
    _import(db, tmp, "daily.xml", daily)
    today = date(2027, 1, 3)
    # Until the day table is built the start page says so and never unpacks the deliveries (ADR-0033).
    waiting = build_start_overview(db, today=today).closing
    assert (waiting.status, waiting.steps[0].state) == ("Messdaten werden verarbeitet", WAIT)
    assert "werden verarbeitet" in waiting.hint
    process_pending(db)
    overview = build_start_overview(db, today=today)
    closing = overview.closing
    assert closing.label == "Dezember 2026" and [s.state for s in closing.steps[:3]] == ["done", WAIT, IDLE]
    assert (closing.state, closing.status, closing.done) == (WAIT, "Wartet auf den Netzbetreiber", 1)
    [delivery] = [w for w in overview.waiting if w.title == "Monatsdaten Dezember 2026"]
    assert "07.01." in delivery.text
    assert any(d.day == date(2027, 1, 7) and d.note == "erwartet, ungefähr" for d in overview.dates)
    assert not any(t.title.startswith("Abrechnung") for t in overview.tasks)

    _import(db, tmp, "monthly.xml", _official_day())
    process_pending(db)
    overview = build_start_overview(db, today=today)
    assert [s.state for s in overview.closing.steps[:3]] == ["done", "done", TODO]
    [task] = [t for t in overview.tasks if t.title.startswith("Abrechnung")]
    assert task.title == "Abrechnung Dezember 2026: Abrechnung berechnen"
    assert (task.link.route, task.link.suffix) == ("billing", "/new")
    assert task.link.query == "?period_start=2026-12-01&period_end=2026-12-31"
    assert not [w for w in overview.waiting if w.title.startswith("Monatsdaten")]


def test_gap_ranges_name_the_days_without_data():
    rows = [SimpleNamespace(start=date(2026, 11, d), incomplete_points=1 if d <= 6 or d == 9 else 0)
            for d in range(1, 11)]
    assert _gap_ranges(SimpleNamespace(rows=rows)) == ["01.–06.11.", "09.11."]


def test_payments_are_never_green_before_anything_was_sent():
    area = _payments_area(None)
    assert (area.state, area.value) == (IDLE, "Noch nichts versendet")


def test_while_an_older_month_closes_the_next_monthly_delivery_is_still_a_date(tmp_path):
    october = Closing("Oktober 2026", [Step("Tagesdaten", "done"), Step("Monatsdaten", "done")], WAIT,
                      "Wartet auf Zahlungen", period=(date(2026, 10, 1), date(2026, 10, 31)))
    _, dates = _closing_waiting(tmp_path / "unused.db", october, date(2026, 12, 5))
    assert [(d.day, d.title) for d in dates] == [(date(2026, 12, 7), "Monatsdaten November"),
                                                 (date(2027, 1, 7), "Monatsdaten Dezember")]
    _, dates = _closing_waiting(tmp_path / "unused.db", october, date(2026, 12, 8))   # November's date is past
    assert [d.title for d in dates] == ["Monatsdaten Dezember"]
    november = Closing("November 2026", october.steps, WAIT, "", period=(date(2026, 11, 1), date(2026, 11, 30)))
    _, dates = _closing_waiting(tmp_path / "unused.db", november, date(2026, 12, 5))
    assert [d.title for d in dates] == ["Monatsdaten Dezember"]                     # no second November


def test_fifth_working_day():
    assert fifth_working_day(date(2026, 12, 1)) == date(2026, 12, 7)
    assert fifth_working_day(date(2027, 1, 1)) == date(2027, 1, 7)
    assert fifth_working_day(date(2027, 2, 1)) == date(2027, 2, 5)


# ── the page ──


def test_the_page_shows_closing_and_system_but_no_energy_card_yet(leg, monkeypatch):  # noqa: F811
    db, _, tmp = leg
    _import(db, tmp, "e66.xml", _official_day())
    monkeypatch.setattr(dashboard, "_today", lambda: NEXT_DAY)
    html = _page()
    for text in ("Für dich zu tun", "Wartet auf andere", "System in Betrieb",
                 "Synthetische Test-LEG", "Monatsabschluss November 2026"):
        assert text in html, text
    # The energy card waits for the stored daily values (ADR-0032); nothing of it may show half-done.
    assert "Energie der Gemeinschaft" not in html and "kWh" not in html
    assert "/leg/" not in html                                          # one LEG: plain addresses (ADR-0017)


@pytest.mark.parametrize("query", [{"e": "<script>"}, {"d": "2026-13-01"}, {"d": "x' OR 1=1"}])
def test_unknown_parameters_are_ignored_and_never_echoed(leg, monkeypatch, query):  # noqa: F811
    monkeypatch.setattr(dashboard, "_today", lambda: NEXT_DAY)
    html = _page(**query)
    assert "Monatsabschluss" in html or "Alles in Ordnung" in html or "Aufgabe" in html
    assert "<script>" not in html and "OR 1=1" not in html


def test_a_broken_part_does_not_take_the_page_down(leg, monkeypatch):  # noqa: F811
    import shareomat.database.start_overview as module
    monkeypatch.setattr(module, "period_sums", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("kaputt")))
    html = _page()
    assert "Die Übersicht konnte nicht berechnet werden" in html and "Shareomat" in html


def test_the_leg_selector_is_always_there(server):  # noqa: F811
    """With one LEG too: you always see where you work; with one LEG the addresses stay plain (ADR-0017)."""
    save_community(server["db"], Community(community_id="TEST-A", name="LEG Alpha"))
    browser = _setup_admin(server)
    _, _, html = browser.get("/")
    assert "LEG aktiv:" in html and '<summary title="LEG aktiv: LEG Alpha">LEG Alpha</summary>' in html and "Alle LEGs verwalten" in html
    assert "/leg/" not in html
    create_community(server["db"], Community(community_id="TEST-B", name="LEG Beta"))
    _, _, html = browser.get("/")
    assert 'href="/leg/leg-0002/"' in html and "LEG Beta" in html
