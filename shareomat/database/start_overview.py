# -*- coding: utf-8 -*-
"""
File: shareomat/database/start_overview.py

Purpose:
    The start page ("Start → Übersicht") as a status page (ADR-0032): what the
    operator has to do, what waits for others, the state of four areas, the
    monthly closing as seven steps, dates and the system in one line. The
    energy of the community follows once the daily values are stored
    (ADR-0032).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * Read-only. Every statement comes from a function the rest of Shareomat
      already uses: the checklist (build_checklist), the monthly closing
      (month_overview), the grid operator's monthly dispatch (month_confirmed) and
      the completeness of "Summen & Auswertung" (period_sums). Nothing is computed a
      second way here, so the start page can never disagree with those pages.
    * State words only say what is true: "Noch nichts versendet" is not
      "nichts offen", "Daten bis 05.12." is not "vollständig".
    * Things outside the database (Swisseldex receiver, Emsomat channel,
      mailbox) are passed in by the web layer as plain values.
    * The monthly dispatch (E31) confirms a month as plausibilised. The grid
      operator sends it on the 3rd working day of the following month;
      holidays are not counted, so the page calls it "ungefähr".
    * After the 5th working day (latest date of VSE SDAT-CH process 1.12),
      with daily deliveries up to the month end, it is no longer waited for:
      "Monatsdaten (fehlen)", the month is computed and released with a
      reason (ADR-0034, ADR-0040).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from shareomat.database.auto_backup import get_auto_backup, last_run
from shareomat.database.automation import STEPS as AUTOMATION_STEPS
from shareomat.database.automation import get_automation, last_closed_month
from shareomat.database.billing import list_billing_runs, month_confirmed
from shareomat.database.community import get_community
from shareomat.database.contract_versions import list_contract_versions
from shareomat.database.invoicing import list_documents, month_overview, period_label
from shareomat.database.memberships import list_memberships
from shareomat.database.participant_checklist import CHECK, OPEN, WAITING, build_checklist
from shareomat.database.participants import list_participants
from shareomat.database.sdat_analysis import DayValuesNotReady, data_until, period_sums
from shareomat.leg_const import BILLING_STATUS_RELEASED, CONTRACT_STATUS_PUBLISHED
from shareomat.models.invoicing import DOC_STATUS_CANCELLED

_TZ = ZoneInfo("Europe/Zurich")
_MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
           "November", "Dezember")
_SHORT_MONTHS = ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")
_WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
_DATES_SHOWN = 6
_NAMES_SHOWN = 4

# States of tasks, areas, steps and system lines; the template maps them to colour + symbol + word.
ERROR, TODO, WAIT, OK, IDLE = "error", "todo", "wait", "ok", "idle"
SKIP = "skip"               # a step that did not happen and is not waited for (monthly dispatch missing, ADR-0034)
RUN = "run"                 # Shareomat itself is working on the step (the day table is being built)


@dataclass
class Link:
    label: str
    route: str
    suffix: str = ""
    query: str = ""


@dataclass
class Item:
    """One task ("Deine nächsten Schritte") or one point that waits for others."""

    state: str                  # ERROR | TODO | WAIT
    title: str
    text: str = ""
    why: str = ""
    meta: str = ""
    icon: str = "alert"
    progress: tuple[int, int] | None = None     # (done, total)
    link: Link | None = None


@dataclass
class Area:
    name: str
    icon: str
    state: str
    value: str
    text: str = ""
    flag: str = ""
    link: Link | None = None


@dataclass
class Step:
    title: str
    state: str                  # "done" | TODO | WAIT | IDLE | SKIP | RUN


@dataclass
class Closing:
    label: str
    steps: list[Step]
    state: str                  # OK (closed) | TODO | WAIT
    status: str                 # the pill: "Abgeschlossen", "Du bist dran", "Wartet auf den Netzbetreiber" …
    meta: str = ""
    hint: str = ""
    next_action: Link | None = None
    period: tuple[date, date] | None = None     # first and last day

    @property
    def done(self) -> int:
        return sum(1 for s in self.steps if s.state == "done")


@dataclass
class DateItem:
    day: date
    title: str
    note: str                   # "fest" | "erwartet, ungefähr"

    @property
    def short_month(self) -> str:
        return _SHORT_MONTHS[self.day.month - 1]


@dataclass
class SystemLine:
    state: str                  # OK | IDLE | ERROR
    title: str
    text: str


@dataclass
class StartOverview:
    today: date
    leg_name: str
    tasks: list[Item]
    waiting: list[Item]
    areas: list[Area]
    closing: Closing | None
    next_month: tuple[str, str] | None      # (label, text)
    dates: list[DateItem]
    system: list[SystemLine]

    @property
    def system_ok(self) -> bool:
        return not any(line.state == ERROR for line in self.system)

    @property
    def verdict(self) -> tuple[str, str, str]:
        """(state, title, text) for the summary at the top."""
        errors = [t for t in self.tasks if t.state == ERROR]
        if errors:
            return ERROR, "Eine Störung braucht dich" if len(errors) == 1 else f"{len(errors)} Störungen brauchen dich", \
                "Bitte zuerst beheben, sonst bleibt etwas liegen."
        if self.tasks:
            title = "Eine Aufgabe ist offen" if len(self.tasks) == 1 else f"{len(self.tasks)} Aufgaben sind offen"
            return TODO, title, "Die Gemeinschaft läuft. Unten steht, was du tun kannst."
        if self.waiting:
            return OK, "Für dich ist nichts zu tun", "Einiges wartet auf andere, siehe unten."
        return OK, "Alles in Ordnung", "Für dich ist nichts zu tun."


# ── Private helpers ─────────────────────────────────────────────────────────


def _fmt(day: date | None) -> str:
    return day.strftime("%d.%m.%Y") if day else ""


def _short(day: date) -> str:
    return day.strftime("%d.%m.")


def _month_end(first: date) -> date:
    return date(first.year + first.month // 12, first.month % 12 + 1, 1) - timedelta(days=1)


def _month_name(first: date) -> str:
    return f"{_MONTHS[first.month - 1]} {first.year}"


def _working_day(first_of_month: date, number: int) -> date:
    """The `number`-th working day: Monday to Friday counted, holidays not (the page says "ungefähr")."""
    day, count = first_of_month, 0
    while True:
        if day.weekday() < 5:
            count += 1
            if count == number:
                return day
        day += timedelta(days=1)


def _names(labels: list[str]) -> str:
    shown = labels[:_NAMES_SHOWN]
    rest = len(labels) - len(shown)
    text = ", ".join(shown)
    return text + (f" und {rest} weitere" if rest > 0 else "")


def _monthly_missing(db_path: Path, month_first: date, today: date) -> bool:
    """No monthly dispatch although its latest date has passed and the daily deliveries reach the month end:
    the month can be billed with them, released with a reason (ADR-0034). It is not waited for any longer."""
    until = data_until(db_path)
    return (until is not None and until >= _month_end(month_first)
            and dispatch_latest(month_first) < today)


def _daily_step(sums, processing: bool, month_settled: bool) -> Step:
    """Tagesdaten: done only when no quarter hour is missing. Gaps are waited for until the monthly dispatch
    came or is no longer expected (ADR-0034); then they are only named in the hint and need the release reason."""
    if processing:
        return Step("Tagesdaten", RUN)
    check = sums.total_check
    if check.expected > 0 and check.missing == 0:
        return Step("Tagesdaten", "done")
    return Step("Tagesdaten (Lücken)", SKIP) if month_settled and check.expected > 0 else Step("Tagesdaten", WAIT)


def _monthly_step(monthly: bool, missing: bool) -> Step:
    if monthly:
        return Step("Monatsdaten", "done")
    return Step("Monatsdaten (fehlen)", SKIP) if missing else Step("Monatsdaten", WAIT)


def _gap_ranges(sums) -> list[str]:
    """Day ranges in which quarter hours are missing ("01.–06.11."), from period_sums' day rows."""
    ranges, start, previous = [], None, None
    for row in sums.rows:
        missing = row.incomplete_points > 0
        if missing and start is None:
            start = row.start
        if not missing and start is not None:
            ranges.append((start, previous))
            start = None
        previous = row.start
    if start is not None:
        ranges.append((start, previous))
    return [_short(a) if a == b else f"{a.strftime('%d.')}–{_short(b)}" if a.month == b.month
            else f"{_short(a)}–{_short(b)}" for a, b in ranges]


