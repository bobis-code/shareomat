# -*- coding: utf-8 -*-
"""
File: shareomat/core/export/data.py

Purpose:
    The rows of a data export (concept 12.7, E7, ADR-0029): results per
    participant and metering point, daily values and quarter hours of one
    LEG, either of a released billing (frozen) or of a free period.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * A released billing is never computed again (ADR-0001). Participant,
      metering point and daily values come from the frozen tables. The
      quarter hours are delivered values, read only from the files the run
      was computed with, so a later correction does not show up. Their sums
      must give the frozen daily values exactly; otherwise there is no export.
    * A free period uses the data as they are now and is marked "not_released".
    * Quarter hours are read in batches of metering points per month, never
      the whole period at once.
    * Everything works on the current LEG (shareomat.leg_context). Metering
      points of another LEG are never read.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable, Iterator

from shareomat.core.export.writers import Column, ExportError
from shareomat.database import billing
from shareomat.database.billing_eligibility import EligibilityResolver
from shareomat.database.meters import list_meters
from shareomat.leg_const import BILLING_STATUS_RELEASED
from shareomat.models.billing_workflow import BillingRunDetail, MeterDay

KIND_PARTICIPANTS = "participants"
KIND_METERS = "meters"
KIND_DAYS = "days"
KIND_QUARTERS = "quarters"
KINDS = (KIND_PARTICIPANTS, KIND_METERS, KIND_DAYS, KIND_QUARTERS)

STATUS_RELEASED = "released"
STATUS_CANCELLED = "cancelled"
STATUS_NOT_RELEASED = "not_released"

MAX_PERIOD_DAYS = 366
_BATCH_METERS = 25
_PARTS = ("total", "local", "residual")
_CHANNEL = {"consumption": "import", "production": "export"}


@dataclass(frozen=True)
class ExportRequest:
    """What one export contains. run_id None: the free period start..end."""

    kinds: tuple[str, ...]
    fmt: str
    start: date
    end: date
    run_id: int | None = None
    participants: frozenset[str] | None = None      # None: all
    meters: frozenset[str] | None = None            # None: all


@dataclass
class Table:
    """One file of the export; `rows` is consumed once."""

    name: str
    title: str
    columns: list[Column]
    rows: Iterable[tuple]


@dataclass
class ExportPlan:
    status: str
    start: date
    end: date
    tables: list[Table]
    source: dict = field(default_factory=dict)      # for the manifest
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class QuarterHour:
    """The delivered values of one metering point and direction in one quarter hour."""

    meter_id: str
    direction: str                     # "consumption" | "production"
    slot: datetime
    total: Decimal | None
    local: Decimal | None
    residual: Decimal | None
    quality: str
    files: tuple[str, ...]

    @property
    def complete(self) -> bool:
        """Usable by the billing: all three parts, and consistent (the same rule as billing)."""
        if self.total is None or self.local is None or self.residual is None:
            return False
        return abs(self.total - (self.local + self.residual)) <= billing.SDAT_RESOLUTION_KWH


_STATUS = Column("status", "Stand")

_PARTICIPANT_COLUMNS = [
    Column("participant", "Teilnehmer"), Column("label", "Name"),
    Column("leg_received_kwh", "LEG-Bezug kWh"), Column("grid_import_kwh", "Netzbezug kWh"),
    Column("leg_supplied_kwh", "LEG-Lieferung kWh"), Column("grid_export_kwh", "Netzeinspeisung kWh"),
    Column("leg_amount_chf_4dp", "LEG-Bezug CHF (4 Stellen)"), Column("credit_chf_4dp", "Gutschrift CHF (4 Stellen)"),
    Column("charge_chf", "Rechnung CHF"), Column("credit_chf", "Gutschrift CHF"), Column("net_chf", "Saldo CHF"),
    Column("contract_prices", "Vertragspreise"), _STATUS,
]
_PRICE_COLUMNS = [
    Column("contract_version", "Vertragsversion"), Column("valid_from", "Gültig ab"), Column("valid_until", "Gültig bis"),
    Column("rate_mode", "Tarifart"), Column("leg_rate_chf_kwh", "LEG-Bezug CHF/kWh"),
    Column("leg_rate_nt_chf_kwh", "LEG-Bezug NT CHF/kWh"), Column("feed_in_rate_chf_kwh", "Vergütung CHF/kWh"),
    Column("feed_in_rate_nt_chf_kwh", "Vergütung NT CHF/kWh"), Column("admin_fee_chf_kwh", "Verwaltung CHF/kWh"), _STATUS,
]
_METER_COLUMNS = [
    Column("metering_point", "Messpunkt"), Column("participant", "Teilnehmer"),
    Column("leg_received_kwh", "LEG-Bezug kWh"), Column("grid_import_kwh", "Netzbezug kWh"),
    Column("leg_supplied_kwh", "LEG-Lieferung kWh"), Column("grid_export_kwh", "Netzeinspeisung kWh"), _STATUS,
]
_DAY_COLUMNS = [
    Column("day", "Tag"), Column("metering_point", "Messpunkt"), Column("participant", "Teilnehmer"),
    Column("quarter_hours", "Viertelstunden"), Column("quarter_hours_used", "davon verwendet"),
    Column("import_kwh", "Bezug kWh"), Column("export_kwh", "Einspeisung kWh"),
    Column("leg_received_kwh", "LEG-Bezug kWh"), Column("leg_supplied_kwh", "LEG-Lieferung kWh"),
    Column("grid_import_kwh", "Netzbezug kWh"), Column("grid_export_kwh", "Netzeinspeisung kWh"), _STATUS,
]
_QUARTER_COLUMNS = [
    Column("start_local", "Beginn (Ortszeit)"), Column("start_utc", "Beginn (UTC)"), Column("day", "Tag"),
    Column("metering_point", "Messpunkt"), Column("participant", "Teilnehmer"), Column("direction", "Richtung"),
    Column("total_kwh", "Gesamt kWh"), Column("leg_kwh", "LEG-Anteil kWh"), Column("grid_kwh", "Rest (Netz) kWh"),
    Column("quality_code", "Qualitätscode"), Column("billed", "abgerechnet"), Column("source_file", "liefernde Datei"),
    _STATUS,
]


# ── Private helpers ──────────────────────────────────────────────────────────


def _upper(meter_id: str) -> str:
    return meter_id.strip().upper()


def _months(start: date, end: date) -> list[tuple[date, date]]:
    return billing._month_parts(start, end)


def _read_quarters(db_path: Path, meter_ids: list[str], start: date, end: date, *,
                   documents: list[str] | None) -> Iterator[list[QuarterHour]]:
    """Batches of quarter hours: per month and _BATCH_METERS metering points, sorted."""
    from shareomat.database.sdat_store import load_official_values

    if documents is not None and not documents:
        return
    spelled = {_upper(m): m for m in meter_ids}
    ordered = sorted(spelled)
    for first, last in _months(start, end):
        start_dt, end_dt = billing._period_bounds(first, last)
        for i in range(0, len(ordered), _BATCH_METERS):
            data = load_official_values(db_path, start_dt, end_dt, document_type="E66",
                                        metering_point_ids=ordered[i:i + _BATCH_METERS], documents=documents)
            grouped: dict[tuple[str, str, datetime], dict] = defaultdict(dict)
            for (point, direction, energy_type, slot), value in data.values.items():
                grouped[(_upper(point), direction, slot)][energy_type] = value
            batch = []
            for (point, direction, slot), parts in sorted(grouped.items()):
                used = [parts[p] for p in _PARTS if p in parts]
                batch.append(QuarterHour(
                    meter_id=spelled[point], direction=direction, slot=slot,
                    **{p: parts[p].value if p in parts else None for p in _PARTS},
                    quality="/".join(sorted({v.condition for v in used if v.condition})),
                    files=tuple(sorted({data.sources[v.sha256] for v in used}))))
            yield batch


def _quarter_row(q: QuarterHour, participant: str, billed: bool | None, status: str) -> tuple:
    local = q.slot.astimezone(billing._TZ)
    return (local.isoformat(), q.slot.isoformat(), local.date(), q.meter_id, participant, q.direction,
            q.total, q.local, q.residual, q.quality, billed, "; ".join(q.files), status)


def _add(sums: list[Decimal], q: QuarterHour) -> None:
    """[received, grid import, supplied, grid export]"""
    offset = 0 if q.direction == "consumption" else 2
    sums[offset] += q.local
    sums[offset + 1] += q.residual


# ── a released billing ──


class _FrozenRun:
    """The frozen data of one run, limited to the selection."""

    def __init__(self, db_path: Path, request: ExportRequest) -> None:
        try:
            self.detail: BillingRunDetail = billing.get_billing_run(db_path, request.run_id)
        except billing.BillingWorkflowError as exc:
            raise ExportError(str(exc)) from exc
        run = self.detail.run
        if run.released_at is None:
            raise ExportError("Nur freigegebene Abrechnungen lassen sich als Abrechnung exportieren. Für einen Entwurf "
                              "den Zeitraum frei wählen.")
        self.db_path = db_path
        self.status = STATUS_RELEASED if run.status == BILLING_STATUS_RELEASED else STATUS_CANCELLED
        self.items = [i for i in self.detail.line_items
                      if request.participants is None or i.participant_id in request.participants]
        owners: dict[str, set[str]] = defaultdict(set)
        for item in self.detail.line_items:
            for meter in item.meters:
                owners[meter.meter_id].add(item.participant_id)
        self.owners = dict(owners)
        self.selected_participants = request.participants is not None
        self.all_days: list[MeterDay] = billing.list_meter_days(db_path, request.run_id)
        own = {m.meter_id for i in self.items for m in i.meters}
        if not self.selected_participants:
            own |= {d.meter_id for d in self.all_days}      # nothing frozen is left out silently
        wanted = own if request.meters is None else own & request.meters
        self.meters = sorted(wanted)
        self.days = [d for d in self.all_days if d.meter_id in wanted]

    def owner(self, meter_id: str) -> str:
        """The participant of a metering point in this run; "" when it changed within the run."""
        owners = self.owners.get(meter_id, set())
        return next(iter(owners)) if len(owners) == 1 else ""

    def require_days(self) -> None:
        if not self.all_days:
            raise ExportError("Diese Abrechnung stammt aus der Zeit vor den eingefrorenen Tageswerten (vor 0.6.36). "
                              "Tages- und Viertelstundenwerte lassen sich für sie nicht exportieren.")
        if self.selected_participants:
            changed = [m for m in self.meters if len(self.owners.get(m, ())) > 1]
            if changed:
                # The frozen days have no participant: they would show another tenant's days.
                raise ExportError("Messpunkt " + ", ".join(changed) + " wechselte in dieser Abrechnung den Teilnehmer. "
                                  "Tages- und Viertelstundenwerte bitte ohne Auswahl von Teilnehmern exportieren.")

    def check_meters_against_days(self) -> None:
        """The frozen days of every selected metering point add up to its frozen results."""
        results: dict[str, list[Decimal]] = {}
        for item in self.detail.line_items:
            for m in item.meters:
                values = (m.local_received_kwh, m.grid_import_kwh, m.local_supplied_kwh, m.grid_export_kwh)
                if None in values:
                    raise ExportError("Diese Abrechnung hat keine eingefrorenen Werte je Messpunkt; kein Export der "
                                      "Tages- und Viertelstundenwerte.")
                total = results.setdefault(m.meter_id, [Decimal(0)] * 4)
                for i, value in enumerate(values):
                    total[i] += value
        days: dict[str, list[Decimal]] = {}
        for d in self.days:
            total = days.setdefault(d.meter_id, [Decimal(0)] * 4)
            for i, value in enumerate((d.local_received_kwh, d.grid_import_kwh, d.local_supplied_kwh, d.grid_export_kwh)):
                total[i] += value
        for meter_id in self.meters:
            if days.get(meter_id, [Decimal(0)] * 4) != results.get(meter_id, [Decimal(0)] * 4):
                raise ExportError(f"Messpunkt {meter_id}: die eingefrorenen Tageswerte ergeben nicht die eingefrorenen "
                                  "Werte der Abrechnung. Kein Export.")

    def participant_rows(self) -> Iterator[tuple]:
        for i in self.items:
            yield (i.participant_id, i.participant_label, i.local_received_kwh, i.grid_import_kwh, i.local_supplied_kwh,
                   i.grid_export_kwh, i.local_amount_chf, i.producer_credit_chf, i.charge_chf, i.credit_chf,
                   i.net_amount_chf, self.detail.run.price_label, self.status)

    def price_rows(self) -> Iterator[tuple]:
        yield from _price_rows(self.detail.run.prices, self.status)

    def meter_rows(self) -> Iterator[tuple]:
        yield from _meter_rows(self.items, set(self.meters), self.status)

    def day_rows(self) -> Iterator[tuple]:
        for d in self.days:
            yield (d.day, d.meter_id, self.owner(d.meter_id), d.slot_count, d.billed_slot_count, d.import_kwh,
                   d.export_kwh, d.local_received_kwh, d.local_supplied_kwh, d.grid_import_kwh, d.grid_export_kwh,
                   self.status)

    def _left_out(self, documents: list[str]) -> set[datetime]:
        """The quarter hours the run left out for the whole LEG (missing values of the grid operator)."""
        partial = sorted({d.day for d in self.all_days if d.billed_slot_count < d.slot_count})
        if not partial:
            return set()
        role_of = {m.meter_id: m.role for m in list_meters(self.db_path)}
        meters_of_day: dict[date, set[str]] = defaultdict(set)
        for d in self.all_days:
            meters_of_day[d.day].add(d.meter_id)
        slots_of_day = {day: set(billing._slots_of_local_day(day)) for day in partial}
        left_out: set[datetime] = set()
        all_meters = sorted({d.meter_id for d in self.all_days if d.day in slots_of_day})
        for i in range(0, len(all_meters), _BATCH_METERS):
            group = all_meters[i:i + _BATCH_METERS]
            present: dict[tuple[str, str], set[datetime]] = defaultdict(set)
            for batch in _read_quarters(self.db_path, group, partial[0], partial[-1], documents=documents):
                for q in batch:
                    if q.complete:
                        present[(q.meter_id, _CHANNEL[q.direction])].add(q.slot)
            for day in partial:
                for meter_id in group:
                    if meter_id in meters_of_day[day]:
                        for channel in billing._REQUIRED_CHANNELS.get(role_of.get(meter_id, ""), ("import", "export")):
                            left_out |= slots_of_day[day] - present[(meter_id, channel)]
        return left_out

    def quarter_rows(self, progress: Callable[[], None]) -> Iterator[tuple]:
        """The delivered quarter hours of the run's own files, checked against the frozen days at the end."""
        documents = [s.sha256 for s in self.detail.sources if s.origin == "sdat"]
        left_out = self._left_out(documents)
        frozen = {(d.meter_id, d.day): d for d in self.days}
        sums: dict[tuple[str, date], list[Decimal]] = defaultdict(lambda: [Decimal(0)] * 4)
        slots: dict[tuple[str, date], set[datetime]] = defaultdict(set)
        run = self.detail.run
        for batch in _read_quarters(self.db_path, self.meters, run.period_start, run.period_end, documents=documents):
            for q in batch:
                key = (q.meter_id, billing._local_day(q.slot))
                if key not in frozen:
                    continue            # not part of the LEG on that day: not in the billing
                billed = q.complete and q.slot not in left_out
                if billed:
                    _add(sums[key], q)
                    slots[key].add(q.slot)
                yield _quarter_row(q, self.owner(q.meter_id), billed, self.status)
            progress()
        for key, d in frozen.items():
            expected = [d.local_received_kwh, d.grid_import_kwh, d.local_supplied_kwh, d.grid_export_kwh]
            if sums[key] != expected or len(slots[key]) != d.billed_slot_count:
                raise ExportError(
                    f"Messpunkt {d.meter_id}, {d.day.strftime('%d.%m.%Y')}: die Viertelstunden ergeben nicht genau die "
                    "eingefrorenen Werte der Abrechnung. Kein Export der Viertelstunden (Rolle des Messpunkts seither "
                    "geändert, oder Messdaten des Laufs nicht vollständig vorhanden).")


