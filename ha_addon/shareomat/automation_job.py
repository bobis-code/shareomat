# -*- coding: utf-8 -*-
"""
File: shareomat/automation_job.py

Purpose:
    Carry out the automation of a LEG (ADR-0031): what each step would do,
    and doing it.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * Every step works for itself: it only looks at what is there (confirmed
      and complete month, released billing, created documents). Releasing a
      billing stays with a human.
    * Nothing here computes, issues or sends by its own rules. It calls the
      same functions as the pages and adds reasons not to.
    * dry=True only tells what would happen and changes nothing.
    * A step that can't go on waits and says why. A failed or unclear e-mail,
      a foreign database or an unexpected error stops the automation of this
      LEG until somebody resumes it.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from shareomat.config import SmtpConfig, smtp_problems
from shareomat.core.delivery.document_mail import DocumentMailError, send_document_email, test_document_mail
from shareomat.core.delivery.mail import MailError, OutgoingMail, send_mail, valid_address
from shareomat.core.delivery.pdf import pdf_unavailable_reason, render_pdf
from shareomat.database import automation, billing, invoicing
from shareomat.database.audit import list_events, log_event
from shareomat.database.automation import (
    EMAIL_OFF,
    EMAIL_REAL,
    STEP_BILLING,
    STEP_EMAIL,
    STEP_INVOICES,
    STEPS,
    AutomationSettings,
    get_automation,
    last_closed_month,
)
from shareomat.database.billing_review import OPERATOR_KINDS, kind_of, kind_title
from shareomat.database.community import get_community_key, list_legs
from shareomat.database.config_builder import IncompleteConfigError
from shareomat.database.sqlite import connect
from shareomat.leg_const import BILLING_STATUS_CANCELLED, BILLING_STATUS_DRAFT, BILLING_STATUS_RELEASED
from shareomat.leg_context import use_leg
from shareomat.models.invoicing import DELIVERY_STATUS_FAILED, DOC_STATUS_CANCELLED
from shareomat.security.context import background_actor

logger = logging.getLogger(__name__)

STATE_NOTHING = "nothing"     # nothing to do
STATE_WAITING = "waiting"     # something is missing; tried again by itself
STATE_DONE = "done"           # did something (dry: would do something)
STATE_STOPPED = "stopped"     # stands still until resumed

MAX_MAILS_PER_PASS = 100
_AUDIT = "automation"


@dataclass
class StepResult:
    step: str
    state: str = STATE_NOTHING
    messages: list[str] = field(default_factory=list)
    at: datetime | None = None
    dry: bool = False

    def wait(self, message: str) -> None:
        self.messages.append(message)
        if self.state == STATE_NOTHING:
            self.state = STATE_WAITING

    def did(self, message: str) -> None:
        self.messages.append(message)
        self.state = STATE_DONE


@dataclass(frozen=True)
class Hooks:
    """What the steps need from the web layer and the outside; replaced in tests."""

    render: Callable
    page_html: Callable
    test_page_html: Callable
    smtp: Callable[[], SmtpConfig]
    pdf_renderer: Callable[[str], bytes] = render_pdf
    pdf_problem: Callable[[], str] = pdf_unavailable_reason
    transport: Callable = send_mail


class AutomationBusy(Exception):
    """A step is running right now."""


class _Stop(Exception):
    """Stand still: the reason is stored and shown."""


_run_lock = threading.Lock()
_status: dict[tuple[str, int], dict[str, StepResult]] = {}
_memo: dict[tuple, object] = {}          # expensive answers, only as long as the data they came from are unchanged


# ── Private helpers ──────────────────────────────────────────────────────────


def _local_today(now: datetime) -> date:
    return now.astimezone(billing._TZ).date()


def _revisions(db_path: Path) -> tuple:
    with connect(db_path) as conn:
        return billing._basis_revisions(conn, db_path)


def _remembered(db_path: Path, what: tuple, compute: Callable[[], object]):
    """compute(), at most once per state of master data and metering data."""
    leg = get_community_key(db_path)
    key = (str(db_path), leg, *what)
    revisions = _revisions(db_path)
    known = _memo.get(key)
    if known is not None and known[0] == revisions:
        return known[1]
    value = compute()
    _memo[key] = (revisions, value)
    return value


def _month_name(first: date) -> str:
    return f"{first.month:02d}/{first.year}"


def _month_end(first: date) -> date:
    return date(first.year + first.month // 12, first.month % 12 + 1, 1) - timedelta(days=1)


def _months(settings: AutomationSettings, today: date) -> list[date]:
    """The closed months the automation may touch, oldest first."""
    months, month = [], settings.first_day
    while month is not None and month <= last_closed_month(today):
        months.append(month)
        month = _month_end(month) + timedelta(days=1)
    return months


def _in_scope(run, settings: AutomationSettings) -> bool:
    return settings.first_day is not None and run.period_start is not None and run.period_start >= settings.first_day


# ── step 1: the draft ──


def _preview_problem(preview) -> str:
    """Why a computed month can't be drafted by itself, or "": something blocks, or the grid operator's values
    are missing or contradict its E31. Those need an answer of the grid operator, or a person's reason."""
    availability = preview.availability
    if availability.hard_issues:
        return (f"{len(availability.hard_issues)} Prüfpunkt(e), die eine Freigabe verhindern: "
                + " ".join(availability.hard_issues[:3]))
    kinds = {kind_of(message) for message in availability.blocking_issues} & OPERATOR_KINDS
    if kinds:
        titles = ", ".join(sorted(kind_title(kind) for kind in kinds))
        return (f"Der Monatsversand ist da, aber die Einzelwerte (E66) passen noch nicht dazu: {titles}. Bitte beim "
                "Netzbetreiber melden. Von Hand lässt sich der Monat mit Begründung abrechnen.")
    return ""