def _version_in_force(versions, today: date):
    current = [v for v in versions if v.status == CONTRACT_STATUS_PUBLISHED and v.valid_from and v.valid_from <= today
               and (v.valid_until is None or v.valid_until >= today)]
    return max(current, key=lambda v: v.valid_from) if current else None


def _checklist_items(checklist, labels: dict[str, str], today: date) -> tuple[list[Item], list[Item]]:
    """Tasks and waiting points from the participant checklist."""
    tasks, waiting = [], []
    for task in checklist.version_tasks:
        version = task.version
        names = _names([labels.get(a.participant_id, a.participant_id) for a in task.assignments])
        link = Link("Zustimmungen erfassen" if task.kind == "consent" else "Mitteilungen senden", "checklist",
                    query=f"?batch={task.kind}&v={version.id}#sammel")
        if task.kind == "consent":
            total = task.total or len(task.assignments)
            sent = [a for a in task.assignments if a.notified_at]
            text = f"Fehlt von: {names}."
            if sent:
                text += f" Mitteilung versendet am {_short(max(a.notified_at for a in sent))}."
            tasks.append(Item(TODO, f"Zustimmungen zu Vertrag Version {version.version} erfassen", text,
                              f"Version {version.version} gilt ab {_short(version.valid_from)} nur mit Zustimmung "
                              "aller. Ohne sie lässt sich ab dann nicht abrechnen.",
                              progress=(total - len(task.assignments), total), link=link))
        else:
            tasks.append(Item(TODO, f"Mitteilung zu Vertrag Version {version.version} senden",
                              f"An: {names}.", "Wer die neue Version nicht selbst unterschrieben hat, bekommt sie "
                              "mitgeteilt.", link=link))
    open_rows = [r for r in checklist.rows if not r.departed and any(
        r.points[k].state in (OPEN, CHECK) for k in ("master", "meters", "contract", "vnb"))]
    if open_rows:
        details = [f"{r.participant.label} ({r.open_items[0]})" for r in open_rows if r.open_items]
        tasks.append(Item(TODO, "Teilnehmer mit offenen Punkten" if len(open_rows) > 1 else
                          "Ein Teilnehmer hat offene Punkte", _names(details) + ".",
                          link=Link("Zur Checkliste", "checklist", query="?f=open")))
    for label, point in checklist.community_points:
        if point.state in (OPEN, CHECK):
            tasks.append(Item(TODO, label, point.text, link=Link("Zur Checkliste", "checklist")))
    for row in checklist.rows:
        if row.departed:
            continue
        vnb = row.points["vnb"]
        if vnb.state == WAITING:
            waiting.append(Item(WAIT, f"Bestätigung des Netzbetreibers: {row.participant.label}", vnb.text,
                                "Du musst nichts tun, bis sie da ist.", icon="clock",
                                link=Link("Zum Teilnehmer", "checklist",
                                          query=f"?p={quote(row.participant.participant_id, safe='')}#detail")))
    return tasks, waiting