# ── rows both sources share ──


def _price_rows(prices, status: str) -> Iterator[tuple]:
    for p in prices:
        yield (p.label, p.valid_from, p.valid_until, p.rate_mode, p.local_rate_chf_kwh, p.local_rate_nt_chf_kwh,
               p.feed_in_rate_chf_kwh, p.feed_in_rate_nt_chf_kwh, p.admin_fee_chf_kwh, status)


def _meter_rows(items, wanted: set[str] | None, status: str) -> Iterator[tuple]:
    for item in items:
        for m in item.meters:
            if wanted is None or m.meter_id in wanted:
                yield (m.meter_id, item.participant_id, m.local_received_kwh, m.grid_import_kwh, m.local_supplied_kwh,
                       m.grid_export_kwh, status)


# ── a free period ──


class _FreePeriod:
    """The data as they are now, for the metering points of this LEG."""

    def __init__(self, db_path: Path, runtime, request: ExportRequest) -> None:
        self.db_path, self.runtime, self.request = db_path, runtime, request
        self.resolver = EligibilityResolver(db_path)
        self.meters = sorted(m.meter_id for m in list_meters(db_path) if m.role != "grid"
                             and (request.meters is None or m.meter_id in request.meters))
        self._preview = None

    def preview(self):
        if self._preview is None:
            from shareomat.database.config_builder import IncompleteConfigError
            try:
                self._preview = billing.compute_billing_preview(self.db_path, self.runtime, self.request.start,
                                                                self.request.end)
            except (IncompleteConfigError, billing.BillingWorkflowError) as exc:
                raise ExportError(f"Die Vorschau für den Zeitraum lässt sich nicht berechnen: {exc}") from exc
        return self._preview

    def _items(self):
        return [i for i in self.preview().line_items
                if self.request.participants is None or i.participant_id in self.request.participants]

    def owner(self, meter_id: str, day: date) -> str:
        return self.resolver.for_day(day).meters.get(meter_id, "")

    def _selected(self, owner: str) -> bool:
        return self.request.participants is None or owner in self.request.participants

    def participant_rows(self) -> Iterator[tuple]:
        for i in self._items():
            yield (i.participant_id, i.participant_label, i.local_received_kwh, i.grid_import_kwh, i.local_supplied_kwh,
                   i.grid_export_kwh, i.local_amount_chf, i.producer_credit_chf, i.charge_chf, i.credit_chf,
                   i.net_amount_chf, self.preview().price_label, STATUS_NOT_RELEASED)

    def price_rows(self) -> Iterator[tuple]:
        yield from _price_rows(self.preview().prices, STATUS_NOT_RELEASED)

    def meter_rows(self) -> Iterator[tuple]:
        yield from _meter_rows(self._items(), self.request.meters, STATUS_NOT_RELEASED)

    def day_rows(self, progress: Callable[[], None]) -> Iterator[tuple]:
        for batch in _read_quarters(self.db_path, self.meters, self.request.start, self.request.end, documents=None):
            sums: dict[tuple[str, date], list[Decimal]] = {}
            slots: dict[tuple[str, date], set[datetime]] = defaultdict(set)
            for q in batch:
                key = (q.meter_id, billing._local_day(q.slot))
                total = sums.setdefault(key, [Decimal(0)] * 4)
                if q.complete:
                    _add(total, q)
                    slots[key].add(q.slot)
            for (meter_id, day), (received, grid_import, supplied, grid_export) in sorted(sums.items()):
                owner = self.owner(meter_id, day)
                if self._selected(owner):
                    yield (day, meter_id, owner, billing._slots_in_local_day(day), len(slots[(meter_id, day)]),
                           received + grid_import, supplied + grid_export, received, supplied, grid_import, grid_export,
                           STATUS_NOT_RELEASED)
            progress()

    def quarter_rows(self, progress: Callable[[], None]) -> Iterator[tuple]:
        for batch in _read_quarters(self.db_path, self.meters, self.request.start, self.request.end, documents=None):
            for q in batch:
                owner = self.owner(q.meter_id, billing._local_day(q.slot))
                if self._selected(owner):
                    yield _quarter_row(q, owner, None, STATUS_NOT_RELEASED)
            progress()