def _month_problem(db_path: Path, runtime, first: date) -> str:
    """Why the month can't be drafted yet, or "". Reads and computes, changes nothing."""
    if not billing.month_confirmed(db_path, first):
        return "wartet auf den Monatsversand (E31) des Netzbetreibers."
    try:
        preview = billing.compute_billing_preview(db_path, runtime, first, _month_end(first))
    except (IncompleteConfigError, billing.BillingWorkflowError) as exc:
        return f"lässt sich nicht berechnen: {exc}"
    return _preview_problem(preview)


def _step_billing(db_path: Path, runtime, settings: AutomationSettings, hooks: Hooks, now: datetime, *,
                  dry: bool, forced: bool) -> StepResult:
    result = StepResult(STEP_BILLING, dry=dry)
    runs = billing.list_billing_runs(db_path)
    # A month the operator cancelled stays theirs; only "run now" drafts it again.
    blocking = (BILLING_STATUS_DRAFT, BILLING_STATUS_RELEASED) + (() if forced else (BILLING_STATUS_CANCELLED,))
    months = _months(settings, _local_today(now))
    for first in months:
        last = _month_end(first)
        there = [r for r in runs if r.status in blocking and r.period_start <= last and r.period_end >= first]
        if there:
            if all(r.status == BILLING_STATUS_CANCELLED for r in there):
                result.messages.append(f"{_month_name(first)}: storniert. Neu berechnen von Hand oder mit «Jetzt ausführen».")
            continue
        problem = _remembered(db_path, ("month", first), lambda: _month_problem(db_path, runtime, first))
        if problem:
            result.wait(f"{_month_name(first)}: {problem}")
            continue
        if dry:
            result.did(f"{_month_name(first)}: würde einen Entwurf anlegen.")
            continue
        preview = billing.compute_billing_preview(db_path, runtime, first, last)
        if _preview_problem(preview):
            result.wait(f"{_month_name(first)}: Daten haben sich gerade geändert.")
            continue
        try:
            run = billing.save_draft(db_path, preview, unless=blocking)
        except billing.BillingWorkflowError as exc:
            result.wait(f"{_month_name(first)}: {exc}")
            continue
        soft = len(preview.availability.blocking_issues)
        log_event(db_path, _AUDIT, f"run:{run.id}", "draft_created",
                  f"Entwurf {run.id} für {_month_name(first)} angelegt, {soft} offene Prüfpunkte")
        result.did(f"{_month_name(first)}: Entwurf {run.id} angelegt"
                   + (f", {soft} offene Prüfpunkt(e)." if soft else ", keine offenen Prüfpunkte."))
    if not result.messages:
        result.messages.append("Kein abgeschlossener Monat ohne Abrechnung.")
    return result