def _future_memberships(db_path: Path, labels: dict[str, str], today: date) -> tuple[list[Item], list[DateItem]]:
    waiting, dates = [], []
    for m in list_memberships(db_path):
        name = labels.get(m.participant_id, m.participant_id)
        start = m.effective_start_at or m.joined_at
        if start and start > today:
            waiting.append(Item(WAIT, f"Beitritt {name}", f"Ab {_fmt(start)}.",
                                f"Bis dann wird für {name} nichts abgerechnet. Teilt der Netzbetreiber vorher "
                                "LEG-Strom zu, meldet die Abrechnung das.", icon="userplus"))
            dates.append(DateItem(start, f"{name} tritt bei", "fest"))
        if m.left_at and m.left_at >= today:
            dates.append(DateItem(m.left_at, f"{name} tritt aus (letzter Tag)", "fest"))
    return waiting, dates


def _version_dates(versions, today: date) -> list[DateItem]:
    dates = []
    for v in versions:
        if v.status != CONTRACT_STATUS_PUBLISHED or v.valid_from is None:
            continue
        if v.valid_from > today:
            dates.append(DateItem(v.valid_from, f"Vertrag Version {v.version} gilt", "fest"))
        if v.valid_until and today <= v.valid_until <= today + timedelta(days=180):
            dates.append(DateItem(v.valid_until, f"Vertrag Version {v.version} endet (letzter Tag)", "fest"))
    return dates


