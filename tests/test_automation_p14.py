# -*- coding: utf-8 -*-
"""The automation of a LEG (ADR-0031): one independent switch per step, the release stays with a human, test
e-mails never count as delivered, and nothing is ever created or sent twice."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from shareomat import automation_job as job
from shareomat.config import SmtpConfig
from shareomat.core.delivery.mail import MailError, SentMail
from shareomat.database import automation, billing
from shareomat.database.audit import list_events
from shareomat.database.automation import EMAIL_OFF, EMAIL_REAL, EMAIL_TEST, AutomationError, get_automation
from shareomat.database.backup import _after_restore
from shareomat.database.community import create_community, get_community_key, list_legs
from shareomat.database.invoicing import cancel_document, list_documents, record_delivery
from shareomat.database.participants import list_participants, update_participant
from shareomat.database.settings import get_operation_settings, save_operation_settings
from shareomat.leg_context import use_leg
from shareomat.models.community import Community
from shareomat.security.permissions import ROLES, required_permission
from shareomat.web.pages import automation as page
from shareomat.web.pages.invoices import _pdf_page, automation_test_page, render_document
from shareomat.web.state import get_state
from tests.test_auth import PASSWORD, _setup_admin, server  # noqa: F401  (server is a fixture)
from tests.test_backup import _age_password_entry
from tests.test_invoicing import _ready_profile, _released_run, _SIMPLE, _write_month, db_path, runtime  # noqa: F401
from tests.test_leg_roles_p8c import _browser_for, _two_legs, _user

NOW = datetime(2027, 8, 10, 8, 0, tzinfo=timezone.utc)
TODAY = NOW.date()
FIRST, LAST = date(2027, 7, 1), date(2027, 7, 31)
TEST_TO = "betreiber@example.ch"


class Outbox:
    """Stands in for the mail server."""

    def __init__(self):
        self.mails = []
        self.fail = None              # MailError, or callable(mail) -> MailError | None

    def __call__(self, smtp, mail):
        failure = self.fail(mail) if callable(self.fail) else self.fail
        if failure:
            raise failure
        self.mails.append(mail)
        return SentMail(to=mail.to, message_id="<x@example.ch>", size_bytes=1)


@pytest.fixture
def box():
    return Outbox()


@pytest.fixture(autouse=True)
def fresh():
    job._memo.clear()
    job._status.clear()
    get_state().clear_warnings()


@pytest.fixture
def hooks(box):
    pages = []

    def pdf(html):
        pages.append(html)
        return b"%PDF-" + html.encode()[:20]

    made = job.Hooks(render=render_document, page_html=_pdf_page, test_page_html=automation_test_page,
                     smtp=lambda: SmtpConfig(enabled=True, host="smtp.example.ch", port=465, security="ssl",
                                             username="u", password="p", from_address="leg@example.ch"),
                     pdf_renderer=pdf, pdf_problem=lambda: "", transport=box)
    object.__setattr__(made, "pages", pages)
    return made


def _on(db, runtime, *, billing_=False, invoices=False, email=EMAIL_OFF, wait=0):  # noqa: F811
    key, state = get_community_key(db), runtime.paths.state
    for step, on in (("billing", billing_), ("invoices", invoices)):
        automation.switch(db, state, key, step, on, today=TODAY)
    automation.set_email(db, state, key, email, test_address=TEST_TO, wait_hours=wait, today=TODAY)
    automation.set_from_month(db, "2027-07", today=TODAY)


def _run(db, runtime, hooks, now=NOW):  # noqa: F811
    job.run_all(db, runtime, hooks=hooks, now=now)
    return job.status(db)


def _addresses(db, without=()):
    for p in list_participants(db):
        email = "" if p.participant_id in without else f"{p.participant_id}@example.ch".replace("_", "")
        update_participant(db, p.participant_id, replace(p, email=email))


def _issued(db, runtime, hooks, without=()):  # noqa: F811
    _addresses(db, without)
    run_id = _released_run(db, runtime, _SIMPLE)
    _ready_profile(db)
    _on(db, runtime, invoices=True)
    _run(db, runtime, hooks)
    assert len(list_documents(db)) == 3
    automation.switch(db, runtime.paths.state, get_community_key(db), "invoices", False, today=TODAY)
    return run_id


# ── off by default, independent switches ────────────────────────────────────


def test_after_the_update_nothing_is_on_not_even_with_old_stored_switches(db_path, runtime, hooks):  # noqa: F811
    save_operation_settings(db_path, replace(get_operation_settings(db_path), auto_create_billing=True,
                                             auto_create_invoices=True, auto_send_invoices=True))
    assert get_automation(db_path) == automation.AutomationSettings()
    _write_month(db_path, _SIMPLE)
    assert _run(db_path, runtime, hooks) == {} and billing.list_billing_runs(db_path) == []
    assert not (runtime.paths.state / automation.MARKER_NAME).exists()


@pytest.mark.parametrize("step", ["billing", "invoices", "email"])
def test_each_step_works_alone(db_path, runtime, hooks, box, step):  # noqa: F811
    _addresses(db_path)
    _write_month(db_path, _SIMPLE)
    _ready_profile(db_path)
    _on(db_path, runtime, billing_=step == "billing", invoices=step == "invoices",
        email=EMAIL_REAL if step == "email" else EMAIL_OFF)
    result = _run(db_path, runtime, hooks)
    assert set(result) == {step}
    assert len(billing.list_billing_runs(db_path)) == (1 if step == "billing" else 0)
    assert list_documents(db_path) == [] and box.mails == []


# ── step 1: the draft ───────────────────────────────────────────────────────


def test_a_complete_month_gives_exactly_one_draft_never_a_release(db_path, runtime, hooks):  # noqa: F811
    _on(db_path, runtime, billing_=True)
    assert "wartet auf den Monatsversand (E31)" in _run(db_path, runtime, hooks)["billing"].messages[0]
    _write_month(db_path, _SIMPLE)
    for _ in range(3):
        _run(db_path, runtime, hooks)
    runs = billing.list_billing_runs(db_path)
    assert [(r.status, r.period_start, r.period_end) for r in runs] == [("draft", FIRST, LAST)]
    event = list_events(db_path, entity="automation", entity_id=f"run:{runs[0].id}")[0]
    assert (event.action, event.actor) == ("draft_created", "automation")
    assert job.status(db_path)["billing"].state == job.STATE_DONE      # "nothing to do" does not hide it


def test_hard_issues_wait_and_are_named(db_path, runtime, hooks):  # noqa: F811
    from tests.test_invoicing import M1, M2, M3
    _write_month(db_path, _SIMPLE, channels=[(M1, "export"), (M2, "import"), (M3, "import"), (M3, "export")])
    _on(db_path, runtime, billing_=True)
    result = _run(db_path, runtime, hooks)["billing"]
    assert result.state == job.STATE_WAITING and "keine Messwerte" in result.messages[0]
    assert billing.list_billing_runs(db_path) == []


def test_an_expensive_check_runs_once_per_state_of_the_data(db_path, runtime, hooks, monkeypatch):  # noqa: F811
    calls = []
    real = billing.compute_billing_preview
    monkeypatch.setattr(billing, "compute_billing_preview", lambda *a, **k: calls.append(1) or real(*a, **k))
    _write_month(db_path, _SIMPLE)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("UPDATE contract_versions SET valid_from = '2030-01-01'")          # no price: a hard issue
    _on(db_path, runtime, billing_=True)
    for _ in range(5):
        _run(db_path, runtime, hooks)
    assert len(calls) == 1


def test_months_before_the_chosen_one_and_the_running_month_are_never_touched(db_path, runtime, hooks):  # noqa: F811
    _write_month(db_path, _SIMPLE)
    _on(db_path, runtime, billing_=True)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("UPDATE community_settings SET setting_value = '2027-08' WHERE setting_key = 'automation.from_month'")
    _run(db_path, runtime, hooks)
    automation.set_from_month(db_path, "2027-07", today=TODAY)
    _run(db_path, runtime, hooks, now=datetime(2027, 7, 31, 12, 0, tzinfo=timezone.utc))
    assert billing.list_billing_runs(db_path) == []
    _run(db_path, runtime, hooks, now=datetime(2027, 7, 31, 22, 30, tzinfo=timezone.utc))   # 01.08. in Switzerland
    assert len(billing.list_billing_runs(db_path)) == 1


def test_a_cancelled_draft_comes_back_only_on_request(db_path, runtime, hooks):  # noqa: F811
    _write_month(db_path, _SIMPLE)
    _on(db_path, runtime, billing_=True)
    _run(db_path, runtime, hooks)
    billing.cancel_billing_run(db_path, billing.list_billing_runs(db_path)[0].id)
    _run(db_path, runtime, hooks)
    assert [r.status for r in billing.list_billing_runs(db_path)] == ["cancelled"]
    assert job.run_now(db_path, runtime, "billing", hooks=hooks, now=NOW).state == job.STATE_DONE
    assert sorted(r.status for r in billing.list_billing_runs(db_path)) == ["cancelled", "draft"]


def test_the_draft_is_checked_under_the_write_lock(db_path, runtime):  # noqa: F811
    _write_month(db_path, _SIMPLE)
    preview = billing.compute_billing_preview(db_path, runtime, FIRST, LAST)
    billing.save_draft(db_path, preview, unless=("draft", "released"))
    with pytest.raises(billing.BillingWorkflowError, match="schon eine Abrechnung"):
        billing.save_draft(db_path, preview, unless=("draft", "released"))
    assert len(billing.list_billing_runs(db_path)) == 1
    billing.save_draft(db_path, preview)                              # by hand several drafts stay possible


# ── step 2: the documents ───────────────────────────────────────────────────


def test_documents_only_after_the_release_and_only_once(db_path, runtime, hooks):  # noqa: F811
    _write_month(db_path, _SIMPLE)
    _ready_profile(db_path)
    _on(db_path, runtime, billing_=True, invoices=True)
    _run(db_path, runtime, hooks)
    assert list_documents(db_path) == []                              # a draft only: nothing
    billing.release_billing_run(db_path, billing.list_billing_runs(db_path)[0].id, runtime=runtime)
    for _ in range(3):
        _run(db_path, runtime, hooks)
    assert len(list_documents(db_path)) == 3
    for doc in list_documents(db_path):
        cancel_document(db_path, doc.id, "Test", render_document, today=TODAY)
    _run(db_path, runtime, hooks)
    assert len(list_documents(db_path)) == 3                          # cancelled ones are not replaced by themselves


def test_a_run_released_with_a_reason_stays_by_hand(db_path, runtime, hooks, box):  # noqa: F811
    _addresses(db_path)
    run_id = _released_run(db_path, runtime, _SIMPLE)
    _ready_profile(db_path)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("UPDATE billing_runs SET release_override_reason = 'Lücke' WHERE id = ?", (run_id,))
    _on(db_path, runtime, invoices=True, email=EMAIL_REAL)
    assert "mit Begründung" in _run(db_path, runtime, hooks)["invoices"].messages[0]
    assert list_documents(db_path) == []


def test_missing_bank_account_changed_master_data_and_changed_metering_data_wait(db_path, runtime, hooks):  # noqa: F811
    _released_run(db_path, runtime, _SIMPLE)
    _on(db_path, runtime, invoices=True)
    assert _run(db_path, runtime, hooks)["invoices"].state == job.STATE_WAITING                # no payment profile
    _ready_profile(db_path)
    original = {p.participant_id: p for p in list_participants(db_path)}
    update_participant(db_path, "cons_a", replace(original["cons_a"], address_line="Neue Gasse 5"))
    assert "seit dem Berechnen geändert" in _run(db_path, runtime, hooks)["invoices"].messages[0]
    update_participant(db_path, "cons_a", original["cons_a"])
    _write_month(db_path, {**_SIMPLE, next(k for k in _SIMPLE if k[1] == "import"): "0.5"}, name="korrektur")
    result = _run(db_path, runtime, hooks)["invoices"]
    assert result.state == job.STATE_WAITING and "anderes Ergebnis" in result.messages[0]
    assert list_documents(db_path) == []


# ── step 3: test e-mails ────────────────────────────────────────────────────


def test_test_mails_go_only_to_the_test_address_and_count_for_nothing(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_TEST, wait=24)
    for _ in range(3):
        _run(db_path, runtime, hooks)
    assert len(box.mails) == 3 and {m.to for m in box.mails} == {TEST_TO}
    for mail in box.mails:
        assert mail.subject.startswith("[TEST] ") and "nicht zugestellt" in mail.body
        assert all(a.filename.startswith("TEST_") for a in mail.attachments)
    assert all("TEST DER AUTOMATIK" in html for html in hooks.pages)
    for doc in list_documents(db_path):
        assert doc.sent_at is None and doc.deliveries == []
    assert get_automation(db_path).sequence == 0
    automation.new_test_round(db_path)
    _run(db_path, runtime, hooks)
    assert len(box.mails) == 6


def test_a_failed_test_mail_stops(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_TEST)
    box.fail = MailError("Server sagt nein")
    assert _run(db_path, runtime, hooks)["email"].state == job.STATE_STOPPED
    assert "Server sagt nein" in get_automation(db_path).stopped


# ── step 3: real e-mails ────────────────────────────────────────────────────


def test_real_mails_after_the_waiting_time_each_exactly_once(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    created = max(job._created_at(db_path, d.id) for d in list_documents(db_path))
    _on(db_path, runtime, email=EMAIL_REAL, wait=24)
    assert "Wartezeit bis" in _run(db_path, runtime, hooks, now=created + timedelta(hours=23))["email"].messages[0]
    assert box.mails == []
    for _ in range(3):
        _run(db_path, runtime, hooks, now=created + timedelta(hours=25))
    assert sorted(m.to for m in box.mails) == sorted(d.recipient_email for d in list_documents(db_path))
    assert len(box.mails) == 3 and not any("TEST" in m.subject for m in box.mails)
    assert all(d.sent_at is not None for d in list_documents(db_path))
    assert get_automation(db_path).sequence == 3
    marker = json.loads((runtime.paths.state / automation.MARKER_NAME).read_text(encoding="utf-8"))
    assert marker["sequence"] == {get_community_key(db_path): 3}


def test_one_missing_address_keeps_every_mail_of_the_run_back(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks, without=("cons_b",))
    last = next(d for d in list_documents(db_path) if d.participant_id == "cons_b")
    _on(db_path, runtime, email=EMAIL_REAL)
    result = _run(db_path, runtime, hooks)["email"]
    assert result.state == job.STATE_WAITING and f"{last.number} {last.recipient_label}: keine E-Mail-Adresse"         in result.messages[0] and box.mails == []
    record_delivery(db_path, last.id, "paper")                        # delivered on paper: the others go
    _run(db_path, runtime, hooks)
    assert sorted(m.to for m in box.mails) == ["consa@example.ch", "solar@example.ch"]


def test_the_first_failure_stops_and_the_failed_one_is_never_retried(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)
    box.fail = lambda mail: MailError("Postfach voll") if len(box.mails) == 1 else None
    assert _run(db_path, runtime, hooks)["email"].state == job.STATE_STOPPED
    assert len(box.mails) == 1 and "Postfach voll" in get_automation(db_path).stopped
    assert any("Automatik von" in w for w in get_state().get()["warnings"])
    box.fail = None
    _run(db_path, runtime, hooks)
    assert len(box.mails) == 1                                        # stopped
    job.resume(db_path, runtime)
    assert not any("Automatik von" in w for w in get_state().get()["warnings"])
    result = _run(db_path, runtime, hooks)["email"]
    assert len(box.mails) == 1 and "fehlgeschlagen; von Hand" in result.messages[0]


def test_an_unclear_outcome_is_never_sent_again(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)
    box.fail = MailError("Verbindung weg", uncertain=True)
    assert "Ergebnis unklar" in _run(db_path, runtime, hooks)["email"].messages[0]
    box.fail = None
    job.resume(db_path, runtime)
    assert "unklar" in _run(db_path, runtime, hooks)["email"].messages[0] and box.mails == []


def test_a_crash_between_attempt_and_result_is_never_sent_again(db_path, runtime, hooks, box, monkeypatch):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)

    def crash(*args):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _run(db_path, runtime, replace(hooks, transport=crash))
    result = _run(db_path, runtime, hooks)["email"]
    assert result.state == job.STATE_WAITING and "unklar" in result.messages[0] and box.mails == []


def test_stopping_in_the_middle_counts_before_the_next_mail(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)
    box.fail = lambda mail: automation.stop(db_path, automation.STOPPED_BY_HAND)
    assert _run(db_path, runtime, hooks)["email"].state == job.STATE_STOPPED
    assert len(box.mails) == 1


def test_a_changed_bank_account_or_changed_data_keep_the_mails_back(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)
    _ready_profile(db_path, payee="Anderes Konto")
    assert "Bankkonto wurde seither geändert" in _run(db_path, runtime, hooks)["email"].messages[0]
    _ready_profile(db_path)
    _write_month(db_path, {**_SIMPLE, next(k for k in _SIMPLE if k[1] == "import"): "0.5"}, name="korrektur")
    assert "anderes Ergebnis" in _run(db_path, runtime, hooks)["email"].messages[0]
    assert box.mails == []


def test_without_a_mailbox_or_pdf_nothing_is_sent_and_it_waits(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)
    for broken in (replace(hooks, smtp=lambda: SmtpConfig()), replace(hooks, pdf_problem=lambda: "Kein Pango")):
        assert _run(db_path, runtime, broken)["email"].state == job.STATE_WAITING
    assert box.mails == [] and get_automation(db_path).stopped == ""


# ── restore, copies, errors ─────────────────────────────────────────────────


def test_an_older_database_is_noticed_and_nothing_is_sent_twice(db_path, runtime, hooks, box, tmp_path):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)
    old = tmp_path / "gestern.db"
    with closing(sqlite3.connect(db_path)) as src, closing(sqlite3.connect(old)) as dst:
        src.backup(dst)
    _run(db_path, runtime, hooks)
    assert len(box.mails) == 3
    with closing(sqlite3.connect(old)) as src, closing(sqlite3.connect(db_path)) as dst:
        src.backup(dst)                                               # not through Shareomat's own restore
    assert all(d.sent_at is None for d in list_documents(db_path))
    assert _run(db_path, runtime, hooks)["email"].state == job.STATE_STOPPED
    assert "zurückgespielter Stand" in get_automation(db_path).stopped and len(box.mails) == 3
    job.resume(db_path, runtime)                                      # confirmed: from here on it counts as current
    assert automation.binding_problem(db_path, runtime.paths.state, get_community_key(db_path)) == ""


def test_a_copy_on_another_computer_does_nothing(db_path, runtime, hooks, box, tmp_path):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)
    other = replace(runtime, paths=replace(runtime.paths, state=tmp_path / "anderer-rechner"))
    assert _run(db_path, other, hooks)["email"].state == job.STATE_STOPPED
    assert box.mails == [] and "anderen Installation" in get_automation(db_path).stopped


def test_shareomats_own_restore_stops_every_leg(db_path, runtime):  # noqa: F811
    _on(db_path, runtime, billing_=True)
    create_community(db_path, Community(community_id="ZEV-002", name="LEG Beta"))
    second = list_legs(db_path)[1]["id"]
    copy = db_path.with_name("kopie.db")
    with closing(sqlite3.connect(db_path)) as src, closing(sqlite3.connect(copy)) as dst:
        src.backup(dst)
    _after_restore(copy, "x.zip", {})
    assert get_automation(copy).stopped == automation.STOPPED_BY_RESTORE and get_automation(copy).billing
    with use_leg(second):
        assert get_automation(copy).stopped == ""                     # never used the automation: nothing to stop
    assert get_automation(db_path).stopped == ""


def test_an_unexpected_error_stops_only_this_leg(db_path, runtime, hooks, monkeypatch):  # noqa: F811
    _on(db_path, runtime, billing_=True)
    create_community(db_path, Community(community_id="ZEV-002", name="LEG Beta"))
    first, second = (leg["id"] for leg in list_legs(db_path))
    with use_leg(second):
        _on(db_path, runtime, billing_=True)
    real = job._STEP_FUNCTIONS["billing"]

    def broken(*args, **kw):
        if job._leg_row_id(db_path) == first:
            raise ValueError("kaputt")
        return real(*args, **kw)

    monkeypatch.setitem(job._STEP_FUNCTIONS, "billing", broken)
    job.run_all(db_path, runtime, hooks=hooks, now=NOW)
    with use_leg(first):
        assert "Unerwarteter Fehler" in get_automation(db_path).stopped
    with use_leg(second):
        assert get_automation(db_path).stopped == "" and "billing" in job.status(db_path)


def test_a_busy_database_only_waits(db_path, runtime, hooks, monkeypatch):  # noqa: F811
    def busy(*args, **kw):
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error

    _on(db_path, runtime, billing_=True)
    monkeypatch.setitem(job._STEP_FUNCTIONS, "billing", busy)
    assert _run(db_path, runtime, hooks)["billing"].state == job.STATE_WAITING
    assert get_automation(db_path).stopped == ""


# ── probe and run now ───────────────────────────────────────────────────────


def test_a_probe_changes_nothing_at_all(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)

    def content():
        with closing(sqlite3.connect(db_path)) as conn:
            return "\n".join(conn.iterdump())

    before, state = content(), sorted(p.name for p in runtime.paths.state.iterdir())
    result = job.probe(db_path, runtime, "email", hooks=hooks, now=NOW)
    assert len(result.messages) == 3 and all("würde" in m for m in result.messages)
    for step in ("billing", "invoices"):
        job.probe(db_path, runtime, step, hooks=hooks, now=NOW)
    broken = replace(runtime, paths=replace(runtime.paths, state=runtime.paths.state / "fremd"))
    assert job.probe(db_path, broken, "email", hooks=hooks, now=NOW).state == job.STATE_STOPPED
    assert content() == before and sorted(p.name for p in runtime.paths.state.iterdir()) == state and box.mails == []


def test_a_probe_works_before_anything_is_switched_on(db_path, runtime, hooks):  # noqa: F811
    _write_month(db_path, _SIMPLE)
    result = job.probe(db_path, runtime, "billing", hooks=hooks, now=NOW)
    assert result.messages == ["07/2027: würde einen Entwurf anlegen."]


def test_only_one_step_at_a_time(db_path, runtime, hooks):  # noqa: F811
    _on(db_path, runtime, billing_=True)
    with job._run_lock:
        with pytest.raises(job.AutomationBusy):
            job.run_now(db_path, runtime, "billing", hooks=hooks, now=NOW)
        job.run_all(db_path, runtime, hooks=hooks, now=NOW)          # skipped, not queued
    assert job.status(db_path) == {}


# ── the page ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kw", [dict(mode="alles"), dict(mode=EMAIL_TEST, test_address=""),
                                dict(mode=EMAIL_TEST, test_address="kein@"), dict(mode=EMAIL_REAL, wait_hours=169),
                                dict(mode=EMAIL_TEST, test_address="a@example.ch\nBcc: b@example.ch")])
def test_bad_e_mail_settings_are_refused(db_path, runtime, kw):  # noqa: F811
    with pytest.raises(AutomationError):
        automation.set_email(db_path, runtime.paths.state, get_community_key(db_path),
                             **{"test_address": TEST_TO, "wait_hours": 0, "today": TODAY, **kw})
    assert get_automation(db_path).email == EMAIL_OFF


def _site(server):  # noqa: F811
    _two_legs(server["db"])
    admin = _setup_admin(server)
    return admin, "/leg/leg-0001/automation"


def test_switching_on_the_page_with_audit(server):  # noqa: F811
    admin, url = _site(server)
    db = server["db"]
    html = admin.get(url)[2]
    assert "Kein Schritt ist eingeschaltet" in html and html.count("Probelauf (tut nichts)") == 3
    csrf = admin.page_csrf(url)
    admin.post(url + "/billing", {"csrf_token": csrf, "on": "1"})
    assert get_automation(db).billing and not get_automation(db).invoices
    admin.post(url + "/email", {"csrf_token": csrf, "mode": "real", "test_address": "", "wait_hours": "24",
                                "confirm_password": ""})
    assert get_automation(db).email == EMAIL_OFF                      # "real" needs the password every time
    admin.post(url + "/email", {"csrf_token": csrf, "mode": "real", "test_address": "", "wait_hours": "24",
                                "confirm_password": PASSWORD})
    assert get_automation(db).email == EMAIL_REAL
    admin.post(url + "/run/email", {"csrf_token": csrf})
    assert "run_now" not in {e.action for e in list_events(db, entity="automation")}     # real: password again
    admin.post(url + "/stop", {"csrf_token": csrf})
    assert get_automation(db).stopped == automation.STOPPED_BY_HAND and "Angehalten:" in admin.get(url)[2]
    admin.post(url + "/resume", {"csrf_token": csrf})
    assert get_automation(db).stopped
    admin.post(url + "/resume", {"csrf_token": csrf, "confirm_password": PASSWORD})
    assert get_automation(db).stopped == ""
    assert admin.get(url + "?probe=billing")[0] == 200 and "Probelauf:" in admin.get(url + "?probe=billing")[2]
    assert {"switched", "stopped", "resumed"} <= {e.action for e in list_events(db, entity="automation")}
    with use_leg(list_legs(db)[1]["id"]):
        assert not get_automation(db).any_on                          # the other LEG is not affected


def test_stopping_needs_no_password_switching_on_does(server):  # noqa: F811
    admin, url = _site(server)
    _age_password_entry(server)
    csrf = admin.page_csrf(url)
    admin.post(url + "/billing", {"csrf_token": csrf, "on": "1"})
    assert not get_automation(server["db"]).billing
    admin.post(url + "/stop", {"csrf_token": csrf})
    assert get_automation(server["db"]).stopped


def test_rights(server):  # noqa: F811
    assert required_permission("POST", "automation", ["email"]) == "automation.manage"
    assert required_permission("POST", "automation", ["stop"]) == "billing.approve"
    assert required_permission("POST", "automation", ["stop", "x"]) == "automation.manage"
    assert {n for n, (_, rights) in ROLES.items() if "automation.manage" in rights} == {"admin", "leg_admin"}
    _site(server)
    db = server["db"]
    legs = {leg["key"]: leg["id"] for leg in list_legs(db)}
    _user(db, "rechnung", {legs["leg-0001"]: "billing"})
    _user(db, "verwalter", {legs["leg-0002"]: "leg_admin"})
    url = "/leg/leg-0001/automation"
    clerk, manager = _browser_for(server, "rechnung"), _browser_for(server, "verwalter")
    csrf = clerk.page_csrf(url)
    assert clerk.post(url + "/billing", {"csrf_token": csrf, "on": "1"})[0] == 403
    clerk.post(url + "/stop", {"csrf_token": csrf})
    assert get_automation(db).stopped == automation.STOPPED_BY_HAND
    assert manager.get(url)[0] == 403
    assert manager.post(url + "/resume", {"csrf_token": manager.page_csrf("/leg/leg-0002/automation"),
                                          "confirm_password": PASSWORD})[0] == 403


def test_unknown_actions_are_refused(server):  # noqa: F811
    admin, url = _site(server)
    csrf = admin.page_csrf(url)
    for path in ("/release", "/run/release", "/run/../x", "/email/x", ""):
        admin.post(url + path, {"csrf_token": csrf, "on": "1"})
    admin.post(url + "/billing", {"csrf_token": "falsch", "on": "1"})
    assert not get_automation(server["db"]).any_on
    assert page.STEP_LABELS.keys() == {"billing", "invoices", "email"}             # no step releases a billing


# ── the notice to the operator ──────────────────────────────────────────────


OPERATOR = "ich@example.ch"


def test_the_operator_is_told_once_per_stop_and_only_when_switched_on(db_path, runtime, hooks, box):  # noqa: F811
    _on(db_path, runtime, billing_=True)
    automation.stop(db_path, "Ein Problem")
    _run(db_path, runtime, hooks)
    assert box.mails == []                                            # the switch is off
    automation.set_notify(db_path, True, OPERATOR)
    for _ in range(3):
        _run(db_path, runtime, hooks)
    assert [m.to for m in box.mails] == [OPERATOR]
    assert "Ein Problem" in box.mails[0].body and box.mails[0].attachments == ()
    automation.resume(db_path, runtime.paths.state, get_community_key(db_path))
    automation.stop(db_path, "Ein Problem")                           # the same again after a resume: told again
    _run(db_path, runtime, hooks)
    assert len(box.mails) == 2


def test_no_notice_after_stopping_by_hand_or_when_nothing_is_on(db_path, runtime, hooks, box):  # noqa: F811
    automation.set_notify(db_path, True, OPERATOR)
    automation.stop(db_path, "Ein Problem")
    _run(db_path, runtime, hooks)
    _on(db_path, runtime, billing_=True)
    automation.stop(db_path, automation.STOPPED_BY_HAND)
    _run(db_path, runtime, hooks)
    assert box.mails == []


def test_a_notice_that_fails_is_recorded_and_not_repeated_every_minute(db_path, runtime, hooks, box):  # noqa: F811
    _on(db_path, runtime, billing_=True)
    automation.set_notify(db_path, True, OPERATOR)
    automation.stop(db_path, "Ein Problem")
    calls = []
    for failure in (MailError("Postfach weg"), ValueError("kaputt")):
        box.fail = lambda mail, f=failure: calls.append(1) or (_ for _ in ()).throw(f)
        for _ in range(3):
            _run(db_path, runtime, hooks)
        automation.resume(db_path, runtime.paths.state, get_community_key(db_path))
        automation.stop(db_path, "Ein Problem")
    assert len(calls) == 2
    assert [e.action for e in list_events(db_path, entity="automation")].count("notify_failed") == 2


def test_the_notice_never_goes_to_a_participant(db_path, runtime, hooks, box):  # noqa: F811
    _issued(db_path, runtime, hooks)
    _on(db_path, runtime, email=EMAIL_REAL)
    automation.set_notify(db_path, True, OPERATOR)
    box.fail = lambda mail: MailError("Postfach voll") if mail.to != OPERATOR else None
    _run(db_path, runtime, hooks)
    assert [m.to for m in box.mails] == [OPERATOR] and "Postfach voll" in box.mails[0].body


@pytest.mark.parametrize("address", ["", "kein@", "a@example.ch,b@example.ch", "a@example.ch\nBcc: b@example.ch"])
def test_a_bad_notice_address_is_refused(db_path, address):  # noqa: F811
    with pytest.raises(AutomationError):
        automation.set_notify(db_path, True, address)
    assert not get_automation(db_path).notify


# ── the control page ────────────────────────────────────────────────────────


def test_the_control_page_shows_every_switch_in_the_order_of_the_work(server):  # noqa: F811
    admin, url = _site(server)
    html = admin.get(url)[2]
    places = [html.index(f'id="{anchor}"') for anchor in ("fetch", "billing", "release", "invoices", "email", "notify",
                                                         "backup")]
    assert places == sorted(places)
    for number, title in enumerate(("Messdaten automatisch abholen", "Abrechnung automatisch erstellen",
                                    "Abrechnung freigeben", "Rechnungen automatisch erstellen",
                                    "Rechnungen automatisch per E-Mail versenden", "Meldung bei Problemen",
                                    "Automatische Sicherung"), start=1):
        assert f"{number}. {title}" in html
    assert html.count("Probelauf (tut nichts)") == 3


def test_switching_the_backup_from_the_control_page_comes_back_to_it(server):  # noqa: F811
    from shareomat.database.auto_backup import get_auto_backup
    admin, url = _site(server)
    _age_password_entry(server)
    form = {"csrf_token": admin.page_csrf(url), "return_to": "automation", "return_leg": "leg-0002",
            "return_anchor": "backup", "auto_backup_enabled": "on", "auto_backup_hour": "2", "auto_backup_keep": "14"}
    status, headers, _ = admin.post("/settings/backup/auto", form)
    assert status == 303 and headers["Location"] == "/leg/leg-0002/automation#backup"
    assert not get_auto_backup(server["db"]).enabled                  # its own rule still holds: the password
    admin.post("/settings/backup/auto", {**form, "confirm_password": PASSWORD})
    assert get_auto_backup(server["db"]).enabled
    for bad in ("https://evil.example", "../../x", "leg-9999", "leg-0002/../x"):
        location = admin.post("/settings/backup/auto", {**form, "return_leg": bad, "return_anchor": "x\r\nSet-Cookie: a"})[1]["Location"]
        assert location.startswith("/leg/leg-0001/automation#x") and "evil" not in location and "\n" not in location


def test_a_leg_admin_sees_but_cannot_change_what_belongs_to_the_installation(server):  # noqa: F811
    from shareomat.database.auto_backup import get_auto_backup
    _site(server)
    db = server["db"]
    _user(db, "verwalter", {leg["id"]: "leg_admin" for leg in list_legs(db)})
    manager = _browser_for(server, "verwalter")
    url = "/leg/leg-0001/automation"
    html = manager.get(url)[2]
    assert "Ändern kann das nur der Installations-Admin" in html and "/settings/backup/auto" not in html
    form = {"csrf_token": manager.page_csrf(url), "return_to": "automation", "auto_backup_enabled": "on",
            "auto_backup_hour": "2", "auto_backup_keep": "14"}
    assert manager.post("/settings/backup/auto", form)[0] == 403
    assert manager.post("/external-data/swisseldex_schedule", {**form, "interval_hours": "6"})[0] == 403
    assert not get_auto_backup(db).enabled
    manager.post(url + "/notify", {"csrf_token": manager.page_csrf(url), "on": "1", "notify_address": OPERATOR})
    with use_leg(list_legs(db)[0]["id"]):
        assert get_automation(db).notify_address == OPERATOR


def test_fetching_the_data_is_switched_through_its_own_page(server, monkeypatch):  # noqa: F811
    class Receiver:
        configured, on, hours = True, False, 6

        def snapshot(self):
            return {"auto_sync": self.on, "interval_hours": self.hours, "last_sync_success_at": None,
                    "configured": True, "state_error": ""}

        def schedule(self):
            return self.on, self.hours

        def set_schedule(self, on, hours):
            Receiver.on, Receiver.hours = on, hours

    admin, url = _site(server)
    get_state().register_swisseldex(Receiver(), list_legs(server["db"])[0]["id"])
    try:
        html = admin.get(url)[2]
        assert "/external-data/swisseldex_schedule" in html and "1. Messdaten automatisch abholen" in html
        status, headers, _ = admin.post("/external-data/swisseldex_schedule", {
            "csrf_token": admin.page_csrf(url), "return_to": "automation", "return_leg": "leg-0001",
            "return_anchor": "fetch", "sx_leg": "leg-0001", "auto_sync": "1", "interval_hours": "3"})
        assert headers["Location"] == "/leg/leg-0001/automation#fetch" and (Receiver.on, Receiver.hours) == (True, 3)
        admin.post("/external-data/swisseldex_schedule", {
            "csrf_token": admin.page_csrf(url), "return_to": "automation", "sx_leg": "leg-0001", "interval_hours": "3"})
        assert Receiver.on is False
    finally:
        get_state().register_swisseldex(None, list_legs(server["db"])[0]["id"])


def test_the_test_notice_is_limited(server, monkeypatch):  # noqa: F811
    admin, url = _site(server)
    sent = []
    monkeypatch.setattr(page, "send_test_notice", lambda *a, **k: sent.append(a[2]) or "")
    csrf = admin.page_csrf(url)
    admin.post(url + "/notify-test", {"csrf_token": csrf})
    assert sent == []                                                 # no address yet
    admin.post(url + "/notify", {"csrf_token": csrf, "on": "1", "notify_address": OPERATOR})
    for _ in range(page._NOTICE_TESTS_PER_HOUR + 3):
        admin.post(url + "/notify-test", {"csrf_token": csrf})
    assert sent == [OPERATOR] * page._NOTICE_TESTS_PER_HOUR