# ── step 2: the documents ──


def _run_problem(db_path: Path, runtime, run) -> str:
    """Why documents of a released run must not be created or sent by themselves, or ""."""
    if run.release_override_reason:
        return "mit Begründung freigegeben, das bleibt Handarbeit (ADR-0013)."
    differs = _remembered(db_path, ("differs", run.id),
                          lambda: bool(billing.released_runs_differing(db_path, runtime, [run.id])))
    if differs:
        return "die heutigen Daten ergeben ein anderes Ergebnis als die Freigabe. Bitte von Hand prüfen."
    return ""


def _label(run) -> str:
    return invoicing.period_label(run.period_start, run.period_end) or f"Abrechnung {run.id}"


def _step_invoices(db_path: Path, runtime, settings: AutomationSettings, hooks: Hooks, now: datetime, *,
                   dry: bool, forced: bool) -> StepResult:
    result = StepResult(STEP_INVOICES, dry=dry)
    today = _local_today(now)
    for run in sorted(billing.list_billing_runs(db_path), key=lambda r: r.id):
        if run.status != BILLING_STATUS_RELEASED or not _in_scope(run, settings):
            continue
        # Documents that were ever created, also cancelled ones: the rest is the operator's decision.
        if invoicing.list_documents(db_path, run_id=run.id) or invoicing.missing_documents(db_path, run.id)[1] == 0:
            continue
        problems = invoicing.issue_problems(db_path, run.id, today=today) + invoicing.recipient_changes(db_path, run.id)
        problem = " ".join(problems[:3]) or _run_problem(db_path, runtime, run)
        if problem:
            result.wait(f"{_label(run)}: {problem}")
            continue
        missing = invoicing.missing_documents(db_path, run.id)[1]
        if dry:
            result.did(f"{_label(run)}: würde {missing} Beleg(e) erstellen.")
            continue
        try:
            documents = invoicing.issue_documents(db_path, run.id, hooks.render, today=today)
        except invoicing.InvoicingError as exc:
            result.wait(f"{_label(run)}: {exc}")
            continue
        log_event(db_path, _AUDIT, f"run:{run.id}", "documents_created",
                  f"{len(documents)} Beleg(e) zu Abrechnung {run.id}: " + ", ".join(d.number for d in documents))
        result.did(f"{_label(run)}: {len(documents)} Beleg(e) erstellt.")
    if not result.messages:
        result.messages.append("Keine freigegebene Abrechnung ohne Belege.")
    return result


# ── step 3: the e-mails ──


def _created_at(db_path: Path, document_id: int) -> datetime:
    with connect(db_path) as conn:
        return datetime.fromisoformat(conn.execute("SELECT created_at FROM billing_documents WHERE id = ?",
                                                   (document_id,)).fetchone()[0])


def _document_problem(db_path: Path, doc) -> str:
    if not doc.integrity_ok:
        return "Prüfsumme stimmt nicht."
    if not doc.recipient_email:
        return "keine E-Mail-Adresse. Papier zustellen und die Zustellung erfassen, dann gehen die übrigen."
    if not valid_address(doc.recipient_email):
        return "ungültige E-Mail-Adresse."
    own = [d for d in doc.deliveries if d.item == "document"]
    if doc.unknown_email_outcome("document") is not None:
        return "Ergebnis eines früheren Versands unklar; im Postfach unter «Gesendet» nachsehen."
    if any(d.status == DELIVERY_STATUS_FAILED for d in own):
        return "ein früherer Versand ist fehlgeschlagen; von Hand senden."
    if doc.is_invoice and doc.payment_profile_version != invoicing.get_payment_profile(db_path).version:
        return "das Bankkonto wurde seither geändert."
    return ""


def _test_key(doc, settings: AutomationSettings) -> str:
    return f"test:{settings.test_round}:{doc.id}"


def _pending(db_path: Path, run_id: int) -> list:
    return sorted((d for d in invoicing.unsent_documents(db_path, run_id)
                   if d.status != DOC_STATUS_CANCELLED and d.sent_at is None), key=lambda d: d.number)