def _run_steps(view: dict, monthly: bool, missing: bool) -> list[Step]:
    by_key = {s["key"]: s for s in view["steps"]}
    steps = [Step("Tagesdaten", "done"), _monthly_step(monthly, missing)]
    for key, title in (("billing", "Prüfen"), ("issue", "Belege freigeben"), ("send", "Versand"),
                       ("payments", "Zahlungen"), ("payouts", "Auszahlung")):
        state = by_key.get(key, {}).get("state", "idle")
        steps.append(Step(title, {"done": "done", "todo": TODO, "blocked": TODO, "waiting": WAIT}.get(state, IDLE)))
    # Only the first unfinished step is "current"; later waiting ones are simply not reached yet.
    current = next((i for i, s in enumerate(steps) if s.state not in ("done", SKIP)), None)
    for i, s in enumerate(steps):
        if current is not None and i > current and s.state == WAIT:
            s.state = IDLE
    return steps


def _stored_sums(db_path: Path, first: date, last: date):
    """period_sums of the closing month from the day table; None while it is still being built. The start
    page never unpacks the deliveries itself (ADR-0033): that takes minutes for a large LEG."""
    try:
        return period_sums(db_path, first, last + timedelta(days=1), from_deliveries_if_needed=False)
    except DayValuesNotReady:
        return None


def _closing(db_path: Path, today: date) -> tuple[Closing | None, Item | None, list[str]]:
    """The month to close: the latest billing run unless it is older and done; else the last calendar month."""
    last_month = last_closed_month(today)
    view = month_overview(db_path, today=today)
    run = view["run"]
    if run is not None and run.period_start and run.period_end and (
            run.period_start >= last_month or not view["closed"]):
        first, last = run.period_start, run.period_end
        monthly = month_confirmed(db_path, first)
        missing = not monthly and _monthly_missing(db_path, first.replace(day=1), today)
        steps = _run_steps(view, monthly, missing)
        label = view["label"]
        nxt = view["next"]
        next_action = Link(nxt["action"]["label"], nxt["action"]["route"], nxt["action"]["suffix"],
                           nxt["action"]["query"]) if nxt else None
        closed = view["closed"]
        released = run.status == "released"
        sums = None if released else _stored_sums(db_path, first, last)
        processing = not released and sums is None
    else:
        first, last = last_month, _month_end(last_month)
        monthly = month_confirmed(db_path, first)
        missing = not monthly and _monthly_missing(db_path, first, today)
        sums = _stored_sums(db_path, first, last)
        processing = sums is None
        steps = [_daily_step(sums, processing, monthly or missing), _monthly_step(monthly, missing),
                 Step("Prüfen", TODO if monthly or missing else IDLE)] + \
            [Step(t, IDLE) for t in ("Belege freigeben", "Versand", "Zahlungen", "Auszahlung")]
        if steps[0].state in (WAIT, RUN):
            steps[1].state = IDLE
        label = _month_name(first)
        next_action = _compute_link(first) if monthly or missing else None
        closed = False
        released = False
        has_data = data_until(db_path) is not None if processing else sums.has_data
        if not has_data and not monthly:
            return None, None, []
    current = next((s for s in steps if s.state not in ("done", SKIP)), None)
    if closed or current is None:
        state, status = OK, "Abgeschlossen"
    elif current.state == TODO:
        state, status = TODO, "Du bist dran"
    elif current.title == "Tagesdaten" and processing:
        state, status = WAIT, "Messdaten werden verarbeitet"
    elif current.title in ("Tagesdaten", "Monatsdaten"):
        state, status = WAIT, "Wartet auf den Netzbetreiber"
    elif current.title in ("Zahlungen", "Auszahlung"):
        state, status = WAIT, "Wartet auf Zahlungen"
    else:
        state, status = WAIT, "Läuft"
    gaps: list[str] = []
    hint = ""
    if processing:
        hint = ("Neue Messdaten werden verarbeitet. Ob Tage fehlen, steht hier, sobald das fertig ist "
                "(bei einer grossen LEG einige Minuten).")
    elif sums is not None and not released:
        gaps = _gap_ranges(sums)
        if gaps:
            hint = (f"Für {', '.join(gaps)} fehlen Messdaten des Netzbetreibers. "
                    + ("Beim Netzbetreiber melden, es fehlen noch Einzelwerte (E66). " if monthly else "")
                    + "Die Abrechnung zeigt das als Prüfpunkt; freigeben lässt sie sich dann nur mit Begründung, "
                      "diese Tage fallen für alle weg.")
    if missing and not released:
        missing_text = (f"Der Monatsversand (E31) des Netzbetreibers für {_month_name(first.replace(day=1))} ist nicht "
                        "gekommen, der Monat ist nicht als plausibilisiert bestätigt. Beim Netzbetreiber nachfragen. "
                        "Abrechnen geht auch mit den Tageslieferungen, freigeben dann nur mit Begründung.")
        hint = f"{hint} {missing_text}" if hint else missing_text
    closing = Closing(label=label, steps=steps, state=state, status=status, hint=hint, next_action=next_action,
                      period=(first, last))
    task = None
    if next_action is not None and not closed:
        task = Item(TODO, f"Abrechnung {label}: {next_action.label}",
                    "Der nächste Schritt im Monatsabschluss.", link=next_action)
    return closing, task, gaps