def _tables(source, request: ExportRequest, progress: Callable[[], None]) -> list[Table]:
    tables = []
    if KIND_PARTICIPANTS in request.kinds:
        tables.append(Table("teilnehmer", "Teilnehmer", _PARTICIPANT_COLUMNS, source.participant_rows()))
        tables.append(Table("preise", "Preise", _PRICE_COLUMNS, source.price_rows()))
    if KIND_METERS in request.kinds:
        tables.append(Table("messpunkte", "Messpunkte", _METER_COLUMNS, source.meter_rows()))
    if KIND_DAYS in request.kinds:
        rows = source.day_rows() if isinstance(source, _FrozenRun) else source.day_rows(progress)
        tables.append(Table("tageswerte", "Tageswerte", _DAY_COLUMNS, rows))
    if KIND_QUARTERS in request.kinds:
        tables.append(Table("viertelstunden", "Viertelstunden", _QUARTER_COLUMNS, source.quarter_rows(progress)))
    return tables


# ── Public functions ─────────────────────────────────────────────────────────


def batches(meter_count: int, start: date, end: date) -> int:
    """How many batches one pass over the quarter hours takes (for the progress)."""
    return len(_months(start, end)) * -(-meter_count // _BATCH_METERS)


def validate_request(request: ExportRequest) -> None:
    """Raise ExportError for a request that makes no sense, before anything is read."""
    if not request.kinds or not set(request.kinds) <= set(KINDS):
        raise ExportError("Bitte mindestens eine Export-Art wählen.")
    if request.run_id is None:
        if request.end < request.start:
            raise ExportError("Das Enddatum darf nicht vor dem Startdatum liegen.")
        if request.end - request.start >= timedelta(days=MAX_PERIOD_DAYS):
            raise ExportError(f"Der Zeitraum darf höchstens {MAX_PERIOD_DAYS} Tage umfassen.")


def build_plan(db_path: Path, runtime, request: ExportRequest, progress: Callable[[], None] = lambda: None) -> ExportPlan:
    """The tables of one export for the current LEG; reading happens while the rows are consumed."""
    validate_request(request)
    if request.run_id is not None:
        frozen = _FrozenRun(db_path, request)
        if not frozen.items:
            raise ExportError("Keiner der gewählten Teilnehmer kommt in dieser Abrechnung vor.")
        if KIND_DAYS in request.kinds or KIND_QUARTERS in request.kinds:
            frozen.require_days()
            frozen.check_meters_against_days()
        run = frozen.detail.run
        source = {"kind": "billing_run", "run_id": run.id, "version": run.version, "status": frozen.status,
                  "released_at": run.released_at.isoformat(), "fingerprint": run.result_fingerprint,
                  "fingerprint_version": run.fingerprint_version,
                  "source_files": [{"file": s.filename, "sha256": s.sha256} for s in frozen.detail.sources]}
        return ExportPlan(frozen.status, run.period_start, run.period_end, _tables(frozen, request, progress), source)
    free = _FreePeriod(db_path, runtime, request)
    if not free.meters:
        raise ExportError("Für diese Auswahl gibt es keinen Messpunkt.")
    plan = ExportPlan(STATUS_NOT_RELEASED, request.start, request.end, [], {
        "kind": "period", "status": STATUS_NOT_RELEASED,
        "note": "Nicht freigegeben: Vorschau bzw. Messdaten nach dem Stand beim Export."})
    if KIND_PARTICIPANTS in request.kinds or KIND_METERS in request.kinds:
        plan.notes = list(free.preview().availability.blocking_issues)
    plan.tables = _tables(free, request, progress)
    return plan


def quarter_meter_count(db_path: Path, request: ExportRequest) -> int:
    """Upper bound of the metering points read (for the progress)."""
    return len(request.meters) if request.meters is not None else len(list_meters(db_path))