def _step_email(db_path: Path, runtime, settings: AutomationSettings, hooks: Hooks, now: datetime, *,
                dry: bool, forced: bool) -> StepResult:
    result = StepResult(STEP_EMAIL, dry=dry)
    if settings.email == EMAIL_OFF:
        result.wait("Der E-Mail-Schritt steht auf «aus».")
        return result
    real = settings.email == EMAIL_REAL
    ready: list = []
    for run in sorted(billing.list_billing_runs(db_path), key=lambda r: r.id):
        if run.status != BILLING_STATUS_RELEASED or not _in_scope(run, settings):
            continue
        documents = _pending(db_path, run.id)
        if not real:
            documents = [d for d in documents
                         if not list_events(db_path, entity=_AUDIT, entity_id=_test_key(d, settings), limit=1)]
        if not documents:
            continue
        # Everything of the run is checked before its first e-mail: all of it or nothing.
        problems = [f"{d.number} {d.recipient_label}: {p}" for d in documents if (p := _document_problem(db_path, d))]
        problem = " ".join(problems[:3]) or _run_problem(db_path, runtime, run)
        if not problem and real:
            due = max(_created_at(db_path, d.id) for d in documents) + timedelta(hours=settings.wait_hours)
            if due > now:
                problem = f"Wartezeit bis {due.astimezone(billing._TZ):%d.%m.%Y %H:%M}."
        if problem:
            result.wait(f"{_label(run)}: {problem}")
        else:
            ready += [(run, d) for d in documents]
    if not ready:
        if not result.messages:
            result.messages.append("Keine erstellten Belege, die noch zu senden sind.")
        return result
    smtp = hooks.smtp()
    blocked = smtp_problems(smtp) + [r for r in (hooks.pdf_problem(),) if r]
    if blocked:
        result.wait("E-Mail-Versand nicht möglich: " + blocked[0])
        return result
    for run, doc in ready[:MAX_MAILS_PER_PASS]:
        target = doc.recipient_email if real else settings.test_address
        if dry:
            result.did(f"{doc.number} ({doc.recipient_label}): würde {'' if real else 'als TEST '}an {target} gehen.")
            continue
        _send_one(db_path, runtime, settings, hooks, smtp, doc, result, real=real)
    return result


def _send_one(db_path: Path, runtime, settings: AutomationSettings, hooks: Hooks, smtp: SmtpConfig, doc,
              result: StepResult, *, real: bool) -> None:
    # Read again before every single e-mail: a stop or a changed switch counts at once.
    current = get_automation(db_path)
    if current.stopped or current.email != settings.email or current.test_address != settings.test_address:
        raise _Stop(current.stopped or "Die Einstellung wurde während des Versands geändert.")
    if not real:
        try:
            hooks.transport(smtp, test_document_mail(db_path, doc, hooks.test_page_html(doc), settings.test_address,
                                                     pdf_renderer=hooks.pdf_renderer))
        except (MailError, DocumentMailError) as exc:
            raise _Stop(f"Test zu {doc.number} nicht gesendet: {exc}") from None
        log_event(db_path, _AUDIT, _test_key(doc, settings), "test_sent",
                  f"TEST {doc.number} an {settings.test_address}, nicht zugestellt")
        result.did(f"TEST {doc.number} an {settings.test_address} gesendet.")
        return
    if invoicing.get_document(db_path, doc.id).sent_at is not None:
        result.messages.append(f"{doc.number}: inzwischen von Hand zugestellt.")
        return
    automation.next_sequence(db_path, runtime.paths.state, get_community_key(db_path))
    try:
        sent = send_document_email(db_path, smtp, doc.id, "document", page_html=hooks.page_html,
                                   pdf_renderer=hooks.pdf_renderer, transport=hooks.transport)
    except DocumentMailError as exc:
        raise _Stop(("Ergebnis unklar: " if exc.uncertain else "Nicht gesendet: ") + str(exc)) from None
    log_event(db_path, _AUDIT, f"document:{doc.id}", "email_sent", f"{sent.title} an {sent.to}")
    result.did(f"{sent.title} an {sent.to} gesendet.")


_STEP_FUNCTIONS = {STEP_BILLING: _step_billing, STEP_INVOICES: _step_invoices, STEP_EMAIL: _step_email}


def _warning(db_path: Path, reason: str) -> str:
    return f"Automatik von {_leg_name(db_path)} angehalten: {reason}"