def _compute_link(first: date) -> Link:
    return Link("Abrechnung berechnen", "billing", "/new",
                f"?period_start={first.isoformat()}&period_end={_month_end(first).isoformat()}")


def _dispatch_item(month_first: date, today: date) -> Item:
    """Waiting for the grid operator's monthly dispatch (E31) of a month; after its day: it is late."""
    expected = dispatch_expected(month_first)
    if expected < today:
        text = f"Sollte seit dem {_short(expected)} da sein. Der Versand verzögert sich."
        latest = dispatch_latest(month_first)
        why = "Der Netzbetreiber hat den Monat noch nicht als plausibilisiert bestätigt. " + (
            f"Kommt der Monatsversand (E31) bis {_short(latest)} nicht, beim Netzbetreiber nachfragen."
            if today <= latest else "Bitte beim Netzbetreiber nachfragen.")
    else:
        text = f"Erwartet um den {_short(expected)}, den 3. Arbeitstag des Folgemonats."
        why = f"Du musst nichts tun. Danach kann {_month_name(month_first)} abgerechnet werden."
    return Item(WAIT, f"Monatsdaten {_month_name(month_first)}", text, why, meta="Netzbetreiber", icon="clock")


def _other_months(db_path: Path, closing: Closing | None, today: date) -> tuple[list[Item], list[Item]]:
    """(tasks, waiting) of months besides the closing one, so that none hides another (ADR-0040).

    Invoices run for 30 days, the next month is confirmed earlier: while an older month waits for its
    payments, the last calendar month can be computed or is waited for. And once the newer month is the
    closing one, what is left to do for the released ones before it (overdue invoices, payouts) stays a task.
    """
    if closing is None or closing.period is None:
        return [], []
    tasks, waiting = [], []
    closing_month = closing.period[0].replace(day=1)
    last_month = last_closed_month(today)
    until = data_until(db_path)
    if closing_month < last_month and until is not None and until >= last_month:
        if month_confirmed(db_path, last_month) or _monthly_missing(db_path, last_month, today):
            tasks.append(Item(TODO, f"Abrechnung {_month_name(last_month)}: Abrechnung berechnen",
                              f"Geht auch, solange {closing.label} noch nicht abgeschlossen ist.",
                              link=_compute_link(last_month)))
        else:
            waiting.append(_dispatch_item(last_month, today))
    documents: dict[int, list] = {}
    for document in list_documents(db_path):
        if document.status != DOC_STATUS_CANCELLED:
            documents.setdefault(document.billing_run_id, []).append(document)
    for run in reversed(list_billing_runs(db_path)):                      # oldest first
        if run.status != BILLING_STATUS_RELEASED or run.period_start >= closing.period[0]:
            continue
        own = documents.get(run.id, [])
        if own and all(d.sent_at and d.open_chf == 0 for d in own):       # settled: not worth a closer look
            continue
        view = month_overview(db_path, run_id=run.id, today=today)
        if view["next"]:
            action = view["next"]["action"]
            tasks.append(Item(TODO, f"Abrechnung {view['label']}: {action['label']}", view["next"]["detail"],
                              link=Link(action["label"], action["route"], action["suffix"], action["query"])))
    return tasks, waiting


