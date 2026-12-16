# -*- coding: utf-8 -*-
"""
File: shareomat/database/billing_review.py

Purpose:
    The check table of a billing (ADR-0036): the check points of shareomat.database.billing grouped by
    cause into rows with a title, period, description, effect and measure; the reason of each row given
    before the release; the release reason built from them, one line per original check point; and the
    data completeness per day for the page.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Display and workflow only. Which point is hard, soft or a note, and every release rule, stay in
    billing.py (release_billing_run checks them again). A check point this module does not know gets a
    row of its own with its original text: nothing is dropped or weakened.

    The reasons before the release are audit events of the draft (entity billing_run, action
    review_reason), each bound to the draft's computed_at: a later draft that SQLite gives the same id
    never inherits them, and every change stays in the log. At the release they become the stored
    release reason (release_override_reason), point by point.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from shareomat.database.audit import list_events, record_event
from shareomat.database.sqlite import connect

HARD, SOFT, NOTE = "hard", "soft", "note"
_ACTION = "review_reason"
_MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
           "November", "Dezember")

KIND_MISSING, KIND_MONTHLY, KIND_E31_DIFF = "missing", "monthly", "e31_diff"
KIND_E31_MISSING, KIND_DOWNGRADE = "e31_missing", "downgrade"
# What only the grid operator can settle: values missing, not confirmed or contradicting its E31 (ADR-0040).
OPERATOR_KINDS = frozenset({KIND_MISSING, KIND_MONTHLY, KIND_E31_DIFF, KIND_E31_MISSING})

# Soft check points by cause: (key, title, patterns of billing.py's texts). Order = order of the rows.
_SOFT_KINDS = (
    (KIND_MISSING, "Fehlende Messdaten", (
        r"^Messpunkt \S+ \((?:Bezug|Einspeisung)\): \d+ von \d+ Viertelstunden ohne Messwert",
        r"^Nicht abgerechnet: \d+ Viertelstunde",
        r"^E31-Kontrolle: Für .+ fehlen die E66-Werte",
    )),
    # The second pattern: runs stored before 0.6.67 (ADR-0034).
    (KIND_MONTHLY, "Monatsversand (E31) fehlt", (r"^Datenquelle SDAT: Für \S+ liegt kein Monatsversand",
                                                r"^Datenquelle SDAT: Für \S+ liegt keine Monatslieferung")),
    (KIND_E31_DIFF, "E31-/E66-Abweichungen", (r"^E31-Kontrolle: An \d+ Tag",)),
    (KIND_E31_MISSING, "E31-Kontrolle nicht möglich", (
        r"^E31-Kontrolle: Für .+ fehlen die E31-Summen", r"^Keine E31-Summen")),
    # Only in runs stored before 0.6.67; since then the E31 decides.
    ("later_daily", "Spätere Tageslieferung weicht ab", (r"aus einer Tageslieferung, die nach der Monatslieferung",)),
    ("split", "Aufteilung LEG / Rest fehlt", (r"fehlt LEG- oder Restenergie",)),
    ("substitute", "Ersatzwerte des Netzbetreibers", (r"enthalten Ersatzwerte",)),
    (KIND_DOWNGRADE, "Vorläufige Werte nicht übernommen", (r"vorläufige Werte kamen nach",)),
    ("unconfirmed", "Beitritt nicht bestätigt", (r"^Beitritt vom Netzbetreiber noch nicht bestätigt",)),
    ("leg_start", "LEG-Start nicht erfasst", (r"LEG-Start ist unter",)),
)
# Examples in the empty reason field (operator, 13.12.2026: «sonst weiss der User gar nicht, was dort hinein soll»).
_HINTS = {
    "missing": "z. B. Für diese Tage hat der Netzbetreiber keine Werte geliefert; nachgefordert am …",
    "monthly": "z. B. Kein Monatsversand (E31) erhalten; Anfrage beim Netzbetreiber vom … noch unbeantwortet",
    "e31_diff": "z. B. Abweichung dem Netzbetreiber gemeldet am …; abgerechnet werden die Einzelwerte (E66)",
    "e31_missing": "z. B. Der Netzbetreiber hat für diese Tage keine E31-Summen geliefert",
}
_HARD_TITLES = (
    (r"keine Messwerte für .+ im ganzen Zeitraum", "Keine Messdaten"),
    (r"keine offiziellen E66-Daten", "Keine Messdaten des Netzbetreibers"),
    (r"^Unbekannte Messpunkte", "Unbekannte Messpunkte"),
    (r"^Mitgliedschaft von", "Mitgliedschaft prüfen"),
    (r"^Keine abrechenbaren LEG-Mengen", "Nichts abzurechnen"),
    (r"nur aus Tageslieferungen", "Werte nur aus Tageslieferungen"),
    (r"ist Total ≠ LEG-Energie \+ Restenergie", "Widersprüchliche Werte des Netzbetreibers"),
    (r"nur vorläufige, nicht plausibilisierte Werte", "Nur vorläufige Werte"),
    (r"^Kein gültiger LEG-Preis", "Kein LEG-Preis"),
    (r"^Speicher-Messpunkte", "Speicher nicht geprüft"),
    (r"^Tarif „.*“: Bezugspreis ≠", "LEG-Preis widersprüchlich"),
    (r"^Energie-Clearing stimmt nicht", "Energie-Clearing stimmt nicht"),
)


@dataclass
class ReviewRow:
    """One row of the check table: one cause with its original check points."""

    key: str
    severity: str                      # HARD | SOFT | NOTE
    title: str
    messages: list[str] = field(default_factory=list)
    period: str = ""
    description: str = ""
    effect: str = ""
    measure: str = ""
    reason: str = ""
    hint: str = ""                     # example in the empty reason field: what belongs there

    @property
    def done(self) -> bool:
        """A soft row is done with a reason; hard rows never are, notes need nothing."""
        return self.severity == NOTE or (self.severity == SOFT and bool(self.reason))


@dataclass
class Review:
    rows: list[ReviewRow]

    @property
    def soft_rows(self) -> list[ReviewRow]:
        return [r for r in self.rows if r.severity == SOFT]

    @property
    def hard_rows(self) -> list[ReviewRow]:
        return [r for r in self.rows if r.severity == HARD]

    @property
    def open_rows(self) -> list[ReviewRow]:
        return [r for r in self.soft_rows if not r.reason]

    @property
    def releasable(self) -> bool:
        """What the page shows; release_billing_run decides again on its own."""
        return not self.hard_rows and not self.open_rows


@dataclass
class Completeness:
    """Days of the period on which every eligible metering point was billed in every quarter hour."""

    days: int
    complete: int
    incomplete: list[date]

    @property
    def percent(self) -> int:
        return int(self.complete * 100 / self.days) if self.days else 0

    @property
    def incomplete_text(self) -> str:
        from shareomat.database.billing import _day_ranges   # the same day ranges as the check points

        return _day_ranges(self.incomplete)


# ── Private helpers ──────────────────────────────────────────────────────────


def _search(pattern: str, text: str, group: int = 1) -> str:
    match = re.search(pattern, text)
    return match.group(group) if match else ""


def _e66_amount(clause: str) -> str:
    """The amount in a «Nicht abgerechnet» point: "X kWh", "mindestens X kWh …" or "" (unknown)."""
    if "unbekannt, der Netzbetreiber" in clause:
        return ""
    return clause.removeprefix("zusammen ")


def _describe_missing(row: ReviewRow) -> None:
    """Each fact once (operator, 13.12.2026: «sind Infos doppelt»): period, what is missing, how much."""
    left = next((m for m in row.messages if m.startswith("Nicht abgerechnet")), "")
    e31 = next((m for m in row.messages if m.startswith("E31-Kontrolle")), "")
    meters = {_search(r"^Messpunkt (\S+) ", m) for m in row.messages if m.startswith("Messpunkt")}
    e31_days = _search(r"^E31-Kontrolle: Für (.+?) fehlen die E66-Werte", e31)
    period = _search(r"Netzbetreibers \((.*?)\), für alle Teilnehmer", left) or e31_days
    row.period = re.sub(r"\((\d+)\)", r"(\1 Viertelstunden)", period)
    if meters:
        row.description = (f"Der Netzbetreiber hat für diese Zeit bei {len(meters)} Messpunkt(en) keine Werte "
                           "geliefert. Die betroffenen Viertelstunden werden für alle Teilnehmer nicht abgerechnet.")
    else:
        row.description = ("Der Netzbetreiber hat für diese Tage keine Einzelwerte (E66) geliefert; sie werden "
                           "nicht abgerechnet.")
    # How much is left out, each source for its own days: E31 only covers the days without any E66 value.
    e66 = _e66_amount(_search(r"für alle Teilnehmer \((.*)\)\. Freigabe", left)) if left else ""
    whole = not left or period in (f"ganze Tage {e31_days}", f"ganzer Tag {e31_days}")
    by_e31 = _search(r"LEG-Energie \(Verbrauch ([\d.]+) kWh", e31)
    if e31 and whole:
        row.effect = (f"Menge: {by_e31} kWh LEG-Energie (laut E31)." if by_e31
                      else "Laut E31 gab es in dieser Zeit keine LEG-Energie.")
    elif e31:
        first = f"{by_e31} kWh LEG-Energie laut E31" if by_e31 else "laut E31 keine LEG-Energie"
        known = _search(r"([\d.]+) kWh", e66)        # its unknown quarter hours include the E31 days: not repeated
        rest = f"mindestens {known} kWh" if known else "unbekannt"
        row.effect = f"Menge: {first} für {e31_days}; übrige Viertelstunden laut Einzelwerten (E66) {rest}."
    elif e66:
        row.effect = f"Menge: {e66}."
    else:
        row.effect = "Menge unbekannt: keine Werte und keine E31-Summen des Netzbetreibers für diese Zeit."
    row.measure = ("Beim Netzbetreiber melden und die Einzelwerte (E66) nachfordern, oder Beitritt / bestätigten "
                   "LEG-Start prüfen.")


def _describe(row: ReviewRow) -> None:
    """Title, period, description, effect and measure of the main causes; other rows show their texts."""
    first = row.messages[0]
    if row.key == "missing":
        _describe_missing(row)
    elif row.key == "monthly":
        months = [_search(r"Für (\d{2}\.\d{4}) liegt", m) for m in row.messages]
        row.period = ", ".join(f"{_MONTHS[int(m[:2]) - 1]} {m[3:]}" for m in months if m)
        row.description = ("Der Netzbetreiber hat den Monat noch nicht mit dem Monatsversand (E31) als plausibilisiert "
                           "bestätigt.")
        row.effect = ("Abgerechnet wird mit den Tageslieferungen; sie können falsche Werte enthalten. Kommen später "
                      "andere Werte, meldet Shareomat das.")
        row.measure = "Den Monatsversand abwarten oder beim Netzbetreiber nachfragen."
    elif row.key == "e31_diff":
        days = _search(r"An (\d+) Tag", first)
        largest = _search(r"grösste Abweichung ([\d.]+) kWh", first)
        row.period = f"{days} betroffene Tage" if days != "1" else "1 betroffener Tag"
        row.description = ("Die Summe der Einzelwerte (E66) weicht an einzelnen Tagen von den LEG-Summen des "
                           "Netzbetreibers (E31) ab.")
        row.effect = f"Grösste Abweichung {largest} kWh. Abgerechnet werden die Einzelwerte (E66)."
        row.measure = "Beim Netzbetreiber melden: Es fehlen noch korrigierte Einzelwerte (E66)."
    elif row.key == "e31_missing":
        row.period = ", ".join(p for p in (_search(r"^E31-Kontrolle: Für (.+?) fehlen", m) for m in row.messages) if p)
        row.description = ("Für diese Zeit liegen keine LEG-Summen (E31) des Netzbetreibers vor; die Einzelwerte "
                           "lassen sich nicht gegenprüfen.")
        row.effect = "Kein Einfluss auf die Beträge."


def _stamp(run) -> str:
    return str(run.computed_at)


def _released_reasons(text: str) -> dict[str, str]:
    """Original check point -> its reason, from a reason stored since 0.6.62 ("N. point / Begründung: …").

    Further lines of a reason are indented like the «Begründung:» line (see release_reason).
    """
    pattern = r"^\d+\. (.*)\n   Begründung: (.*(?:\n   .*)*)$"
    return {m.group(1): m.group(2).replace("\n   ", "\n") for m in re.finditer(pattern, text, re.MULTILINE)}


# ── Public functions ─────────────────────────────────────────────────────────


def kind_of(message: str) -> str:
    """The cause of a soft check point (key in _SOFT_KINDS), "" for a hard or unknown one."""
    for key, _, patterns in _SOFT_KINDS:
        if any(re.search(p, message) for p in patterns):
            return key
    return ""


def kind_title(key: str) -> str:
    return next((title for k, title, _ in _SOFT_KINDS if k == key), "")


def build_review(hard: list[str], soft: list[str], notes: list[str], reasons: dict[str, str] | None = None) -> Review:
    """The check table from the check points of a computation or a stored run."""
    reasons = reasons or {}
    rows: list[ReviewRow] = []
    for number, message in enumerate(hard, start=1):
        title = next((t for p, t in _HARD_TITLES if re.search(p, message)), "Sperrender Fehler")
        rows.append(ReviewRow(key=f"hard:{number}", severity=HARD, title=title, messages=[message]))

    grouped: dict[str, ReviewRow] = {}
    unknown: list[ReviewRow] = []
    for message in soft:
        key = kind_of(message)
        if not key:
            unknown.append(ReviewRow(key=f"other:{len(unknown) + 1}", severity=SOFT, title="Prüfpunkt",
                                     messages=[message]))
            continue
        grouped.setdefault(key, ReviewRow(key=key, severity=SOFT, title=kind_title(key))).messages.append(message)
    for key, _, _ in _SOFT_KINDS:
        if key in grouped:
            _describe(grouped[key])
            rows.append(grouped[key])
    rows.extend(unknown)
    for row in rows:
        if row.severity == SOFT:
            row.reason = reasons.get(row.key, "")
            row.hint = _HINTS.get(row.key, "Warum wird trotzdem freigegeben?")

    rounding = [n for n in notes if "Rundung" in n]
    if rounding:
        rows.append(ReviewRow(key="note:rounding", severity=NOTE, title="Rundung des Netzbetreibers",
                              messages=rounding, description="Kleine Rundungsdifferenzen in den Werten des "
                              "Netzbetreibers. Abgerechnet werden seine Werte.", effect="Kein Einfluss auf die "
                              "Freigabe."))
    for number, note in enumerate((n for n in notes if "Rundung" not in n), start=1):
        rows.append(ReviewRow(key=f"note:{number}", severity=NOTE, title="Hinweis", messages=[note]))
    return Review(rows)


def saved_reasons(db_path: Path, run) -> dict[str, str]:
    """The reasons given so far for a draft, the newest per row (only those of this very computation)."""
    reasons: dict[str, str] = {}
    events = list_events(db_path, entity="billing_run", entity_id=run.id, limit=5000)
    for event in reversed(events):                       # oldest first, the newest wins
        if event.action != _ACTION:
            continue
        try:
            data = json.loads(event.detail)
        except ValueError:
            continue
        if data.get("run") == _stamp(run) and data.get("key"):
            reasons[data["key"]] = data.get("reason", "")
    return {key: text for key, text in reasons.items() if text}


def review_for_run(db_path: Path, run) -> Review:
    """The check table of a stored run: reasons given so far (draft) or the stored ones (released)."""
    hard = list(run.hard_issues)
    soft = [i for i in run.quality_issues if i not in hard]
    if run.status == "draft":
        return build_review(hard, soft, run.notes, saved_reasons(db_path, run))
    review = build_review(hard, soft, run.notes)
    stored = _released_reasons(run.release_override_reason or "")
    for row in review.soft_rows:
        row.reason = next((stored[m] for m in row.messages if m in stored), "")
    return review


def save_reasons(db_path: Path, run, reasons: dict[str, str]) -> list[str]:
    """Store changed reasons of a draft's rows in the audit log; returns the titles of the changed rows.

    An empty reason takes a given one back. Only rows that need a reason can get one.
    """
    from shareomat.database.billing import BillingWorkflowError

    if run.status != "draft":
        raise BillingWorkflowError("Begründungen lassen sich nur bei einem Entwurf erfassen oder ändern.")
    review = review_for_run(db_path, run)
    rows = {row.key: row for row in review.soft_rows}
    unknown = [key for key in reasons if key not in rows]
    if unknown:
        raise BillingWorkflowError("Dieser Prüfpunkt braucht keine Begründung oder gehört nicht zu diesem Entwurf.")
    changed = []
    with connect(db_path) as conn:
        with conn:
            for key, text in reasons.items():
                text = text.replace("\r\n", "\n").strip()     # a browser sends the lines of a textarea with CRLF
                if text == rows[key].reason:
                    continue
                detail = json.dumps({"run": _stamp(run), "key": key, "title": rows[key].title, "reason": text},
                                    ensure_ascii=False)
                record_event(conn, "billing_run", run.id, _ACTION, detail)
                changed.append(rows[key].title)
    return changed


def release_reason(run, review: Review) -> str:
    """The stored release reason: every original soft check point with the reason of its row, numbered.

    Raises BillingWorkflowError while a row has no reason (release_billing_run refuses hard issues itself).
    """
    from shareomat.database.billing import BillingWorkflowError

    if review.hard_rows:
        return ""
    if review.open_rows:
        titles = ", ".join(row.title for row in review.open_rows)
        raise BillingWorkflowError(f"Freigabe nicht möglich — {len(review.open_rows)} Prüfpunkt(e) ohne "
                                   f"Begründung: {titles}.")
    reason_of = {message: row.reason.replace("\n", "\n   ") for row in review.soft_rows for message in row.messages}
    soft = [i for i in run.quality_issues if i not in run.hard_issues]
    return "\n".join(f"{number}. {message}\n   Begründung: {reason_of[message]}"
                     for number, message in enumerate(soft, start=1))


def completeness(meter_days, period_start: date, period_end: date) -> Completeness:
    """Days on which every eligible metering point was billed in every quarter hour (from the day values)."""
    rows_by_day: dict[date, list] = {}
    for meter_day in meter_days:
        rows_by_day.setdefault(meter_day.day, []).append(meter_day)
    days = [period_start + timedelta(days=i) for i in range((period_end - period_start).days + 1)]
    counted = [day for day in days if day in rows_by_day]
    incomplete = [day for day in counted
                  if any(m.billed_slot_count < m.slot_count for m in rows_by_day[day])]
    return Completeness(days=len(counted), complete=len(counted) - len(incomplete), incomplete=incomplete)


def period_label(period_start: date, period_end: date) -> str:
    """«November 2026» for a whole month, else the dates."""
    whole_month = (period_start.day == 1 and period_start.year == period_end.year
                   and period_start.month == period_end.month
                   and (period_end + timedelta(days=1)).day == 1)
    if whole_month:
        return f"{_MONTHS[period_start.month - 1]} {period_start.year}"
    return f"{period_start.strftime('%d.%m.%Y')} – {period_end.strftime('%d.%m.%Y')}"