def _stopped(db_path: Path, reason: str) -> None:
    from shareomat.web.state import get_state

    automation.stop(db_path, reason)
    log_event(db_path, _AUDIT, "", "stopped", reason[:500])
    get_state().add_warning(_warning(db_path, reason))
    logger.error("Automation of %s stopped: %s", get_community_key(db_path), reason)


def _leg_name(db_path: Path) -> str:
    name = next((leg["name"] for leg in list_legs(db_path) if leg["key"] == get_community_key(db_path)), "")
    return " ".join(name.split()) or "dieser LEG"


def _send_notice(db_path: Path, hooks: Hooks, address: str, subject: str, text: str) -> str:
    """"" when the server took the e-mail, else why not. Only to the operator's own address."""
    smtp = hooks.smtp()
    problems = smtp_problems(smtp)
    if problems:
        return problems[0]
    try:
        hooks.transport(smtp, OutgoingMail(to=address, subject=subject, body=text, attachments=()))
    except MailError as exc:
        return str(exc)
    except Exception as exc:
        logger.exception("The notice about the stopped automation could not be sent")
        return type(exc).__name__
    return ""


def _notify_if_stopped(db_path: Path, settings: AutomationSettings, hooks: Hooks) -> None:
    """Tell the operator once per stop; a notice that fails is recorded and never repeated."""
    reason = settings.stopped
    if not reason or reason == automation.STOPPED_BY_HAND or not settings.any_on:
        return
    if not settings.notify or not settings.notify_address or settings.notified == reason:
        return
    automation.mark_notified(db_path, reason)            # first: a crash must never repeat the e-mail every minute
    failed = _send_notice(
        db_path, hooks, settings.notify_address, f"Shareomat: Automatik von {_leg_name(db_path)} angehalten",
        f"Die Automatik hat sich angehalten:\n\n{reason}\n\nSolange führt sie nichts aus. Weiter geht es in Shareomat "
        "unter Abrechnung → Automatik.\n")
    log_event(db_path, _AUDIT, "", "notify_failed" if failed else "notified",
              f"Meldung an {settings.notify_address} {'nicht gesendet: ' + failed if failed else 'gesendet'}")


def _leg_row_id(db_path: Path) -> int:
    from shareomat.database.community import current_community_row_id
    with connect(db_path) as conn:
        return current_community_row_id(conn)


def _run_step(db_path: Path, runtime, step: str, hooks: Hooks, now: datetime, *, dry: bool, forced: bool) -> StepResult:
    """One step of the current LEG, with every reason to stand still checked first."""
    settings = get_automation(db_path)
    if dry and settings.first_day is None:          # before the first switch is on: the month it would start with
        settings = replace(settings, from_month=last_closed_month(_local_today(now)).strftime("%Y-%m"))
    if settings.stopped:
        return StepResult(step, STATE_STOPPED, [settings.stopped], now, dry)
    if settings.installation:
        problem = automation.binding_problem(db_path, runtime.paths.state, get_community_key(db_path))
        if problem:
            if not dry:
                _stopped(db_path, problem)
            return StepResult(step, STATE_STOPPED, [problem], now, dry)
    try:
        result = _STEP_FUNCTIONS[step](db_path, runtime, settings, hooks, now, dry=dry, forced=forced)
    except _Stop as exc:
        if not get_automation(db_path).stopped:
            _stopped(db_path, str(exc))
        result = StepResult(step, STATE_STOPPED, [str(exc)], now, dry)
    except sqlite3.OperationalError as exc:
        # Busy for a moment (an import, a backup): nothing is lost, the next pass tries again.
        if (getattr(exc, "sqlite_errorcode", 0) & 0xff) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            logger.exception("Automation step %s failed", step)
            if not dry:
                _stopped(db_path, "Die Datenbank meldet einen Fehler. Details stehen im Protokoll.")
            return StepResult(step, STATE_STOPPED, ["Die Datenbank meldet einen Fehler."], now, dry)
        result = StepResult(step, STATE_WAITING, ["Die Datenbank war gerade belegt."], now, dry)
    except Exception as exc:
        logger.exception("Automation step %s failed", step)
        reason = f"Unerwarteter Fehler im Schritt «{step}» ({type(exc).__name__}). Details stehen im Protokoll."
        if not dry:
            _stopped(db_path, reason)
        result = StepResult(step, STATE_STOPPED, [reason], now, dry)
    result.at = now
    return result