def _closing_waiting(db_path: Path, closing: Closing | None, today: date) -> tuple[list[Item], list[DateItem]]:
    """The grid operator's monthly dispatch of the closing month and of the running month."""
    waiting, dates = [], []
    if closing is not None and closing.period is not None and closing.steps[1].state not in ("done", SKIP):
        first = closing.period[0].replace(day=1)
        waiting.append(_dispatch_item(first, today))
        expected = dispatch_expected(first)
        if expected >= today:
            dates.append(DateItem(expected, f"Monatsdaten {_MONTHS[first.month - 1]}", "erwartet, ungefähr"))
    # Later months than the closing one: the last calendar month (its dispatch may still be ahead while
    # an older month is being closed) and the running month.
    closing_month = closing.period[0].replace(day=1) if closing is not None and closing.period else None
    for month in (last_closed_month(today), today.replace(day=1)):
        if closing_month is not None and month <= closing_month:
            continue
        expected = dispatch_expected(month)
        if expected >= today:
            dates.append(DateItem(expected, f"Monatsdaten {_MONTHS[month.month - 1]}", "erwartet, ungefähr"))
    return waiting, dates


def _areas(checklist, closing: Closing | None, gaps: list[str], version, swisseldex: dict | None,
           db_path: Path, today: date) -> list[Area]:
    areas = []
    until = data_until(db_path)
    sync = ""
    if swisseldex is not None and swisseldex.get("configured"):
        sync = f"automatisch alle {swisseldex.get('interval_hours')} h" if swisseldex.get("auto_sync") \
            else "Abruf von Hand"
    if until is None:
        areas.append(Area("Messdaten", "database", IDLE, "Noch keine Daten", sync or "Noch nichts empfangen",
                          link=Link("", "meter_data")))
    else:
        old = (today - until).days > 3
        areas.append(Area("Messdaten", "database", WAIT if old else OK, f"Bis {_short(until)}",
                          f"Tagesdaten, {sync}" if sync else "Tagesdaten des Netzbetreibers",
                          flag=f"Lücke {', '.join(gaps)}" if gaps else "", link=Link("", "meter_data")))

    consent = sum(len(t.assignments) for t in checklist.version_tasks if t.kind == "consent")
    notices = sum(len(t.assignments) for t in checklist.version_tasks if t.kind == "notice")
    active = checklist.counts["all"] - checklist.counts["departed"]
    sub = (f"Vertrag Version {version.version} · " if version else "Kein Vertrag in Kraft · ") + \
        (f"{active} Teilnehmer" if active != 1 else "1 Teilnehmer")
    if consent:
        area = Area("Teilnehmer & Vertrag", "users", TODO,
                    f"{consent} Zustimmung{'en' if consent > 1 else ''} fehl{'en' if consent > 1 else 't'}", sub)
    elif notices:
        area = Area("Teilnehmer & Vertrag", "users", TODO, f"{notices} Mitteilung{'en' if notices > 1 else ''} offen", sub)
    elif checklist.counts["open"]:
        n = checklist.counts["open"]
        area = Area("Teilnehmer & Vertrag", "users", TODO, f"{n} mit offenen Punkten", sub)
    elif checklist.counts["waiting"]:
        area = Area("Teilnehmer & Vertrag", "users", WAIT, "Wartet auf den Netzbetreiber", sub)
    else:
        area = Area("Teilnehmer & Vertrag", "users", OK if version else TODO, "Alles erledigt" if version else
                    "Kein Vertrag in Kraft", sub)
    area.link = Link("", "checklist")
    areas.append(area)

    if closing is None:
        areas.append(Area("Abrechnung", "receipt", IDLE, "Noch nichts abzurechnen", "Es gibt noch keine Messdaten.",
                          link=Link("", "billing")))
    else:
        value = {OK: "Abgeschlossen", TODO: closing.next_action.label if closing.next_action else "Du bist dran"}.get(
            closing.state, closing.status)
        areas.append(Area("Abrechnung", "receipt", closing.state, value, closing.label, link=Link("", "billing")))
    areas.append(_payments_area(closing))
    return areas


