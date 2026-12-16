# -*- coding: utf-8 -*-
"""
File: shareomat/web/pages/automation.py

Purpose:
    "Automatik" of one LEG (ADR-0031): an independent switch per step, what
    each step does right now, a dry run, "run now", stop and resume.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Routes (relative to /automation, of the current LEG):
        GET  /?probe=<step>      the page, with the dry run of one step
        POST /month              the first month the automation may touch (from_month)
        POST /billing, /invoices switch a step (on=1|0)
        POST /email              off | test | real, test address, waiting time ("real": the password every time)
        POST /run/<step>         carry out one step once, now
        POST /test-again         send every test e-mail once more
        POST /notify             e-mail to the operator when it stopped (on=1|0, notify_address)
        POST /notify-test        try that e-mail
        POST /stop               stand still (no password: it must be quick)
        POST /resume             go on (the password every time)
    Needs automation.manage (stop: billing.approve). Everything is audited.
    Control page: the switches that live elsewhere (fetching the metering data, automatic backup) are shown here
    in the order of the work. Their forms post to their own pages with their own rights and come back here
    (return_to=automation); nothing is stored twice.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from shareomat.automation_job import (
    STATE_DONE,
    STATE_STOPPED,
    STATE_WAITING,
    AutomationBusy,
    probe,
    resume,
    run_now,
    send_test_notice,
    status,
)
from shareomat.database import automation
from shareomat.database.audit import list_events, log_event
from shareomat.database.automation import (
    EMAIL_OFF,
    EMAIL_REAL,
    EMAIL_TEST,
    STEP_BILLING,
    STEP_EMAIL,
    STEP_INVOICES,
    STEPS,
    AutomationError,
    get_automation,
)
from shareomat.database.auto_backup import get_auto_backup, last_run
from shareomat.database.billing import _TZ
from shareomat.database.community import get_community_key
from shareomat.security.context import current_principal
from shareomat.web.rendering import FormError, RequestContext, render_page
from shareomat.web.state import get_state

STEP_LABELS = {
    STEP_BILLING: "Abrechnung automatisch erstellen",
    STEP_INVOICES: "Rechnungen automatisch erstellen",
    STEP_EMAIL: "Rechnungen automatisch per E-Mail versenden",
}
STEP_TEXT = {
    STEP_BILLING: "Legt einen Entwurf an, sobald der Monatsversand (E31) des Netzbetreibers da ist, die Einzelwerte "
                  "(E66) vollständig sind und die Summen stimmen. Prüfen und freigeben tun Sie.",
    STEP_INVOICES: "Erstellt Rechnungen und Gutschriften, nachdem Sie eine Abrechnung freigegeben haben. Nie für eine "
                   "Abrechnung, die mit Begründung freigegeben wurde oder schon Belege hat.",
    STEP_EMAIL: "Versendet erstellte Rechnungen und Gutschriften. Keine Mahnungen, keine Stornobelege.",
}
EMAIL_LABELS = {EMAIL_OFF: "aus", EMAIL_TEST: "Test: alles an die Testadresse", EMAIL_REAL: "echt: an die Teilnehmer"}
STATE_LABELS = {STATE_DONE: "ausgeführt", STATE_WAITING: "wartet", STATE_STOPPED: "angehalten"}


_NOTICE_TESTS_PER_HOUR = 10


# ── Private helpers ──────────────────────────────────────────────────────────


def _swisseldex() -> dict | None:
    """The fetching of the metering data of this LEG, for the first switch; None: no account set up."""
    from shareomat.web.pages.external_data import SWISSELDEX_SYNC_INTERVALS_HOURS, _local_time

    receiver = get_state().swisseldex
    if receiver is None:
        return None
    view = receiver.snapshot()
    return {"on": view["auto_sync"], "interval": view["interval_hours"], "choices": SWISSELDEX_SYNC_INTERVALS_HOURS,
            "last": _local_time(view["last_sync_success_at"]), "usable": view["configured"] and not view["state_error"]}


def _notify(ctx: RequestContext) -> None:
    on = ctx.form.get("on") == "1"
    automation.set_notify(ctx.db_path, on, ctx.form.get("notify_address", ""))
    _audit(ctx, "switched", f"Meldung bei Problemen: {'ein' if on else 'aus'}")
    get_state().set_flash(f"Meldung bei Problemen: {'eingeschaltet' if on else 'ausgeschaltet'}.", ok=True)


def _notify_test(ctx: RequestContext) -> None:
    _state_dir(ctx)
    address = get_automation(ctx.db_path).notify_address
    if not address:
        raise FormError("Zuerst die Adresse für die Meldung speichern.")
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    recent = [e for e in list_events(ctx.db_path, entity="automation", limit=500)
              if e.action == "notify_test" and e.occurred_at >= since]
    if len(recent) >= _NOTICE_TESTS_PER_HOUR:
        raise FormError(f"Höchstens {_NOTICE_TESTS_PER_HOUR} Testmeldungen pro Stunde.")
    _audit(ctx, "notify_test", f"Testmeldung an {address}")
    failed = send_test_notice(ctx.db_path, ctx.runtime, address)
    if failed:
        raise FormError(f"Testmeldung nicht gesendet: {failed}")
    get_state().set_flash(f"Testmeldung an {address} gesendet.", ok=True)


def _today():
    return datetime.now(timezone.utc).astimezone(_TZ).date()


def _may_system() -> bool:
    from shareomat.security.permissions import has_permission
    return has_permission(current_principal(), "system.configure", None)


def _require_password(ctx: RequestContext, what: str) -> None:
    from shareomat.database.auth import verify_user_password

    principal = current_principal()
    if principal is None or not verify_user_password(ctx.db_path, principal.user_id,
                                                     ctx.form.get("confirm_password", "")):
        raise FormError(f"Um {what}, bitte Ihr Shareomat-Passwort eingeben.")


def _state_dir(ctx: RequestContext):
    if ctx.runtime is None:
        raise FormError("Keine Laufzeitkonfiguration.")
    return ctx.runtime.paths.state


def _audit(ctx: RequestContext, action: str, detail: str) -> None:
    log_event(ctx.db_path, "automation", "", action, detail)


def _switch(ctx: RequestContext, step: str) -> None:
    on = ctx.form.get("on") == "1"
    automation.switch(ctx.db_path, _state_dir(ctx), get_community_key(ctx.db_path), step, on, today=_today())
    _audit(ctx, "switched", f"{STEP_LABELS[step]}: {'ein' if on else 'aus'}")
    get_state().set_flash(f"{STEP_LABELS[step]}: {'eingeschaltet' if on else 'ausgeschaltet'}.", ok=True)


def _email(ctx: RequestContext) -> None:
    mode = ctx.form.get("mode", "")
    hours = ctx.form.get("wait_hours", "")
    if not (hours.isascii() and hours.isdigit()):
        raise FormError("Die Wartezeit bitte in ganzen Stunden angeben.")
    if mode == EMAIL_REAL:
        _require_password(ctx, "echte E-Mails an die Teilnehmer einzuschalten")
    automation.set_email(ctx.db_path, _state_dir(ctx), get_community_key(ctx.db_path), mode,
                         test_address=ctx.form.get("test_address", ""), wait_hours=int(hours), today=_today())
    _audit(ctx, "switched", f"{STEP_LABELS[STEP_EMAIL]}: {EMAIL_LABELS[mode]}, Wartezeit {int(hours)} h")
    get_state().set_flash(f"E-Mail-Schritt: {EMAIL_LABELS[mode]}.", ok=True)


def _run(ctx: RequestContext, step: str) -> None:
    if step not in STEPS:
        raise FormError("Unbekannter Schritt.")
    _state_dir(ctx)
    if not get_automation(ctx.db_path).installation:
        automation.prepare(ctx.db_path, _state_dir(ctx), get_community_key(ctx.db_path), today=_today())
    if step == STEP_EMAIL and get_automation(ctx.db_path).email == EMAIL_REAL:
        _require_password(ctx, "jetzt echte E-Mails zu senden")
    try:
        result = run_now(ctx.db_path, ctx.runtime, step)
    except AutomationBusy as exc:
        raise FormError(str(exc))
    _audit(ctx, "run_now", f"{STEP_LABELS[step]}: {STATE_LABELS.get(result.state, 'nichts zu tun')}")
    get_state().set_flash(f"{STEP_LABELS[step]}: " + " ".join(result.messages), ok=result.state != STATE_STOPPED)


# ── Public functions ─────────────────────────────────────────────────────────


def handle_get(ctx: RequestContext) -> str:
    settings = get_automation(ctx.db_path)
    step = ctx.query.get("probe", "")
    tried = None
    if step in STEPS and ctx.runtime is not None:
        tried = probe(ctx.db_path, ctx.runtime, step)
    return render_page(
        "automation/edit.html", ctx, "automation", settings=settings, steps=STEPS, step_labels=STEP_LABELS,
        step_text=STEP_TEXT, email_labels=EMAIL_LABELS, state_labels=STATE_LABELS, results=status(ctx.db_path),
        tried=tried, swisseldex=_swisseldex(), backup=get_auto_backup(ctx.db_path), backup_last=last_run(ctx.db_path),
        leg_key=get_community_key(ctx.db_path) or "", may_system=_may_system(), default_month=settings.from_month or automation.last_closed_month(_today()).strftime("%Y-%m"),
        events=list_events(ctx.db_path, entity="automation", limit=30), tz=_TZ)


def handle_post(ctx: RequestContext) -> str | None:
    segments = ctx.segments
    try:
        if segments == ["month"]:
            automation.set_from_month(ctx.db_path, ctx.form.get("from_month", ""), today=_today())
            _audit(ctx, "switched", f"ab Monat {ctx.form.get('from_month')}")
            get_state().set_flash("Erster Monat gespeichert.", ok=True)
        elif segments in (["billing"], ["invoices"]):
            _switch(ctx, segments[0])
        elif segments == ["email"]:
            _email(ctx)
        elif len(segments) == 2 and segments[0] == "run":
            _run(ctx, segments[1])
        elif segments == ["test-again"]:
            automation.new_test_round(ctx.db_path)
            _audit(ctx, "switched", "Test-E-Mails werden noch einmal gesendet")
            get_state().set_flash("Die Test-E-Mails gehen beim nächsten Durchgang noch einmal hinaus.", ok=True)
        elif segments == ["notify"]:
            _notify(ctx)
        elif segments == ["notify-test"]:
            _notify_test(ctx)
        elif segments == ["stop"]:
            automation.stop(ctx.db_path, automation.STOPPED_BY_HAND)
            _audit(ctx, "stopped", automation.STOPPED_BY_HAND)
            get_state().set_flash("Automatik angehalten.", ok=True)
        elif segments == ["resume"]:
            _require_password(ctx, "die Automatik weiterlaufen zu lassen")
            _state_dir(ctx)
            reason = get_automation(ctx.db_path).stopped
            resume(ctx.db_path, ctx.runtime)
            _audit(ctx, "resumed", f"nach: {reason}")
            get_state().set_flash("Die Automatik läuft weiter.", ok=True)
        else:
            raise FormError("Unbekannte Aktion.")
    except AutomationError as exc:
        raise FormError(str(exc))
    return None