# ── Public functions ─────────────────────────────────────────────────────────


def default_hooks(db_path: Path, runtime) -> Hooks:
    """The real documents, PDFs and mailbox of the current LEG."""
    from shareomat.database.smtp_profiles import sender_for_current_leg
    from shareomat.web.pages.invoices import _pdf_page, automation_test_page, render_document

    return Hooks(render=render_document, page_html=_pdf_page, test_page_html=automation_test_page,
                 smtp=lambda: sender_for_current_leg(db_path, runtime).config)


def status(db_path: Path) -> dict[str, StepResult]:
    """The last result per step of the current LEG since the start of Shareomat."""
    return dict(_status.get((str(db_path), _leg_row_id(db_path)), {}))


def probe(db_path: Path, runtime, step: str, *, hooks: Hooks | None = None, now: datetime | None = None) -> StepResult:
    """What the step would do now. Changes nothing, sends nothing, stops nothing."""
    return _run_step(db_path, runtime, step, hooks or default_hooks(db_path, runtime),
                     now or datetime.now(timezone.utc), dry=True, forced=True)


def run_now(db_path: Path, runtime, step: str, *, hooks: Hooks | None = None, now: datetime | None = None) -> StepResult:
    """Carry out one step once, on request, also when its switch is off (the e-mail step needs test or real)."""
    if step not in STEPS:
        raise ValueError(step)
    if not _run_lock.acquire(blocking=False):
        raise AutomationBusy("Die Automatik arbeitet gerade. Bitte gleich noch einmal versuchen.")
    try:
        result = _run_step(db_path, runtime, step, hooks or default_hooks(db_path, runtime),
                           now or datetime.now(timezone.utc), dry=False, forced=True)
        _status.setdefault((str(db_path), _leg_row_id(db_path)), {})[step] = result
        return result
    finally:
        _run_lock.release()


def run_all(db_path: Path, runtime, *, hooks: Hooks | None = None, now: datetime | None = None) -> None:
    """Every switched-on step of every LEG once; a problem in one LEG never affects another."""
    from shareomat.web.state import get_state

    moment = now or datetime.now(timezone.utc)
    if not _run_lock.acquire(blocking=False):
        return
    try:
        with background_actor("automation"):
            for leg in list_legs(db_path):
                try:
                    with use_leg(leg["id"]):
                        settings = get_automation(db_path)
                        if settings.any_on and settings.stopped and settings.stopped != automation.STOPPED_BY_HAND:
                            get_state().add_warning(_warning(db_path, settings.stopped))   # also after a restart
                        for step in STEPS:
                            if settings.is_on(step):
                                result = _run_step(db_path, runtime, step, hooks or default_hooks(db_path, runtime),
                                                   moment, dry=False, forced=False)
                                _remember_status(db_path, leg["id"], result)
                        _notify_if_stopped(db_path, get_automation(db_path),
                                           hooks or default_hooks(db_path, runtime))
                except Exception:
                    logger.exception("Automation of %s failed; the other LEGs go on", leg["key"])
    finally:
        _run_lock.release()


def _remember_status(db_path: Path, leg_id: int, result: StepResult) -> None:
    """Keep the last result that says something; "nothing to do" never hides what was done before."""
    known = _status.setdefault((str(db_path), leg_id), {})
    if result.state != STATE_NOTHING or known.get(result.step) is None or known[result.step].state != STATE_DONE:
        known[result.step] = result


def send_test_notice(db_path: Path, runtime, address: str, *, hooks: Hooks | None = None) -> str:
    """Try the notice to the operator; "" when the server took it."""
    return _send_notice(db_path, hooks or default_hooks(db_path, runtime), address,
                        f"[TEST] Shareomat: Automatik von {_leg_name(db_path)}",
                        "Das ist ein Test. So eine E-Mail kommt, wenn sich die Automatik wegen eines Problems anhält.\n")


def resume(db_path: Path, runtime) -> None:
    """Go on after a stop, confirmed by the operator."""
    from shareomat.web.state import get_state

    reason = get_automation(db_path).stopped
    get_state().discard_warning(_warning(db_path, reason))
    automation.resume(db_path, runtime.paths.state, get_community_key(db_path))
    _status.pop((str(db_path), _leg_row_id(db_path)), None)