def _payments_area(closing: Closing | None) -> Area:
    """From the steps of the closing month: nothing sent is not "nothing open" (grey, not green)."""
    def area(state, value, text):
        return Area("Zahlungen", "wallet", state, value, text, link=Link("", "invoices"))

    if closing is None or closing.steps[4].state != "done":
        return area(IDLE, "Noch nichts versendet", "Rechnungen folgen nach dem Monatsabschluss.")
    payments, payouts = closing.steps[5], closing.steps[6]
    if payments.state == TODO:
        return area(TODO, "Rechnungen überfällig", closing.label)
    if payouts.state == TODO:
        return area(TODO, "Auszahlung fällig", closing.label)
    if payments.state == "done" and payouts.state == "done":
        return area(OK, "Alles bezahlt", closing.label)
    return area(WAIT, "Rechnungen offen", closing.label)


def _local(moment: str | datetime | None) -> str:
    if not moment:
        return ""
    if isinstance(moment, str):
        try:
            moment = datetime.fromisoformat(moment)
        except ValueError:
            return ""
    if moment.tzinfo is None:
        return moment.strftime("%d.%m. %H:%M")
    return moment.astimezone(_TZ).strftime("%d.%m. %H:%M")


def _system(db_path: Path, swisseldex: dict | None, emsomat_online: bool | None,
            mail_ready: bool | None) -> tuple[list[SystemLine], list[Item]]:
    lines, tasks = [], []
    if swisseldex is None or not swisseldex.get("configured"):
        lines.append(SystemLine(IDLE, "Datenabruf Swisseldex", "nicht eingerichtet"))
    elif swisseldex.get("state_error"):
        lines.append(SystemLine(ERROR, "Datenabruf Swisseldex", "Fehler im Empfangsverzeichnis"))
        tasks.append(Item(ERROR, "Datenabruf Swisseldex gestört", str(swisseldex["state_error"]),
                          link=Link("Externe Daten öffnen", "external_data")))
    elif swisseldex.get("overdue_days"):
        days = swisseldex["overdue_days"]
        lines.append(SystemLine(ERROR, "Datenabruf Swisseldex", f"seit {days} Tagen kein erfolgreicher Abruf"))
        tasks.append(Item(ERROR, "Seit Tagen keine Messdaten abgeholt",
                          f"Der letzte erfolgreiche Abruf bei Swisseldex ist {days} Tage her.",
                          "Nach 30 Tagen löscht der Datahub die Lieferungen, auch ungelesene.",
                          link=Link("Externe Daten öffnen", "external_data")))
    else:
        last = _local(swisseldex.get("last_sync_success_at"))
        how = f"alle {swisseldex.get('interval_hours')} h" if swisseldex.get("auto_sync") else "von Hand"
        lines.append(SystemLine(OK, "Datenabruf Swisseldex", how + (f", zuletzt {last}" if last else "")))
    if emsomat_online is None:
        lines.append(SystemLine(IDLE, "Emsomat live", "nicht eingerichtet"))
    else:
        lines.append(SystemLine(OK if emsomat_online else IDLE, "Emsomat live",
                                "verbunden" if emsomat_online else "nicht verbunden"))
    if mail_ready is not None:
        lines.append(SystemLine(OK if mail_ready else IDLE, "E-Mail-Versand",
                                "eingerichtet" if mail_ready else "nicht eingerichtet"))
    backup = get_auto_backup(db_path)
    run = last_run(db_path)
    if not backup.enabled:
        lines.append(SystemLine(IDLE, "Sicherung", "automatische Sicherung aus"))
    elif run is not None and not run.ok:
        lines.append(SystemLine(ERROR, "Sicherung", f"fehlgeschlagen am {_local(run.at)}"))
        tasks.append(Item(ERROR, "Automatische Sicherung fehlgeschlagen", run.message,
                          link=Link("Automatik öffnen", "automation")))
    else:
        lines.append(SystemLine(OK, "Sicherung", f"automatisch, zuletzt {_local(run.at)}" if run else
                                f"automatisch täglich um {backup.hour:02d}:00, noch keine"))
    settings = get_automation(db_path)
    if settings.stopped:
        lines.append(SystemLine(ERROR, "Automatik", "angehalten"))
        tasks.append(Item(ERROR, "Automatik angehalten", settings.stopped,
                          "Sie läuft erst weiter, wenn du sie fortsetzt.", link=Link("Automatik öffnen", "automation")))
    else:
        on = sum(1 for step in AUTOMATION_STEPS if settings.is_on(step))
        lines.append(SystemLine(OK if on else IDLE, "Automatik",
                                f"{on} von {len(AUTOMATION_STEPS)} Schritten eingeschaltet" if on else "aus"))
    return lines, tasks


