# -*- coding: utf-8 -*-
"""0.6.67 (ADR-0040): the month end as the grid operator confirmed it, played through from November to March.

Daily E66 for the last 5 days (not corrected), the E31 of the month on the 3rd working day, corrected E66 sent
again, daily E66 that keep coming after the E31. Nothing of that may stop a correct month, and nothing wrong
may pass silently. Synthetic data only.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

import shareomat.database.contract_versions as contract_versions_module
from shareomat import automation_job as job
from shareomat.config import PathConfig, RuntimeConfig, SmtpConfig
from shareomat.core.delivery.mail import SentMail
from shareomat.database import automation, billing, billing_review
from shareomat.database.automation import EMAIL_OFF, EMAIL_REAL
from shareomat.database.billing import BillingWorkflowError
from shareomat.database.community import get_community_key, save_community
from shareomat.database.invoicing import list_documents
from shareomat.database.meters import create_meter
from shareomat.database.participants import create_participant
from shareomat.database.sdat_day_values import process_pending
from shareomat.database.sqlite import connect, init_db
from shareomat.database.start_overview import SKIP, TODO, WAIT, build_start_overview, dispatch_expected, dispatch_latest
from shareomat.models.community import Community
from shareomat.models.meter import Meter
from shareomat.models.participant import Participant
from shareomat.models.tariff import Tariff
from shareomat.web.pages.invoices import _pdf_page, automation_test_page, render_document
from shareomat.web.state import get_state
from tests.contract_price import enroll_all, publish_price
from tests.official_delivery import GRID_AREA, SLOT, ZURICH, mpid, use_official_data
from tests.sdat_fixtures import Document, Series, build
from tests.test_invoicing import _ready_profile
from tests.test_participant_workflow_0613 import _fixed
from tests.test_sdat_import_and_billing import _import

PV, HOME, THIRD = mpid(1), mpid(2), mpid(3)
NOV, DEC, JAN, FEB, MAR = (date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1), date(2027, 3, 1))
ONE = Decimal("0.001")


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=ZURICH).astimezone(timezone.utc)


def _last(first: date) -> date:
    return billing._month_end(first)


class GridOperator:
    """Sends SDAT files as the grid operator does. `wrong` days differ in the E66 until they are corrected."""

    def __init__(self, db, directory):
        self.db, self.directory, self.third_from, self.number = db, directory, date.max, 0
        self.wrong_slots = range(100)

    def values(self, day: date, slot: int, wrong: bool = False) -> dict[tuple[str, str], tuple[Decimal, Decimal]]:
        """(point, direction) -> (total, LEG energy) of one quarter hour; every point has both directions."""
        use = Decimal("0.100") + ONE * (day.day % 7) + (ONE * 50 if wrong and slot in self.wrong_slots else 0)
        sun = Decimal("0.500") if 40 <= slot < 60 else Decimal(0)
        consumers = {HOME: use} | ({THIRD: Decimal("0.200")} if day >= self.third_from else {})
        out = {(point, "consumption"): (total, total if sun else Decimal(0)) for point, total in consumers.items()}
        out |= {(point, "production"): (Decimal(0), Decimal(0)) for point in consumers}
        out[(PV, "production")] = (sun, sum(consumers.values()) if sun else Decimal(0))
        out[(PV, "consumption")] = (Decimal(0), Decimal(0))
        return out

    def _flows(self, first: date, last: date, wrong=()) -> dict[tuple[str, str, str], list[Decimal]]:
        flows: dict[tuple[str, str, str], list[Decimal]] = {}
        day = first
        while day <= last:
            slots = int((_midnight(day + timedelta(days=1)) - _midnight(day)) / SLOT)       # 92 on 28.03.2027
            for slot in range(slots):
                for (point, direction), (total, local) in self.values(day, slot, day in wrong).items():
                    for kind, value in (("total", total), ("local", local), ("residual", total - local)):
                        flows.setdefault((point, direction, kind), []).append(value)
            day += timedelta(days=1)
        return flows

    def _send(self, doc_type: str, flows, first: date, last: date, sent: datetime, status: str = "9") -> None:
        self.number += 1
        start, end = _midnight(first), _midnight(last + timedelta(days=1))
        name = f"{doc_type}-{self.number}"
        # Every series runs to the end; one of a member who joined inside the window starts later.
        series = [Series(point, direction, kind, [f"{v:.3f}" for v in values], start=end - len(values) * SLOT)
                  for (point, direction, kind), values in sorted(flows.items())]
        outcome = _import(self.db, self.directory, f"{name}.xml", build(Document(
            document_type=doc_type, series=series, document_id=name, created=sent, status=status,
            report_start=start, report_end=end)))
        assert outcome.imported, outcome

    def e66(self, first: date, last: date, sent: datetime, *, wrong=(), only: str = "", status: str = "9") -> None:
        flows = {key: v for key, v in self._flows(first, last, wrong).items() if not only or key[0] == only}
        self._send("E66", flows, first, last, sent, status)

    def daily(self, first: date, last: date, *, wrong=(), skip=()) -> None:
        """Every 5 days one file for the last 5 days (the overlap of the real ones is tested separately)."""
        start = first
        while start <= last:
            end = min(start + timedelta(days=4), last)
            days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
            sent = _midnight(end + timedelta(days=1)) + timedelta(hours=16)
            if not set(days) & set(skip):
                self.e66(start, end, sent, wrong=wrong)
            start = end + timedelta(days=1)

    def e31(self, month: date, *, sent: datetime | None = None, rounding: dict | None = None) -> None:
        """The monthly dispatch. `rounding` adds to the LEG energy drawn: {(day, slot): kWh}."""
        sums: dict[tuple[str, str, str], list[Decimal]] = {}
        for (_, direction, kind), values in self._flows(month, _last(month)).items():
            known = sums.get((GRID_AREA, direction, kind), [Decimal(0)] * len(values))
            sums[(GRID_AREA, direction, kind)] = [a + b for a, b in zip(known, values)]
        for (day, slot), more in (rounding or {}).items():
            sums[(GRID_AREA, "consumption", "local")][(day - month).days * 96 + slot] += more
        self._send("E31", sums, month, _last(month), sent or _midnight(dispatch_expected(month)) + timedelta(hours=16))


@pytest.fixture
def leg(tmp_path):
    db = tmp_path / "shareomat.db"
    init_db(db)
    get_state().register_db(db)
    save_community(db, Community(community_id="SYNTH-LEG", name="Synthetische Test-LEG", address_line="Beispielweg 0",
                                 postal_code="0000", city="Testort"))
    use_official_data(db)
    for pid, meter, role in (("pv", PV, "producer"), ("home", HOME, "consumer")):
        _participant(db, pid, meter, role)
    publish_price(db, Tariff(local_rate_chf_kwh=Decimal("0.12"), grid_rate_chf_kwh=Decimal("0"),
                             feed_in_rate_chf_kwh=Decimal("0.10"), valid_from=NOV))
    paths = {name: tmp_path / name for name in ("inbox", "archive", "reports", "state")}
    for path in paths.values():
        path.mkdir()
    runtime = RuntimeConfig(paths=PathConfig(**paths))
    get_state().register_runtime(runtime)
    job._memo.clear()
    job._status.clear()
    get_state().clear_warnings()
    return db, runtime, GridOperator(db, tmp_path)


def _participant(db, pid, meter, role):
    create_participant(db, Participant(pid, pid, email=f"{pid}@example.ch", address_line="Beispielweg 0",
                                       postal_code="0000", city="Testort"))
    create_meter(db, Meter(meter, pid, pid, role))


def _preview(db, runtime, month):
    return billing.compute_billing_preview(db, runtime, month, _last(month))


def _points(db, runtime, month) -> list[str]:
    return _preview(db, runtime, month).availability.blocking_issues


def _release(db, runtime, month, reason=""):
    run = billing.save_draft(db, _preview(db, runtime, month))
    return billing.release_billing_run(db, run.id, override_reason=reason, runtime=runtime)


def _needs_review(db, runtime, month) -> list[int]:
    window = billing._period_bounds(month, _last(month))
    return [r.id for r in billing.released_runs_needing_review(db, runtime, *window)]


def _monday_noon(day: date) -> datetime:
    return _midnight(day) + timedelta(hours=12)


# ── the normal month ──


def test_a_confirmed_complete_month_needs_no_reason(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    assert [billing_review.kind_of(i) for i in _points(db, runtime, NOV)] == ["monthly"]      # one point, not two
    operator.e31(NOV)
    availability = _preview(db, runtime, NOV).availability
    assert availability.blocking_issues == [] and availability.notes == []
    assert _release(db, runtime, NOV).release_override_reason == ""


def test_daily_files_after_the_e31_change_nothing_when_the_values_are_the_same(leg):
    """The 5-day window of the first days of a month still contains the last days of the month before."""
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    operator.e31(NOV)
    draft = billing.save_draft(db, _preview(db, runtime, NOV))
    operator.e66(date(2026, 11, 30), date(2026, 12, 4), _monday_noon(date(2026, 12, 5)))
    run = billing.release_billing_run(db, draft.id, runtime=runtime)                        # the draft still holds
    assert run.status == "released"
    operator.e66(date(2026, 11, 28), date(2026, 12, 2), _monday_noon(date(2026, 12, 6)))
    assert _needs_review(db, runtime, NOV) == []
    assert billing.released_runs_differing(db, runtime, [run.id]) == []
    # The stored run keeps the files it was computed from.
    assert len(billing.get_billing_run(db, run.id).sources) == 6


def test_another_value_after_the_release_is_reported_even_if_the_total_is_the_same(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    operator.e31(NOV)
    draft = billing.save_draft(db, _preview(db, runtime, NOV))
    released = billing.release_billing_run(db, draft.id, runtime=runtime)
    second = billing.save_draft(db, _preview(db, runtime, NOV))
    operator.e66(date(2026, 11, 29), date(2026, 11, 30), _monday_noon(date(2026, 12, 8)), wrong={date(2026, 11, 30)})
    assert _needs_review(db, runtime, NOV) == [released.id]
    with pytest.raises(BillingWorkflowError, match="geändert"):
        billing.release_billing_run(db, second.id, override_reason="x", runtime=runtime)


def test_a_draft_with_the_same_points_but_another_value_is_refused(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))                                             # no E31: nothing contradicts
    draft = billing.save_draft(db, _preview(db, runtime, NOV))
    operator.e66(date(2026, 11, 29), date(2026, 11, 30), _monday_noon(date(2026, 12, 8)), wrong={date(2026, 11, 30)})
    assert _points(db, runtime, NOV) == draft.quality_issues
    with pytest.raises(BillingWorkflowError, match="geändert"):
        billing.release_billing_run(db, draft.id, override_reason="angefragt", runtime=runtime)


def test_energy_moved_between_two_days_is_a_change(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    operator.e31(NOV)
    run = _release(db, runtime, NOV)
    current = _preview(db, runtime, NOV)
    a, b = [d for d in current.meter_days if d.meter_id == HOME][:2]
    a.local_received_kwh, b.local_received_kwh = a.local_received_kwh + 1, b.local_received_kwh - 1
    assert not billing._same_values(db, run, current)


# ── what is wrong is said, once, and with what to do ──


def test_a_wrong_day_is_found_by_the_e31_and_settled_by_the_corrected_e66(leg):
    """Confirmed 16.12.2026: monthly data and daily sums differ = corrected E66 are missing."""
    db, runtime, operator = leg
    bad = date(2026, 11, 12)
    operator.wrong_slots = range(40)                 # at night: only the consumer's own series are wrong
    operator.daily(NOV, _last(NOV), wrong={bad})
    operator.e31(NOV)
    [point] = _points(db, runtime, NOV)
    assert "An 1 Tag(en)" in point and "12.11." in point
    [row] = billing_review.build_review([], [point], []).rows
    assert row.key == "e31_diff" and "Beim Netzbetreiber melden" in row.measure and "korrigierte" in row.measure
    with pytest.raises(BillingWorkflowError, match="Begründung"):
        _release(db, runtime, NOV)
    # The correction comes for one metering point only, over the whole month (hard lock until 0.6.66).
    operator.e66(NOV, _last(NOV), _monday_noon(date(2026, 12, 9)), only=HOME, status="5")
    assert _points(db, runtime, NOV) == []


def test_missing_e66_days_wait_for_the_grid_operator(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV), skip={date(2026, 11, 1)})
    operator.e31(NOV)
    process_pending(db)
    assert {billing_review.kind_of(i) for i in _points(db, runtime, NOV)} == {"missing"}
    closing = build_start_overview(db, today=date(2026, 12, 4)).closing
    assert [(s.title, s.state) for s in closing.steps[:3]] == [
        ("Tagesdaten (Lücken)", SKIP), ("Monatsdaten", "done"), ("Prüfen", TODO)]
    assert "01.–05.11." in closing.hint and "Beim Netzbetreiber melden" in closing.hint


def test_an_e31_that_contradicts_a_released_month_is_reported_a_matching_one_is_not(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    run = _release(db, runtime, NOV, "Kein Monatsversand, angefragt")
    operator.e31(NOV, sent=_monday_noon(date(2026, 12, 10)))
    assert _needs_review(db, runtime, NOV) == []                                # confirms what was billed
    operator.e31(NOV, sent=_monday_noon(date(2026, 12, 11)), rounding={(date(2026, 11, 3), 50): Decimal("0.050")})
    assert _needs_review(db, runtime, NOV) == [run.id]                          # same values, but contradicted


def test_the_e31_contradiction_of_a_released_run_is_compared_by_its_days(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    operator.e31(NOV, rounding={(date(2026, 11, 3), 50): Decimal("0.050")})
    run = _release(db, runtime, NOV, "gemeldet")
    operator.e66(date(2026, 11, 28), date(2026, 12, 2), _monday_noon(date(2026, 12, 6)))
    assert _needs_review(db, runtime, NOV) == []                                # known and accepted
    operator.e31(NOV, sent=_monday_noon(date(2026, 12, 11)), rounding={
        (date(2026, 11, 3), 50): Decimal("0.050"), (date(2026, 11, 4), 50): Decimal("0.050")})
    assert _needs_review(db, runtime, NOV) == [run.id]


def test_new_findings_compare_the_cause_not_the_wording(leg):
    """The text of «month not confirmed» changed with 0.6.67; runs released before must not report a correction."""
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    run = _release(db, runtime, NOV, "angefragt")
    old = ("Datenquelle SDAT: Für 11.2026 liegt keine Monatslieferung des Netzbetreibers vor (eine Lieferung für den "
           "ganzen Monat, um den 5. Arbeitstag des Folgemonats). Freigabe nur mit Begründung.")
    run = replace(run, quality_issues=[old], result_fingerprint="von 0.6.66")
    current = _preview(db, runtime, NOV)
    assert not billing._differs_from_released(db, run, current)
    current.availability.blocking_issues.append("3 vorläufige Werte kamen nach bereits plausibilisierten an und "
                                                "wurden nicht übernommen.")
    assert not billing._differs_from_released(db, run, current)                 # nothing taken over
    current.availability.blocking_issues.append("Beitritt vom Netzbetreiber noch nicht bestätigt: home.")
    assert billing._differs_from_released(db, run, current)
    assert billing._draft_outdated(db, run, _preview(db, runtime, NOV))         # a draft shows the old text: again


def test_a_hard_issue_after_the_release_is_always_new(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    operator.e31(NOV)
    run = _release(db, runtime, NOV)
    current = _preview(db, runtime, NOV)
    current.availability.hard_issues.append("Etwas sperrt.")
    current.availability.blocking_issues.append("Etwas sperrt.")
    assert billing._new_findings(run, current) == ["Etwas sperrt."]
    known_other = replace(run, quality_issues=["Ein Prüfpunkt, den die Tabelle nicht kennt."])
    assert billing._new_findings(known_other, current) == ["Etwas sperrt."]


def test_a_draft_whose_month_was_confirmed_meanwhile_is_computed_again(leg):
    """Else it would be released with a reason nobody needs any more, and the automation would leave it alone."""
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    draft = billing.save_draft(db, _preview(db, runtime, NOV))
    operator.e31(NOV)
    with pytest.raises(BillingWorkflowError, match="neu berechnen"):
        billing.release_billing_run(db, draft.id, override_reason="angefragt", runtime=runtime)
    assert _release(db, runtime, NOV).status == "released"


def test_a_cancelled_e31_confirms_nothing(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    sent = _monday_noon(date(2026, 12, 3))
    operator.e31(NOV, sent=sent)
    run = _release(db, runtime, NOV)
    flows: dict = {}
    for (_, direction, kind), values in operator._flows(NOV, _last(NOV)).items():
        known = flows.get((GRID_AREA, direction, kind), [Decimal(0)] * len(values))
        flows[(GRID_AREA, direction, kind)] = [a + b for a, b in zip(known, values)]
    operator._send("E31", flows, NOV, _last(NOV), sent + timedelta(days=1), status="1")
    assert _points(db, runtime, NOV) == [
        "Keine E31-Summen des Netzbetreibers für den Zeitraum vorhanden (Kontrolle nicht möglich)."]
    assert _needs_review(db, runtime, NOV) == [run.id]


def test_an_e31_for_a_part_of_the_month_does_not_confirm_it(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    part = {(GRID_AREA, d, k): v for (_, d, k), v in operator._flows(NOV, date(2026, 11, 29)).items()}
    operator._send("E31", part, NOV, date(2026, 11, 29), _monday_noon(date(2026, 12, 3)))
    assert [billing_review.kind_of(i) for i in _points(db, runtime, NOV)][0] == "monthly"
    assert not any("fehlen die E31-Summen" in i for i in _points(db, runtime, NOV))          # said once


# ── rounding per quarter hour ──


def _rounding(db, runtime, month):
    availability = _preview(db, runtime, month).availability
    return ([i for i in availability.blocking_issues if i.startswith("E31-Kontrolle")],
            [n for n in availability.notes if n.startswith("E31-Kontrolle")])


def test_several_roundings_on_one_day_are_still_rounding(leg):
    """Two on one day were a check point until 0.6.66, although the November had five in single quarter hours."""
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    day = date(2026, 11, 3)
    operator.e31(NOV, rounding={(day, 41): ONE, (day, 42): ONE, (day, 43): -ONE})
    points, [note] = _rounding(db, runtime, NOV)
    assert points == [] and "höchstens 0.003 kWh pro Tag" in note and "03.11. (0.003 kWh)" in note


def test_the_limit_follows_the_number_of_metering_points(leg):
    """n values rounded one by one and their rounded sum: at most (n + 1) x 0.0005 kWh. Two points with both
    directions each: 0.001 kWh; three: 0.002 kWh."""
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    day = date(2026, 11, 3)
    operator.e31(NOV, rounding={(day, 41): 2 * ONE})
    points, notes = _rounding(db, runtime, NOV)
    assert len(points) == 1 and "0.002 kWh" in points[0] and notes == []

    _participant(db, "third", THIRD, "consumer")
    enroll_all(db)
    operator.third_from = DEC
    operator.daily(DEC, _last(DEC))
    day = date(2026, 12, 3)
    operator.e31(DEC, rounding={(day, 41): 2 * ONE})
    points, notes = _rounding(db, runtime, DEC)
    assert points == [] and len(notes) == 1
    operator.e31(DEC, sent=_monday_noon(date(2027, 1, 9)), rounding={(day, 41): 3 * ONE})
    points, notes = _rounding(db, runtime, DEC)
    assert len(points) == 1 and "0.003 kWh" in points[0] and notes == []


def test_opposite_differences_on_one_day_do_not_hide_each_other(leg):
    db, runtime, operator = leg
    operator.daily(NOV, _last(NOV))
    day = date(2026, 11, 3)
    operator.e31(NOV, rounding={(day, 41): Decimal("0.040"), (day, 42): Decimal("-0.040")})
    points, _ = _rounding(db, runtime, NOV)
    assert len(points) == 1 and "0.080 kWh" in points[0]


# ── the automation ──


class _Mail:
    def __init__(self):
        self.to = []

    def __call__(self, smtp, mail):
        self.to.append(mail.to)
        return SentMail(to=mail.to, message_id="<x@example.ch>", size_bytes=1)


def _hooks(box) -> job.Hooks:
    return job.Hooks(render=render_document, page_html=_pdf_page, test_page_html=automation_test_page,
                     smtp=lambda: SmtpConfig(enabled=True, host="smtp.example.ch", port=465, security="ssl",
                                             username="u", password="p", from_address="leg@example.ch"),
                     pdf_renderer=lambda html: b"%PDF-" + html.encode()[:20], pdf_problem=lambda: "", transport=box)


def _automatic(db, runtime, today, *, sending: bool = True):
    key, state = get_community_key(db), runtime.paths.state
    automation.switch(db, state, key, "billing", True, today=today)
    if sending:
        automation.switch(db, state, key, "invoices", True, today=today)
    automation.set_email(db, state, key, EMAIL_REAL if sending else EMAIL_OFF, test_address="test@example.ch",
                         wait_hours=0, today=today)
    automation.set_from_month(db, "2026-11", today=today)


def test_the_automation_waits_for_confirmation_and_says_what_is_missing(leg):
    db, runtime, operator = leg
    hooks = _hooks(_Mail())
    today = date(2026, 12, 4)
    now = _midnight(today) + timedelta(hours=8)
    _automatic(db, runtime, today, sending=False)
    bad = date(2026, 11, 12)
    operator.daily(NOV, _last(NOV), wrong={bad})

    def billing_step():
        job.run_all(db, runtime, hooks=hooks, now=now)
        return job.status(db)["billing"]

    assert "wartet auf den Monatsversand (E31)" in billing_step().messages[0]
    operator.e31(NOV)
    waiting = billing_step()
    assert waiting.state == job.STATE_WAITING and "E31-/E66-Abweichungen" in waiting.messages[0]
    assert "beim Netzbetreiber melden" in waiting.messages[0] and billing.list_billing_runs(db) == []
    operator.e66(bad, bad, now, status="5")
    assert billing_step().state == job.STATE_DONE
    [draft] = billing.list_billing_runs(db)
    assert draft.status == "draft" and draft.quality_issues == []


def test_november_to_march_with_a_third_member_a_late_e31_a_correction_and_a_new_contract(leg, monkeypatch):
    """What the next months bring, through the real import, start page, release and automation."""
    db, runtime, operator = leg
    _ready_profile(db)
    # The documents get the real time of the test run, the steps a simulated one: without this they "wait" for it.
    monkeypatch.setattr(job, "_created_at", lambda db_path, document_id: _midnight(NOV))
    box = _Mail()
    hooks = _hooks(box)
    _automatic(db, runtime, date(2026, 12, 1))

    def work(day: date) -> dict:
        process_pending(db)
        job.run_all(db, runtime, hooks=hooks, now=_midnight(day) + timedelta(hours=18))
        return job.status(db)

    def runs(month, status="released"):
        return [r for r in billing.list_billing_runs(db) if r.period_start == month and r.status == status]

    def close(month: date, day: date) -> None:
        """The automation drafted it; the operator releases without a reason; documents and e-mails go out."""
        work(day)
        assert runs(month, "draft"), job.status(db)["billing"].messages
        [draft] = runs(month, "draft")
        assert draft.quality_issues == [], month
        billing.release_billing_run(db, draft.id, runtime=runtime)
        work(day)
        documents = list_documents(db, run_id=draft.id)
        assert documents and all(d.sent_at for d in documents), month
        # The daily file of the next day still carries the last days of the month.
        operator.e66(_last(month) - timedelta(days=1), _last(month) + timedelta(days=3), _monday_noon(day + timedelta(days=1)))
        assert _needs_review(db, runtime, month) == []

    # November: the E31 on the 3rd working day.
    operator.daily(NOV, _last(NOV))
    assert work(date(2026, 12, 2))["billing"].state == job.STATE_WAITING
    operator.e31(NOV)
    close(NOV, dispatch_expected(NOV))
    assert len(box.to) == 2

    # The third member is entered ahead: an E66 with an unknown metering point is refused until then.
    _participant(db, "third", THIRD, "consumer")
    enroll_all(db, joined_at=JAN)
    operator.third_from = JAN

    # December: the E31 is late. Only told after the 5th working day, then it comes after all.
    operator.daily(DEC, _last(DEC))
    work(date(2027, 1, 6))
    # November still waits for its payments (30 days): it must not hide December.
    late = build_start_overview(db, today=date(2027, 1, 6))
    assert late.closing.label == "November 2026" and late.closing.next_action.label == "Offene Rechnungen"
    [december] = [w for w in late.waiting if w.title == "Monatsdaten Dezember 2026"]
    assert "verzögert sich" in december.text and "beim Netzbetreiber nachfragen" in december.why
    after = build_start_overview(db, today=dispatch_latest(DEC) + timedelta(days=1))
    assert [t.title for t in after.tasks if t.title.startswith("Abrechnung")] == [
        "Abrechnung November 2026: Offene Rechnungen", "Abrechnung Dezember 2026: Abrechnung berechnen"]
    assert runs(DEC, "draft") == []
    operator.e31(DEC, sent=_monday_noon(date(2027, 1, 12)))
    ready = build_start_overview(db, today=date(2027, 1, 12))
    [task] = [t for t in ready.tasks if t.title == "Abrechnung Dezember 2026: Abrechnung berechnen"]
    assert task.link.query == "?period_start=2026-12-01&period_end=2026-12-31"
    assert not [w for w in ready.waiting if w.title.startswith("Monatsdaten")]
    close(DEC, date(2027, 1, 12))
    # Now December is the closing month; the overdue invoice of November stays a task.
    both = build_start_overview(db, today=date(2027, 1, 13))
    assert both.closing.label == "Dezember 2026"
    [overdue] = [t for t in both.tasks if t.title == "Abrechnung November 2026: Offene Rechnungen"]
    assert "überfällig" in overdue.text and f"period={runs(NOV)[0].id}" in overdue.link.query
    not_due = build_start_overview(db, today=date(2027, 1, 2))                       # the last day to pay
    assert not [t for t in not_due.tasks if "November" in t.title]

    # January: a third member with its own metering point, and rounding with three points.
    operator.daily(JAN, _last(JAN))
    operator.e31(JAN, rounding={(date(2027, 1, 5), 41): 2 * ONE, (date(2027, 1, 5), 42): ONE})
    close(JAN, dispatch_expected(JAN))
    [january] = runs(JAN)
    assert {i.participant_id for i in billing.get_billing_run(db, january.id).line_items} == {"pv", "home", "third"}
    [december] = runs(DEC)
    assert {i.participant_id for i in billing.get_billing_run(db, december.id).line_items} == {"pv", "home"}

    # February: corrected after the release. The released run stays; it is reported, and billed anew by hand.
    operator.daily(FEB, _last(FEB), wrong={date(2027, 2, 10)})
    operator.e31(FEB)
    assert "E31-/E66-Abweichungen" in work(dispatch_expected(FEB))["billing"].messages[-1]
    by_hand = _release(db, runtime, FEB, "Abweichung gemeldet")
    waiting = work(dispatch_expected(FEB))["invoices"]
    assert "mit Begründung freigegeben" in " ".join(waiting.messages)                # ADR-0013: stays manual
    operator.e66(date(2027, 2, 10), date(2027, 2, 10), _monday_noon(date(2027, 3, 8)), status="5")
    assert _needs_review(db, runtime, FEB) == [by_hand.id]
    billing.cancel_billing_run(db, by_hand.id)
    again = _release(db, runtime, FEB)
    assert again.release_override_reason == "" and again.version == by_hand.version + 1
    work(date(2027, 3, 8))
    assert all(d.sent_at for d in list_documents(db, run_id=again.id)) and list_documents(db, run_id=again.id)

    # March: the trial contract ended on 28.02. Without its successor no day has a price: blocked, and said so.
    with connect(db) as conn, conn:
        conn.execute("UPDATE contract_versions SET valid_until = '2027-02-28'")
    operator.daily(MAR, _last(MAR))                                                  # 28.03.: 92 quarter hours
    operator.e31(MAR)
    waiting = work(dispatch_expected(MAR))["billing"]
    assert "Kein gültiger Tarif" in " ".join(waiting.messages)
    monkeypatch.setattr(contract_versions_module, "date", _fixed(date(2027, 2, 1)))
    publish_price(db, Tariff(local_rate_chf_kwh=Decimal("0.14"), grid_rate_chf_kwh=Decimal("0"),
                             feed_in_rate_chf_kwh=Decimal("0.11"), valid_from=MAR))
    close(MAR, dispatch_expected(MAR))
    [march] = runs(MAR)
    assert [p.local_rate_chf_kwh for p in march.prices] == [Decimal("0.14")]
    for month in (NOV, DEC, JAN, FEB, MAR):
        assert len(runs(month)) == 1 and _needs_review(db, runtime, month) == [], month