# ── Public functions ────────────────────────────────────────────────────────


def dispatch_expected(month_first: date) -> date:
    """The day the monthly dispatch (E31) of a month is expected: 3rd working day of the following month
    (set so by the grid operator, 16.12.2026; docs/sdat_leg_import.md 2.2)."""
    return _working_day(_month_end(month_first) + timedelta(days=1), 3)


def dispatch_latest(month_first: date) -> date:
    """The latest day for plausibilised values: 5th working day of the following month (VSE SDAT-CH 1.12)."""
    return _working_day(_month_end(month_first) + timedelta(days=1), 5)


def build_start_overview(db_path: Path, *, today: date | None = None, swisseldex: dict | None = None,
                         swisseldex_receiver=None, emsomat_online: bool | None = None,
                         mail_ready: bool | None = None) -> StartOverview:
    """Everything the start page shows. Nothing is written."""
    today = today or datetime.now(_TZ).date()
    community = get_community(db_path)
    labels = {p.participant_id: p.label for p in list_participants(db_path)}
    versions = list_contract_versions(db_path)
    checklist = build_checklist(db_path, today=today, swisseldex=swisseldex_receiver)

    tasks, waiting = _checklist_items(checklist, labels, today)
    joining, member_dates = _future_memberships(db_path, labels, today)
    closing, closing_task, gaps = _closing(db_path, today)
    delivery_waiting, delivery_dates = _closing_waiting(db_path, closing, today)
    month_tasks, month_waiting = _other_months(db_path, closing, today)
    system, system_tasks = _system(db_path, swisseldex, emsomat_online, mail_ready)
    version = _version_in_force(versions, today)

    all_tasks = system_tasks + ([closing_task] if closing_task else []) + month_tasks + tasks
    all_waiting = delivery_waiting + month_waiting + waiting + joining
    dates = sorted(delivery_dates + member_dates + _version_dates(versions, today), key=lambda d: d.day)
    dates = [d for d in dates if d.day >= today][:_DATES_SHOWN]

    this_month = today.replace(day=1)
    next_month = None
    if closing is None or closing.period is None or closing.period[0] < this_month:
        until = data_until(db_path)
        parts = [f"Vertrag Version {version.version}" if version else "kein Vertrag in Kraft"]
        if until and until >= this_month:
            parts.append(f"Daten bis {_short(until)}")
        following = _month_end(this_month) + timedelta(days=1)
        parts.append(f"abrechenbar ab {_MONTHS[following.month - 1]}")
        next_month = (_month_name(this_month), " · ".join(parts))

    return StartOverview(
        today=today, leg_name=community.name if community else "",
        tasks=all_tasks, waiting=all_waiting,
        areas=_areas(checklist, closing, gaps, version, swisseldex, db_path, today),
        closing=closing, next_month=next_month, dates=dates, system=system,
    )


def weekday_name(day: date) -> str:
    return _WEEKDAYS[day.weekday()]


def month_name(day: date) -> str:
    return _MONTHS[day.month - 1]
