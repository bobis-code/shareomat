# -*- coding: utf-8 -*-
"""
File: shareomat/database/billing.py

Purpose:
    The interactive "Abrechnungen" (billing) workflow: check which meter
    data is available for a user-chosen period, compute a live preview,
    save it as an immutable draft, release it, or cancel it. The meter data
    is the grid operator's official SDAT delivery with its own split (LEG /
    residual energy, ADR-0008); since 0.6.34 it is the only data source
    (ADR-0012, the CSV path was removed). The split is taken over as it is
    (official_allocation) and settled by the unchanged leg_billing core.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    This module is the one deliberate exception to "database/ modules
    contain no core logic": computing a billing preview inherently needs
    both the official values (core) and period/version bookkeeping (SQL), and
    splitting that across two modules would be more ceremony than
    clarity — the same reasoning already applied to
    shareomat.database.config_builder.

    A BillingRun is immutable once created: draft -> released is a
    one-way transition, and draft|released -> cancelled never edits
    existing billing_records/billing_sources rows, only the run's status.
    There is no function that updates billing_records after creation —
    that is what makes "a released run can't be overwritten" true by
    construction, not just by convention. The only deletion is that of a
    discarded draft, one that was never released (delete_discarded_draft,
    ADR-0035); a run that was ever released is never deleted.

    Since schema 19 (ADR-0012) the price of each day comes from the contract
    version in force (billing_run_prices records which one applied where),
    each metering point belongs to the participant of its assignment that
    day (meter_assignments, so a tenant change inside the period is split),
    and a run freezes its result per metering point (billing_record_meters)
    and per metering point and day (billing_meter_days) for the export (E7).

    Only local_amount_chf is ever summed into total_leg_amount_chf — the
    amount Shareomat actually bills. Grid consumption
    (grid_amount_chf/total_grid_amount_chf) is informational only: EBL
    bills that directly, so it is deliberately never added to the LEG
    total (see SHAREOMAT_UMBAU_STRUKTUR-era conversation notes).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from shareomat.config import RuntimeConfig
from shareomat.core.pipeline.leg_billing import compute_billing
from shareomat.core.pipeline.official_allocation import OfficialSplit, official_match_results
from shareomat.database.audit import record_event
from shareomat.database.billing_eligibility import EligibilityResolver
from shareomat.database.memberships import memberships_needing_review
from shareomat.database.config_builder import IncompleteConfigError, build_leg_config
from shareomat.database.community import ensure_community_row_id
from shareomat.database.meters import list_meters
from shareomat.database.participants import list_participants
from shareomat.database.tariffs import get_tariff_for_date
from shareomat.database.sdat_store import SDAT_RESOLUTION_KWH
from shareomat.database.sqlite import connect, date_to_str, now_iso, str_to_date
from shareomat.leg_const import (
    BILLING_STATUS_CANCELLED,
    BILLING_STATUS_DRAFT,
    BILLING_STATUS_RELEASED,
    SLOT_MINUTES,
)
from shareomat.models.billing_workflow import (
    BillingLineItem,
    BillingPreview,
    BillingRun,
    BillingRunDetail,
    BillingSourceFile,
    DataAvailability,
    MeterDay,
    MeterResult,
    MoneyBalance,
    RunPrice,
)
from shareomat.models.meter_data import IntervalReading

logger = logging.getLogger(__name__)


class BillingWorkflowError(Exception):
    """Raised for invalid billing-workflow requests (bad period, bad status transition, not found)."""


_TZ = ZoneInfo(os.environ.get("SHAREOMAT_TZ", "Europe/Zurich"))
_CHF_CENT = Decimal("0.01")
# Result fingerprint of runs computed with schema 19 (meters and price sections included). Runs
# taken over from schema 18 carry version 1 and are compared by their stored values instead.
FINGERPRINT_VERSION = 2
_FOUR_PLACES = Decimal("0.0001")      # how exact amounts are shown and stored (never rounded further)


def _period_bounds(period_start: date, period_end: date) -> tuple[datetime, datetime]:
    """Inclusive [period_start, period_end] LOCAL days (Europe/Zurich) -> half-open UTC datetime range.

    A Swiss billing month starts at local midnight, e.g. 01.11.2026 00:00 CET =
    31.10.2026 23:00 UTC. Taking UTC midnight instead moved the first/last
    hour of every month into the neighbouring period.
    """
    start = datetime.combine(period_start, time.min, tzinfo=_TZ).astimezone(timezone.utc)
    end = datetime.combine(period_end + timedelta(days=1), time.min, tzinfo=_TZ).astimezone(timezone.utc)
    return start, end


def _local_day(slot_start: datetime) -> date:
    return slot_start.astimezone(_TZ).date()


def _slots_in_local_day(day: date) -> int:
    """Quarter hours in one local day: 96 normally, 92 / 100 on the DST switch days."""
    start = datetime.combine(day, time.min, tzinfo=_TZ).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=_TZ).astimezone(timezone.utc)
    return int((end - start).total_seconds() // (SLOT_MINUTES * 60))


def _day_ranges(days) -> str:
    """Days as short ranges for a message, e.g. "01.11.–06.11., 09.11." (with the year if they span two)."""
    ordered = sorted(set(days))
    fmt = "%d.%m." if len({day.year for day in ordered}) <= 1 else "%d.%m.%Y"
    ranges: list[list[date]] = []
    for day in ordered:
        if ranges and day == ranges[-1][1] + timedelta(days=1):
            ranges[-1][1] = day
        else:
            ranges.append([day, day])
    parts = []
    for first, last in ranges:
        parts.append(first.strftime(fmt) if first == last else f"{first.strftime(fmt)}–{last.strftime(fmt)}")
    return ", ".join(parts)


def _missing_by_day(days, present_slots) -> dict[date, int]:
    """Quarter hours without a value per local day, only for the days that lack any."""
    counted: dict[date, int] = {}
    for slot in present_slots:
        day = _local_day(slot)
        counted[day] = counted.get(day, 0) + 1
    missing = {day: _slots_in_local_day(day) - counted.get(day, 0) for day in days}
    return {day: count for day, count in missing.items() if count > 0}


def _where_missing(missing_by_day: dict[date, int]) -> str:
    """Where quarter hours are missing: whole days as ranges, partial days with their count (operator, 13.12.2026:
    a count alone does not say what is missing)."""
    whole = [day for day, count in missing_by_day.items() if count >= _slots_in_local_day(day)]
    partial = sorted((day, count) for day, count in missing_by_day.items() if count < _slots_in_local_day(day))
    parts = []
    if whole:
        parts.append(f"ganze Tage {_day_ranges(whole)}" if len(whole) > 1 else f"ganzer Tag {_day_ranges(whole)}")
    if partial:
        shown = ", ".join(f"{_day_ranges([day])} ({count})" for day, count in partial[:10])
        if len(partial) > 10:
            shown += f" und {len(partial) - 10} weitere Tage"
        parts.append(f"teilweise {shown}")
    return "; ".join(parts)


def _round4(value: float) -> Decimal:
    """Convert a float from the settlement core to Decimal via its rounded string form.

    Never construct Decimal directly from a float — that reproduces the
    float's binary artifacts (Decimal(0.1) != Decimal("0.1")).
    """
    return Decimal(str(round(value, 4)))


def _shown4(exact: Decimal) -> Decimal:
    """An exact amount to 4 places for display and storage, in the textual form _round4 always gave
    (0.44, 0.0 - not 0.4400): result fingerprints of released runs compare these strings.

    Only for showing; invoices round the exact amount once (_allocate_cents).
    """
    return Decimal(repr(float(exact.quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP))))


def _chf(value: Decimal) -> Decimal:
    """Round a document amount to 0.01 CHF (commercial rounding)."""
    return value.quantize(_CHF_CENT, rounding=ROUND_HALF_UP)


# SDAT-CH values have 3 decimals (kWh). The grid operator rounds total, LEG and
# residual energy of a quarter hour each on its own, so total and LEG + residual
# can differ by one last digit (seen in the first real EBL deliveries, 11.2026).
# Such a difference is rounding, not contradictory data.
_SDAT_RESOLUTION_KWH = SDAT_RESOLUTION_KWH       # one constant, also used by the analysis pages

_REQUIRED_CHANNELS = {
    "consumer": ("import",),
    "producer": ("export",),
    "producer_consumer": ("import", "export"),
    "storage": ("import", "export"),
}


def _largest_remainder(amounts: list[Decimal]) -> list[Decimal]:
    """Round amounts to cents so they sum to the rounded total (largest remainder method).

    Each amount is first rounded down; the cents still missing to reach the
    commercially rounded total go to the amounts with the largest dropped
    remainders (ties: earlier position). E.g. 3 x 0.0154 (total 0.0462 ->
    0.05) -> 0.02 / 0.02 / 0.01 instead of 3 x 0.02 = 0.06.
    """
    if not amounts:
        return []
    floors = [a.quantize(_CHF_CENT, rounding=ROUND_DOWN) for a in amounts]
    target = _chf(sum(amounts, Decimal(0)))
    missing = int(((target - sum(floors, Decimal(0))) / _CHF_CENT).to_integral_value())
    order = sorted(range(len(amounts)), key=lambda i: (-(amounts[i] - floors[i]), i))
    result = list(floors)
    for i in order[:max(missing, 0)]:
        result[i] += _CHF_CENT
    return result


def _exact_or_shown(exact: Decimal | None, shown: Decimal) -> Decimal:
    return exact if exact is not None else shown


def _allocate_cents(items: list[BillingLineItem]) -> None:
    """Set charge/credit/net per participant so the rounded totals reconcile.

    Rounds the exact amounts once (review 20.11.2026: rounding the 4-dp
    amount again could add a cent, 0.004995 -> 0.0050 -> 0.01).

    Σ charges is the commercially rounded total of all consumer amounts,
    Σ credits the rounded total of all producer amounts — so with equal
    prices and no fee Σ charges == Σ credits exactly, and otherwise the
    difference is the (rounded) agreed fee. Prosumers keep both lines and
    are netted.
    """
    charges = _largest_remainder([_exact_or_shown(i.local_amount_exact_chf, i.local_amount_chf) for i in items])
    credits = _largest_remainder([_exact_or_shown(i.producer_credit_exact_chf, i.producer_credit_chf) for i in items])
    for item, charge, credit in zip(items, charges, credits):
        item.charge_chf, item.credit_chf, item.net_amount_chf = charge, credit, charge - credit


def _balance_of_group(tariff, records) -> tuple[Decimal, Decimal]:
    """(admin fee, grid-operator rounding) of the records settled with one tariff, both exact.

    Computed from the exact LEG kWh and the tariff's fee and feed-in rates, never from the money
    amounts, so the balance check in money_balance_problems() is an independent control. The NT
    feed-in rate falls back to HT exactly as in shareomat.core.pipeline.leg_billing.
    """
    fee = tariff.admin_fee_chf_kwh
    feed_ht = tariff.feed_in_rate_chf_kwh
    feed_nt = tariff.feed_in_rate_nt_chf_kwh if tariff.feed_in_rate_nt_chf_kwh is not None else feed_ht
    admin_fee, rounding = Decimal(0), Decimal(0)
    for rec in records:
        received_ht = rec.local_received_exact_kwh_ht or Decimal(0)
        received_nt = rec.local_received_exact_kwh_nt or Decimal(0)
        supplied_ht = rec.local_supplied_exact_kwh_ht or Decimal(0)
        supplied_nt = rec.local_supplied_exact_kwh_nt or Decimal(0)
        admin_fee += (received_ht + received_nt) * fee
        rounding += feed_ht * (received_ht - supplied_ht) + feed_nt * (received_nt - supplied_nt)
    return admin_fee, rounding


def _exact_kwh(kwh: float) -> Decimal:
    """A kWh float of the settlement core as exact Decimal via its shortest string (AGENTS.md rule 10)."""
    return Decimal(repr(kwh))


def _result_fingerprint(preview: BillingPreview) -> str:
    """Stable hash of everything a release depends on (amounts, quantities, meters, prices, sources, issues)."""
    payload = {
        "lines": [
            [i.participant_id, str(i.local_received_kwh), str(i.local_amount_chf), str(i.local_supplied_kwh),
             str(i.producer_credit_chf), str(i.charge_chf), str(i.credit_chf), ",".join(i.meter_ids),
             [[m.meter_id, str(m.local_received_kwh), str(m.grid_import_kwh), str(m.local_supplied_kwh),
               str(m.grid_export_kwh)] for m in i.meters]]
            for i in sorted(preview.line_items, key=lambda x: x.participant_id)
        ],
        "prices": [[p.contract_version_id, p.valid_from.isoformat(), p.valid_until.isoformat()] for p in preview.prices],
        "sources": sorted(s.sha256 for s in preview.availability.sources),
        "issues": preview.availability.blocking_issues,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _line_values(items: list[BillingLineItem]) -> list[tuple]:
    """What a participant was billed, comparable between a stored run and a recomputation."""
    return sorted((i.participant_id, Decimal(i.local_received_kwh), Decimal(i.local_amount_chf),
                   Decimal(i.local_supplied_kwh), Decimal(i.producer_credit_chf), Decimal(i.charge_chf),
                   Decimal(i.credit_chf)) for i in items)


def _price_sections(days: list[date], tariffs_by_day: dict) -> list[RunPrice]:
    """Consecutive days with the same contract price (days without a price have none)."""
    sections: list[RunPrice] = []
    previous = None
    for day in days:
        t = tariffs_by_day.get(day)
        if t is None:
            previous = None
            continue
        if sections and previous is not None and sections[-1].contract_version_id == t.id:
            sections[-1].valid_until = day
        else:
            sections.append(RunPrice(
                contract_version_id=t.id, valid_from=day, valid_until=day,
                local_rate_chf_kwh=t.local_rate_chf_kwh, feed_in_rate_chf_kwh=t.feed_in_rate_chf_kwh,
                admin_fee_chf_kwh=t.admin_fee_chf_kwh, rate_mode=t.rate_mode,
                local_rate_nt_chf_kwh=t.local_rate_nt_chf_kwh, feed_in_rate_nt_chf_kwh=t.feed_in_rate_nt_chf_kwh,
                label=t.name,
            ))
        previous = t
    return sections


def _accumulate_meters(match_results, owners: dict[str, str], per_meter: dict, per_day: dict) -> None:
    """Exact kWh per (participant, meter) and per (meter, local day) from one settled group."""
    channels = (("meter_local_received_kwh", 0), ("meter_grid_import_kwh", 1),
                ("meter_local_supplied_kwh", 2), ("meter_grid_export_kwh", 3))
    for meter_id, pid in owners.items():
        per_meter.setdefault((pid, meter_id), [Decimal(0)] * 4)
    for result in match_results:
        day = _local_day(result.slot_start)
        for attribute, index in channels:
            for meter_id, kwh in getattr(result, attribute).items():
                pid = owners.get(meter_id, meter_id)
                value = _exact_kwh(kwh)
                per_meter.setdefault((pid, meter_id), [Decimal(0)] * 4)[index] += value
                per_day.setdefault((meter_id, day), [Decimal(0)] * 4)[index] += value


def _collect_official_for_period(
    db_path: Path, period_start: date, period_end: date, *, decoded: dict | None = None,
    effective_out: dict | None = None,
) -> tuple[list[IntervalReading], list[BillingSourceFile], list[str], list[str], dict]:
    """Official SDAT data source (ADR-0008): measured totals plus the grid operator's split.

    Returns (total readings, sources, hard issues, soft issues, splits, notes). The
    totals go through the same eligibility and completeness gates as file
    readings; the split replaces the internal allocation. A quarter hour is
    only used when total, LEG and residual energy are all present - a missing
    part is never assumed to be 0.

    `effective_out` receives the effective E66 values of the period, so the monthly-delivery check
    does not read the same month again (P12).
    """
    from shareomat.database.sdat_store import load_official_values

    start_dt, end_dt = _period_bounds(period_start, period_end)
    data = load_official_values(db_path, start_dt, end_dt, document_type="E66", decoded=decoded)
    if effective_out is not None:
        effective_out.update(data.values)
    hard: list[str] = []
    soft: list[str] = []
    if not data.community_id:
        hard.append("Datenquelle SDAT: Es sind noch keine offiziellen E66-Daten des Netzbetreibers importiert.")
        return [], [], hard, soft, {}, []

    meter_id_of = {m.meter_id.strip().upper(): m.meter_id for m in list_meters(db_path)}
    channels: dict[tuple[str, str, datetime], dict[str, object]] = {}
    for (point, direction, energy_type, slot), official in data.values.items():
        channels.setdefault((point, direction, slot), {})[energy_type] = official

    readings: list[IntervalReading] = []
    splits: dict[tuple[str, str, datetime], OfficialSplit] = {}
    incomplete: dict[str, int] = {}
    inconsistent: dict[str, int] = {}
    rounded: dict[str, int] = {}
    notes: list[str] = []
    temporary = estimated = 0
    for (point, direction, slot), parts in sorted(channels.items(), key=lambda item: (item[0][0], item[0][1], item[0][2])):
        meter_id = meter_id_of.get(point, point)
        if not {"total", "local", "residual"} <= parts.keys():
            incomplete[meter_id] = incomplete.get(meter_id, 0) + 1
            continue
        total, local, residual = parts["total"], parts["local"], parts["residual"]
        difference = total.value - (local.value + residual.value)
        if abs(difference) > _SDAT_RESOLUTION_KWH:
            inconsistent[meter_id] = inconsistent.get(meter_id, 0) + 1
            continue
        if difference:
            rounded[meter_id] = rounded.get(meter_id, 0) + 1
        conditions = {total.condition, local.condition, residual.condition}
        temporary += "21" in conditions
        estimated += "56" in conditions and "21" not in conditions
        channel = "import" if direction == "consumption" else "export"
        readings.append(IntervalReading(
            meter_id=meter_id, slot_start=slot, value_kwh=float(total.value), direction=channel,
            quality="temporary" if "21" in conditions else ("estimated" if "56" in conditions else "valid"),
            source_file="SDAT",
        ))
        splits[(meter_id, channel, slot)] = OfficialSplit(local_kwh=float(local.value), residual_kwh=float(residual.value))

    for meter_id, count in sorted(incomplete.items()):
        # A missing part is a missing value: the quarter hour is left out for the whole LEG (see _incomplete_slots).
        soft.append(f"Messpunkt {meter_id}: für {count} Viertelstunde(n) fehlt LEG- oder Restenergie des Netzbetreibers.")
    for meter_id, count in sorted(rounded.items()):
        notes.append(
            f"Messpunkt {meter_id}: in {count} Viertelstunde(n) weicht Total um 0.001 kWh von LEG-Energie + "
            "Restenergie ab (Rundung des Netzbetreibers, abgerechnet wird die LEG-Energie)."
        )
    for meter_id, count in sorted(inconsistent.items()):
        hard.append(
            f"Messpunkt {meter_id}: in {count} Viertelstunde(n) ist Total ≠ LEG-Energie + Restenergie "
            "(Daten des Netzbetreibers widersprüchlich)."
        )
    if temporary:
        hard.append(
            f"{temporary} Viertelstunde(n) enthalten nur vorläufige, nicht plausibilisierte Werte des Netzbetreibers "
            "(Qualität 21). Die plausibilisierte Lieferung abwarten."
        )
    if estimated:
        soft.append(f"{estimated} Viertelstunde(n) enthalten Ersatzwerte des Netzbetreibers (Qualität 56).")
    if data.downgrades:
        soft.append(f"{data.downgrades} vorläufige Werte kamen nach bereits plausibilisierten an und wurden nicht übernommen.")
    e31_points, e31_notes = _e31_crosscheck(db_path, start_dt, end_dt, data, decoded)
    soft.extend(e31_points)
    notes.extend(e31_notes)

    sources = [BillingSourceFile(filename=name, sha256=sha, origin="sdat") for sha, name in sorted(data.sources.items())]
    return readings, sources, hard, soft, splits, notes


def _e31_crosscheck(db_path: Path, start_dt: datetime, end_dt: datetime, e66,
                    decoded: dict | None = None) -> tuple[list[str], list[str]]:
    """E31 aggregates against the sum of all E66 series of the LEG (§25): (check points, notes). Never hard.

    Compared per local day (operator, 13.12.2026: monthly sums did not say what differs): days with E31 but
    without any E66 value (their LEG energy is not billed), days with E66 but without E31 (no check possible)
    and days with both whose sums differ. A day whose sums differ by at most 0.001 kWh (the SDAT resolution)
    in every flow is rounding of the grid operator: a note, like Total vs. LEG + Rest (ADR-0037). More stays
    a check point.
    """
    from shareomat.database.sdat_store import load_official_values

    e31 = load_official_values(db_path, start_dt, end_dt, document_type="E31", decoded=decoded)
    if not e31.values:
        return ["Keine E31-Summen des Netzbetreibers für den Zeitraum vorhanden (Kontrolle nicht möglich)."], []
    sums66 = _daily_sums(e66.values)
    sums31 = _daily_sums(e31.values)
    days66 = {day for day, _, _ in sums66}
    days31 = {day for day, _, _ in sums31}
    labels = {"consumption": "Verbrauch", "production": "Einspeisung", "total": "Total", "local": "LEG-Energie",
              "residual": "Restenergie"}
    issues = []

    without_e66 = days31 - days66
    if without_e66:
        local: dict[str, Decimal] = {}
        for (day, direction, energy_type), value in sums31.items():
            if day in without_e66 and energy_type == "local":
                local[direction] = local.get(direction, Decimal(0)) + value
        if any(local.values()):
            shown = ", ".join(f"{labels[direction]} {value} kWh" for direction, value in sorted(local.items()))
            issues.append(f"E31-Kontrolle: Für {_day_ranges(without_e66)} fehlen die E66-Werte; laut E31 gab es "
                          f"dort LEG-Energie ({shown}). Sie wird nicht abgerechnet.")
        else:
            issues.append(f"E31-Kontrolle: Für {_day_ranges(without_e66)} fehlen die E66-Werte; laut E31 gab es "
                          "dort keine LEG-Energie.")

    without_e31 = days66 - days31
    if without_e31:
        issues.append(f"E31-Kontrolle: Für {_day_ranges(without_e31)} fehlen die E31-Summen (Kontrolle dort nicht "
                      "möglich).")

    largest: dict[date, Decimal] = {}
    flows_of: dict[date, set[tuple[str, str]]] = {}
    for key in set(sums66) | set(sums31):
        day, direction, energy_type = key
        if day not in days66 or day not in days31:
            continue
        difference = abs(sums66.get(key, Decimal(0)) - sums31.get(key, Decimal(0)))
        if difference:
            largest[day] = max(largest.get(day, Decimal(0)), difference)
            flows_of.setdefault(day, set()).add((direction, energy_type))
    rounding = {day: value for day, value in largest.items() if value <= _SDAT_RESOLUTION_KWH}
    differing = {day: value for day, value in largest.items() if value > _SDAT_RESOLUTION_KWH}
    notes = []
    for days, kind in ((differing, "points"), (rounding, "notes")):
        if not days:
            continue
        ordered = sorted(days.items())
        shown = ", ".join(f"{_day_ranges([day])} ({value} kWh)" for day, value in ordered[:10])
        if len(ordered) > 10:
            shown += f" und {len(ordered) - 10} weitere Tage"
        flows = set().union(*(flows_of[day] for day in days))
        flow_names = ", ".join(f"{labels[d]}/{labels[e]}" for d, e in sorted(flows))
        if kind == "points":
            issues.append(f"E31-Kontrolle: An {len(ordered)} Tag(en) mit E66-Werten weicht die Summe der E66 von E31 "
                          f"ab, grösste Abweichung {max(days.values())} kWh ({flow_names}): {shown}.")
        else:
            notes.append(f"E31-Kontrolle: An {len(ordered)} Tag(en) weicht die Summe der E66 um höchstens 0.001 kWh "
                         f"von E31 ab ({flow_names}; Rundung des Netzbetreibers, abgerechnet werden die E66-Werte): "
                         f"{shown}.")
    return issues, notes


def _daily_sums(values: dict) -> dict[tuple[date, str, str], Decimal]:
    """Official values summed per (local day, direction, energy type), over all metering points or grid areas."""
    sums: dict[tuple[date, str, str], Decimal] = {}
    for (_, direction, energy_type, slot), official in values.items():
        key = (_local_day(slot), direction, energy_type)
        sums[key] = sums.get(key, Decimal(0)) + official.value
    return sums


def _base_config(db_path: Path, runtime: RuntimeConfig, days: list[date]):
    """A LegConfig for labels/processing settings, built for the first day that has a tariff."""
    last_error: IncompleteConfigError | None = None
    for day in days:
        try:
            return build_leg_config(db_path, runtime, as_of=day)
        except IncompleteConfigError as exc:
            last_error = exc
    raise last_error or IncompleteConfigError("Keine Konfiguration für den Zeitraum.")


def compute_billing_preview(
    db_path: Path, runtime: RuntimeConfig, period_start: date, period_end: date,
) -> BillingPreview:
    """Scan available meter data and compute a live billing preview for a period.

    Per quarter hour, only meters eligible on that local day take part
    (meter validity, active participant, effective contract membership —
    see shareomat.database.billing_eligibility) and the tariff valid on that
    day applies, so joins, departures and price changes inside the period
    are respected. Everything that makes the result unreliable is collected
    in availability.blocking_issues; release is refused while any remain.

    It only reads: nothing is written, so a release check observes external
    commits only (the copy in meter_readings is gone since P9).

    Raises shareomat.database.config_builder.IncompleteConfigError if
    setup (community/participants/meters/tariff) is incomplete for the
    period, or BillingWorkflowError for an invalid period.
    """
    if period_end < period_start:
        raise BillingWorkflowError("Enddatum darf nicht vor dem Startdatum liegen.")

    days = [period_start + timedelta(days=i) for i in range((period_end - period_start).days + 1)]
    base_config = _base_config(db_path, runtime, days)
    # hard: never releasable (wrong or missing basis); soft: releasable only with a written reason.
    # Every stored series is decoded once for the whole computation (concept 12.6: read once).
    decoded: dict = {}
    effective_e66: dict = {}
    readings, sources, hard, soft, splits, notes = _collect_official_for_period(
        db_path, period_start, period_end, decoded=decoded, effective_out=effective_e66,
    )
    resolver = EligibilityResolver(db_path)
    if resolver.contract_mode:
        # Conflicting data from before schema 18 (ADR-0009): never billed on a guess.
        for membership in memberships_needing_review(db_path):
            hard.append(
                f"Mitgliedschaft von {membership.participant_id} ist zu prüfen ({membership.review_note}). "
                "Unter „Checkliste“ kontrollieren, bei Bedarf korrigieren und bestätigen."
            )

    configured_meter_ids = {m.meter_id for m in list_meters(db_path)}
    meter_ids_with_data = sorted({r.meter_id for r in readings})

    # ── per-day eligibility and tariffs ──
    tariffs_by_day: dict[date, object] = {}
    eligible_by_day: dict[date, dict[str, str]] = {}
    excluded: dict[str, str] = {}
    unconfirmed: set[str] = set()
    days_without_tariff: list[date] = []
    for day in days:
        eligibility = resolver.for_day(day)
        eligible_by_day[day] = eligibility.meters
        unconfirmed |= eligibility.unconfirmed_participants
        tariff = get_tariff_for_date(db_path, day)
        tariffs_by_day[day] = tariff
        if tariff is None and eligibility.meters:
            days_without_tariff.append(day)

    billable: list[IntervalReading] = []
    present_slots: dict[str, set] = {}
    present_channels: dict[tuple[str, str], set] = {}
    for r in readings:
        day = _local_day(r.slot_start)
        if r.meter_id in eligible_by_day.get(day, {}) and tariffs_by_day.get(day) is not None:
            billable.append(r)
            present_slots.setdefault(r.meter_id, set()).add(r.slot_start)
            present_channels.setdefault((r.meter_id, r.direction), set()).add(r.slot_start)
        elif r.meter_id in configured_meter_ids:
            reason = resolver.for_day(day).excluded.get(r.meter_id, "an diesem Tag nicht abrechnungsberechtigt")
            excluded.setdefault(r.meter_id, reason)

    # ── quality gate ──
    # Completeness per CHANNEL: a consumer needs its import series, a producer its
    # export series, a prosumer/storage both — "no value" is never treated as 0 kWh.
    role_of = {m.meter_id: m.role for m in list_meters(db_path)}
    expected_slots: dict[str, int] = {}
    expected_days: dict[str, list[date]] = {}
    for day in days:
        if tariffs_by_day.get(day) is None:
            continue
        for meter_id in eligible_by_day[day]:
            expected_slots[meter_id] = expected_slots.get(meter_id, 0) + _slots_in_local_day(day)
            expected_days.setdefault(meter_id, []).append(day)
    for meter_id, expected in sorted(expected_slots.items()):
        for direction in _REQUIRED_CHANNELS.get(role_of.get(meter_id, ""), ("import", "export")):
            present = len(present_channels.get((meter_id, direction), ()))
            label = "Bezug" if direction == "import" else "Einspeisung"
            if present == 0:
                hard.append(f"Messpunkt {meter_id}: keine Messwerte für {label} im ganzen Zeitraum.")
            elif present < expected:
                # A missing value is never billed as a value: the quarter hour is left out for the whole LEG
                # (_incomplete_slots). Releasable only with a written reason (operator, 28.11.2026; until then
                # a hard issue, review 20.11.2026).
                missing = _missing_by_day(expected_days[meter_id], present_channels.get((meter_id, direction), ()))
                soft.append(
                    f"Messpunkt {meter_id} ({label}): {expected - present} von {expected} Viertelstunden ohne Messwert"
                    f" ({_where_missing(missing)}). Beim Netzbetreiber nachfordern oder Beitritt / bestätigten "
                    "LEG-Start prüfen."
                )
    incomplete_slots = _incomplete_slots(days, tariffs_by_day, eligible_by_day, role_of, billable)
    billed = [r for r in billable if r.slot_start not in incomplete_slots]
    if incomplete_slots:
        # The LEG energy of a left-out quarter hour, from whichever side is complete (received or supplied).
        sides: dict[datetime, list[Decimal]] = {}
        for r in billable:
            key = (r.meter_id, r.direction, r.slot_start)
            if r.slot_start in incomplete_slots and key in splits:
                side = sides.setdefault(r.slot_start, [Decimal(0), Decimal(0)])
                side[0 if r.direction == "import" else 1] += Decimal(str(splits[key].local_kwh))
        left_out_kwh = sum((max(received, supplied) for received, supplied in sides.values()), Decimal(0))
        # Without any value of the grid operator the LEG energy is unknown, not 0 (operator, 13.12.2026).
        unknown = len(incomplete_slots) - len(sides)
        if unknown == 0:
            amount = f"zusammen {left_out_kwh:.3f} kWh LEG-Energie"
        elif not sides:
            amount = "LEG-Energie unbekannt, der Netzbetreiber hat keine Werte geliefert"
        else:
            amount = f"mindestens {left_out_kwh:.3f} kWh LEG-Energie, für {unknown} Viertelstunde(n) unbekannt"
        missing: dict[date, int] = {}
        for slot in incomplete_slots:
            missing[_local_day(slot)] = missing.get(_local_day(slot), 0) + 1
        soft.append(
            f"Nicht abgerechnet: {len(incomplete_slots)} Viertelstunde(n) mit fehlenden Werten des Netzbetreibers "
            f"({_where_missing(missing)}), für alle Teilnehmer ({amount}). Freigabe nur mit Begründung."
        )
    if days_without_tariff:
        hard.append(
            f"Kein gültiger LEG-Preis für {len(days_without_tariff)} Tag(e) ab "
            f"{days_without_tariff[0].strftime('%d.%m.%Y')} — diese Tage wurden nicht abgerechnet."
        )
    unknown = sorted(set(meter_ids_with_data) - configured_meter_ids)
    if unknown:
        hard.append(f"Unbekannte Messpunkte in den Daten: {', '.join(unknown)}.")
    if resolver.contract_mode and resolver.community_confirmed_start is None:
        soft.append("Der vom Netzbetreiber bestätigte LEG-Start ist unter „Gemeinschaft“ nicht erfasst.")
    if unconfirmed:
        soft.append("Beitritt vom Netzbetreiber noch nicht bestätigt: " + ", ".join(sorted(unconfirmed)) + ".")
    storage_meters = sorted(m.meter_id for m in list_meters(db_path) if m.role == "storage" and m.meter_id in present_slots)
    if storage_meters:
        hard.append(
            "Speicher-Messpunkte (" + ", ".join(storage_meters) + "): die Mengenbegrenzung nach Art. 19h Abs. 4 "
            "StromVV wird von Shareomat noch nicht geprüft."
        )

    # ── settle per price and per assignment of the day ──
    # A group is the days with the same contract price and the same meter -> participant assignment; in a
    # month without a price or tenant change that is one group per price, as before schema 19.
    totals: dict[str, dict] = {}
    groups: dict[tuple, list[IntervalReading]] = {}
    group_tariff: dict[tuple, object] = {}
    group_owners: dict[tuple, dict[str, str]] = {}
    # The group key depends on the day only: built once per day, not once per value (P12: sorting the
    # whole assignment for each of the ~3 million values of 1000 participants took most of the preview).
    key_of_day: dict[date, tuple] = {}
    day_of_slot: dict[datetime, date] = {}
    for r in billed:
        day = day_of_slot.get(r.slot_start)
        if day is None:
            day = day_of_slot[r.slot_start] = _local_day(r.slot_start)
        key = key_of_day.get(day)
        if key is None:
            t, owners = tariffs_by_day[day], eligible_by_day[day]
            key = key_of_day[day] = (t.id, tuple(sorted(owners.items())))
            group_tariff[key] = t
            group_owners[key] = owners
        groups.setdefault(key, []).append(r)
    tariff_obj: dict[int, object] = {t.id: t for t in group_tariff.values()}

    meters_all = list_meters(db_path)
    meter_by_id = {m.meter_id: m for m in meters_all}
    participants_all = list_participants(db_path)
    start_dt, end_dt = _period_bounds(period_start, period_end)
    balance_fee, balance_rounding = Decimal(0), Decimal(0)
    per_meter: dict[tuple[str, str], list[Decimal]] = {}
    per_day: dict[tuple[str, date], list[Decimal]] = {}
    for key, group in groups.items():
        t, owners = group_tariff[key], group_owners[key]
        meters = [replace(meter_by_id[m], participant_id=p, active=True) for m, p in owners.items() if m in meter_by_id]
        config = replace(base_config, tariff=t, meters=meters, participants=participants_all)
        # Official SDAT data is already allocated by the grid operator: take it over, never distribute again.
        match_results = official_match_results(group, splits)
        records = compute_billing(match_results, config, start_dt, end_dt, source_files=[x.filename for x in sources])
        _accumulate_meters(match_results, owners, per_meter, per_day)
        group_fee, group_rounding = _balance_of_group(t, records)
        balance_fee += group_fee
        balance_rounding += group_rounding
        for rec in records:
            acc = totals.setdefault(rec.participant_id, {
                "label": rec.label, "local_received": 0.0, "local_cost": Decimal(0),
                "grid_import": 0.0, "grid_cost": 0.0, "local_supplied": 0.0, "grid_export": 0.0, "payout": Decimal(0),
            })
            acc["local_received"] += rec.local_received_kwh
            acc["local_cost"] += rec.local_cost_exact_chf          # exact Decimal, rounded once below
            acc["grid_import"] += rec.grid_import_kwh
            acc["grid_cost"] += rec.grid_cost_chf
            acc["local_supplied"] += rec.local_supplied_kwh
            acc["grid_export"] += rec.grid_export_kwh
            acc["payout"] += rec.producer_payout_exact_chf

    line_items: list[BillingLineItem] = []
    for pid in sorted(totals, key=lambda k: totals[k]["label"]):
        acc = totals[pid]
        local_amount = _shown4(acc["local_cost"])
        producer_credit = _shown4(acc["payout"])
        charge, credit = Decimal(0), Decimal(0)  # set by _allocate_cents below
        meter_results = [MeterResult(meter_id=m, local_received_kwh=v[0], grid_import_kwh=v[1],
                                     local_supplied_kwh=v[2], grid_export_kwh=v[3])
                         for (owner, m), v in sorted(per_meter.items()) if owner == pid]
        line_items.append(BillingLineItem(
            participant_id=pid,
            participant_label=acc["label"],
            meter_ids=[m.meter_id for m in meter_results],
            meters=meter_results,
            local_received_kwh=_round4(acc["local_received"]),
            local_amount_chf=local_amount,
            grid_import_kwh=_round4(acc["grid_import"]),
            grid_amount_chf=_round4(acc["grid_cost"]),
            local_supplied_kwh=_round4(acc["local_supplied"]),
            grid_export_kwh=_round4(acc["grid_export"]),
            producer_credit_chf=producer_credit,
            charge_chf=charge,
            credit_chf=credit,
            net_amount_chf=charge - credit,
            local_amount_exact_chf=acc["local_cost"],
            producer_credit_exact_chf=acc["payout"],
        ))
    _allocate_cents(line_items)

    # Energy clearing: every LEG kWh received was supplied by someone in the same quarter hour.
    received_total = sum(acc["local_received"] for acc in totals.values())
    supplied_total = sum(acc["local_supplied"] for acc in totals.values())
    basis_hard, basis_soft = _official_monthly_basis(db_path, period_start, period_end, billable, decoded,
                                                     effective_e66=effective_e66)
    hard.extend(basis_hard)
    soft.extend(basis_soft)
    hard.extend(_official_energy_outside_billing(readings, billable, splits))
    clearing_hard, clearing_notes = _official_clearing(billed, splits)
    hard.extend(clearing_hard)
    notes.extend(clearing_notes)
    # Money clearing (contract prices): Bezugspreis = Produzentenvergütung + Verwaltungsgebühr, so consumers pay
    # exactly the producers' credits plus the agreed fee — any other margin has no contractual basis.
    if resolver.contract_mode:
        for t in tariff_obj.values():
            if t.local_rate_chf_kwh != t.feed_in_rate_chf_kwh + t.admin_fee_chf_kwh:
                hard.append(
                    f"Tarif „{t.name}“: Bezugspreis ≠ Produzentenvergütung + Verwaltungsgebühr — "
                    "Differenz ohne vertragliche Grundlage."
                )

    # Nothing to bill is never a successful billing (e.g. no signed member yet).
    if received_total <= 0 or supplied_total <= 0:
        hard.append(
            "Keine abrechenbaren LEG-Mengen im Zeitraum — kein wirksam beigetretener Bezüger/Produzent mit "
            "zeitgleichen Messwerten (siehe „Nicht abgerechnet“)."
        )

    reference_tariff = next((t for t in tariffs_by_day.values() if t is not None), base_config.tariff)
    billed_slots: dict[tuple[str, date], set] = {}
    for r in billed:
        billed_slots.setdefault((r.meter_id, _local_day(r.slot_start)), set()).add(r.slot_start)
    meter_days: list[MeterDay] = []
    for day in days:
        if tariffs_by_day.get(day) is None:
            continue
        for meter_id in sorted(eligible_by_day.get(day, {})):
            received, grid_import, supplied, grid_export = per_day.get((meter_id, day), [Decimal(0)] * 4)
            meter_days.append(MeterDay(
                meter_id=meter_id, day=day, slot_count=_slots_in_local_day(day),
                billed_slot_count=len(billed_slots.get((meter_id, day), ())),
                import_kwh=received + grid_import, export_kwh=supplied + grid_export,
                local_received_kwh=received, local_supplied_kwh=supplied,
                grid_import_kwh=grid_import, grid_export_kwh=grid_export,
            ))
    availability = DataAvailability(
        meters_with_data=[m for m in meter_ids_with_data if m in configured_meter_ids],
        meters_missing_data=sorted(m for m in expected_slots if m not in present_slots),
        unknown_meter_ids=unknown,
        reading_count=len(readings),
        sources=sources,
        blocking_issues=hard + soft,
        hard_issues=hard,
        excluded=excluded,
        notes=notes,
    )
    tariff_names = sorted({t.name for t in tariff_obj.values()}) or [reference_tariff.name]
    return BillingPreview(
        period_start=period_start,
        period_end=period_end,
        availability=availability,
        price_label=" / ".join(tariff_names),
        line_items=line_items,
        prices=_price_sections(days, tariffs_by_day),
        meter_days=meter_days,
        money=MoneyBalance(
            consumers=sum((acc["local_cost"] for acc in totals.values()), Decimal(0)),
            producers=sum((acc["payout"] for acc in totals.values()), Decimal(0)),
            admin_fee=balance_fee,
            rounding=balance_rounding,
        ),
    )


# ── Persistence ──────────────────────────────────────────────────────────────


def _optional_text(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


def _leg(conn: sqlite3.Connection) -> int:
    """Internal id of the current LEG; -1 (matches nothing) on a fresh install."""
    from shareomat.database.community import current_community_row_id
    leg = current_community_row_id(conn)
    return leg if leg is not None else -1


_RUN_SELECT = """
    SELECT billing_runs.*, billing_periods.period_start AS bp_start,
           billing_periods.period_end AS bp_end, billing_periods.label AS bp_label
    FROM billing_runs
    JOIN billing_periods ON billing_periods.id = billing_runs.billing_period_id
"""


def _slots_of_local_day(day: date) -> list[datetime]:
    """UTC starts of all quarter hours of a local day (92 / 96 / 100 with the DST changes)."""
    start, _ = _period_bounds(day, day)
    return [start + timedelta(minutes=SLOT_MINUTES * i) for i in range(_slots_in_local_day(day))]


def _incomplete_slots(days, tariffs_by_day, eligible_by_day, role_of, billable) -> set[datetime]:
    """Quarter hours in which an eligible meter lacks a required value of the grid operator.

    Decision of the operator (28.11.2026): such a quarter hour is not billed, for the whole LEG.
    Leaving out only the meter without a value would credit producers for LEG energy nobody pays
    for (the money balance, B28, would refuse the documents). Release needs a written reason.
    """
    present: dict[datetime, set[tuple[str, str]]] = {}
    for r in billable:
        present.setdefault(r.slot_start, set()).add((r.meter_id, r.direction))
    incomplete: set[datetime] = set()
    for day in days:
        meters = eligible_by_day.get(day) or {}
        if tariffs_by_day.get(day) is None or not meters:
            continue
        required = {(m, d) for m in meters for d in _REQUIRED_CHANNELS.get(role_of.get(m, ""), ("import", "export"))}
        for slot in _slots_of_local_day(day):
            if not required <= present.get(slot, set()):
                incomplete.add(slot)
    return incomplete


def _official_clearing(billable, splits) -> tuple[list[str], list[str]]:
    """Energy clearing per quarter hour for the official split: (hard issues, notes).

    Every LEG kWh received must have been supplied in the same quarter hour.
    The grid operator rounds each meter's LEG share to 0.001 kWh on its own,
    so the sums of a quarter hour may differ by up to half a digit per rounded
    value (n values -> at most n x 0.0005 kWh). Within that it is rounding and
    only noted; beyond it the data does not add up and blocks.
    """
    per_slot: dict[datetime, list] = {}
    for r in billable:
        split = splits.get((r.meter_id, r.direction, r.slot_start))
        if split is None or not split.local_kwh:
            continue
        entry = per_slot.setdefault(r.slot_start, [Decimal(0), Decimal(0), 0])
        amount = Decimal(str(split.local_kwh))
        if r.direction == "import":
            entry[0] += amount
        else:
            entry[1] += amount
        entry[2] += 1
    rounded_slots, rounded_kwh, off_slots, off_kwh = 0, Decimal(0), 0, Decimal(0)
    for received, supplied, values in per_slot.values():
        difference = received - supplied
        if not difference:
            continue
        if abs(difference) <= _SDAT_RESOLUTION_KWH / 2 * values:
            rounded_slots += 1
            rounded_kwh += difference
        else:
            off_slots += 1
            off_kwh += difference
    hard = []
    if off_slots:
        hard.append(
            f"Energie-Clearing stimmt nicht: in {off_slots} Viertelstunde(n) weicht die bezogene von der gelieferten "
            f"LEG-Energie ab (zusammen {off_kwh:+.3f} kWh, mehr als Rundung)."
        )
    notes = []
    if rounded_slots:
        notes.append(
            f"Energie-Clearing: in {rounded_slots} Viertelstunde(n) Rundungsdifferenz des Netzbetreibers "
            f"(zusammen {rounded_kwh:+.3f} kWh). Abgerechnet werden die Werte des Netzbetreibers."
        )
    return hard, notes


def _month_parts(period_start: date, period_end: date) -> list[tuple[date, date]]:
    """The period cut at month ends: [(first day, last day), ...] (local days)."""
    parts = []
    day = period_start
    while day <= period_end:
        month_end = date(day.year + (day.month == 12), day.month % 12 + 1, 1) - timedelta(days=1)
        last = min(month_end, period_end)
        parts.append((day, last))
        day = last + timedelta(days=1)
    return parts


def _official_monthly_basis(db_path: Path, period_start: date, period_end: date, billable,
                            decoded: dict | None = None,
                            effective_e66: dict | None = None) -> tuple[list[str], list[str]]:
    """(hard, soft): bill official data only from the grid operator's monthly delivery.

    The grid operator sends non-plausibilised values daily (information only)
    and the plausibilised month by the 5th working day (VSE SDAT-CH process
    1.12). EBL's daily deliveries carry no quality code (O6), so the month is
    recognised by a delivery whose report period covers the whole calendar
    month (sdat_store.covering_documents - assumption until the first real
    monthly delivery). Soft (release with a written reason, ADR-0034): no such
    delivery - then the newest daily values are billed. Hard: a monthly
    delivery exists but a billed value is only in daily deliveries. Soft: a
    later daily delivery differs from the monthly value (the newer value would
    be billed - clarify with the grid operator).
    """
    from shareomat.database.sdat_store import covering_documents, load_official_values

    direction_of = {"import": "consumption", "export": "production"}
    wanted = {(r.meter_id.strip().upper(), direction_of[r.direction], r.slot_start) for r in billable}
    hard: list[str] = []
    soft: list[str] = []
    for first, last in _month_parts(period_start, period_end):
        start_dt, end_dt = _period_bounds(first, last)
        if not any(start_dt <= slot < end_dt for _, _, slot in wanted):
            continue
        span = f"{first.strftime('%d.%m.')}–{last.strftime('%d.%m.%Y')}"
        # The delivery must cover the whole calendar month - a daily one (5 days) never does,
        # even when the billing period itself is only a few days long.
        month_last = date(first.year + (first.month == 12), first.month % 12 + 1, 1) - timedelta(days=1)
        covering = covering_documents(db_path, *_period_bounds(first.replace(day=1), month_last))
        if not covering:
            # Operator, 13.12.2026: EBL sent no monthly E66 for November 2026 and did not answer; bill with the
            # daily deliveries, confirmed with a written reason (ADR-0034). Until 0.6.60 a hard issue.
            soft.append(
                f"Datenquelle SDAT: Für {first.strftime('%m.%Y')} liegt keine Monatslieferung des "
                "Netzbetreibers vor (eine Lieferung für den ganzen Monat, um den 5. Arbeitstag des Folgemonats). "
                "Abgerechnet wird mit dem neuesten Stand der Tageslieferungen; diese sind nach VSE nicht "
                "plausibilisiert. Freigabe nur mit Begründung. Kommen später andere Werte, meldet Shareomat das."
            )
            continue
        if effective_e66 is not None:
            # The values of the whole period, already read by the billing: the rule works per
            # (point, direction, type, quarter hour), so this part is exactly their subset.
            effective = {key: value for key, value in effective_e66.items() if start_dt <= key[3] < end_dt}
        else:
            effective = load_official_values(db_path, start_dt, end_dt, decoded=decoded).values
        # Only billed values that do not come from the monthly delivery need comparing with it; when
        # there are none (the normal case) the monthly delivery is not read a second time (P12).
        from_daily = [(key, value) for key, value in effective.items()
                      if value.sha256 not in covering and (key[0].strip().upper(), key[1], key[3]) in wanted]
        monthly = (load_official_values(db_path, start_dt, end_dt, documents=covering, decoded=decoded).values
                   if from_daily else {})
        only_daily: dict[str, int] = {}
        differing = 0
        for key, value in from_daily:
            point = key[0]
            base = monthly.get(key)
            if base is None:
                only_daily[point] = only_daily.get(point, 0) + 1
            elif base.value != value.value:
                differing += 1
        for point, count in sorted(only_daily.items()):
            hard.append(f"Messpunkt {point}: {count} Wert(e) in {span} nur aus Tageslieferungen, nicht in der "
                        "Monatslieferung des Netzbetreibers.")
        if differing:
            soft.append(f"{differing} Wert(e) in {span} aus einer Tageslieferung, die nach der Monatslieferung kam "
                        "und von ihr abweicht. Abgerechnet würde der neuere Wert; beim Netzbetreiber klären.")
    return hard, soft


def _official_energy_outside_billing(readings, billable, splits) -> list[str]:
    """LEG energy the grid operator allocated to meters Shareomat does not bill on that day.

    With the internal allocation such meters are simply left out of the
    distribution. With the official split they cannot be: the grid operator
    already gave them their share, so billing only the others would charge
    or credit energy that was allocated elsewhere. Never silently.
    """
    billed = {(r.meter_id, r.direction, r.slot_start) for r in billable}
    outside: dict[str, float] = {}
    for r in readings:
        key = (r.meter_id, r.direction, r.slot_start)
        if key not in billed and key in splits and splits[key].local_kwh > 0:
            outside[r.meter_id] = outside.get(r.meter_id, 0.0) + splits[key].local_kwh
    return [
        f"Messpunkt {meter_id}: {kwh:.3f} kWh LEG-Energie laut Netzbetreiber, aber an diesen Tagen in Shareomat "
        "nicht abrechnungsberechtigt (Beitritt/Vertrag/LEG-Preis prüfen)."
        for meter_id, kwh in sorted(outside.items())
    ]


def _differs_from_released(db_path: Path, run: BillingRun, current: BillingPreview) -> bool:
    """Whether a recomputation no longer gives what the run released.

    Runs computed with schema 19 compare the full fingerprint. Runs taken over
    from schema 18 (fingerprint version 1, other meter lists and no per-meter
    values) compare what each participant was billed and the source files.
    """
    if run.fingerprint_version == FINGERPRINT_VERSION:
        return _result_fingerprint(current) != run.result_fingerprint
    stored = get_billing_run(db_path, run.id)
    return (_line_values(stored.line_items) != _line_values(current.line_items)
            or sorted(s.sha256 for s in stored.sources) != sorted(s.sha256 for s in current.availability.sources))


def _notice_label(run: BillingRun) -> str:
    return run.period_label or f"{run.period_start} – {run.period_end}"


def new_data_correction_notice(run: BillingRun) -> str:
    """Dashboard notice: new official data would change this released run (main.py, after an import)."""
    return (f"Freigegebene Abrechnung {_notice_label(run)} weicht von neu importierten offiziellen SDAT-Daten ab. "
            "Sie bleibt unverändert – bitte prüfen, ob eine Korrekturabrechnung nötig ist.")


def participant_correction_notice(run: BillingRun) -> str:
    """Dashboard notice: corrected participant data would change this released run (contract page)."""
    return (f"Freigegebene Abrechnung {_notice_label(run)} würde nach einer Korrektur bei den Teilnehmerdaten "
            "anders ausfallen. Sie bleibt unverändert – bitte prüfen, ob eine Korrekturabrechnung nötig ist.")


def correction_notices(run: BillingRun) -> tuple[str, str]:
    """Both notices of a run; cancelling the run removes them, nothing is left to check (0.6.66)."""
    return new_data_correction_notice(run), participant_correction_notice(run)


def released_runs_needing_review(db_path: Path, runtime: RuntimeConfig, start: datetime, end: datetime) -> list[BillingRun]:
    """Released runs overlapping [start, end) whose recomputation no longer gives the released result.

    Called after new official data was imported. A released run is never
    changed (ADR-0001); the operator gets a notice to check for a correction
    billing instead.
    """
    affected = []
    for run in list_billing_runs(db_path):
        if run.status != BILLING_STATUS_RELEASED or run.period_start is None or not run.result_fingerprint:
            continue
        run_start, run_end = _period_bounds(run.period_start, run.period_end)
        if run_end <= start or end <= run_start:
            continue
        try:
            current = compute_billing_preview(db_path, runtime, run.period_start, run.period_end)
        except IncompleteConfigError:
            affected.append(run)
            continue
        if _differs_from_released(db_path, run, current):
            affected.append(run)
    return affected


def released_runs_differing(db_path: Path, runtime: RuntimeConfig, run_ids: list[int]) -> list[BillingRun]:
    """Of the given released runs, those whose recomputation no longer gives the released result.

    Used after a correction of participant data. A released run is never
    changed (ADR-0001); the caller shows the notice to check for a
    correction billing. Any data source.
    """
    wanted = set(run_ids)
    differing = []
    for run in list_billing_runs(db_path):
        if run.id not in wanted or run.status != BILLING_STATUS_RELEASED or not run.result_fingerprint:
            continue
        try:
            current = compute_billing_preview(db_path, runtime, run.period_start, run.period_end)
        except IncompleteConfigError:
            differing.append(run)
            continue
        if _differs_from_released(db_path, run, current):
            differing.append(run)
    return differing


def _load_issues(raw: str) -> tuple[list[str], list[str]]:
    """(hard, soft) from the stored JSON; runs saved before the split stored a plain list (all soft)."""
    if not raw:
        return [], []
    data = json.loads(raw)
    if isinstance(data, list):
        return [], data
    return data.get("hard", []), data.get("soft", [])


def _load_notes(raw: str) -> list[str]:
    """Notes (never blocking) stored with the run; runs saved before 0.6.22 have none."""
    data = json.loads(raw) if raw else {}
    return data.get("notes", []) if isinstance(data, dict) else []


def _load_money(row) -> MoneyBalance | None:
    """The stored exact money totals, or None for a run saved before 0.6.31."""
    values = [row[c] for c in ("money_consumers_chf", "money_producers_chf", "money_admin_fee_chf", "money_rounding_chf")]
    if not all(values):
        return None
    return MoneyBalance(*(Decimal(v) for v in values))


def _optional_decimal(value) -> Decimal | None:
    return Decimal(value) if value is not None else None


def _run_prices(conn: sqlite3.Connection, run_id: int) -> list[RunPrice]:
    rows = conn.execute(
        "SELECT p.*, v.version AS version_number FROM billing_run_prices p "
        "JOIN contract_versions v ON v.id = p.contract_version_id WHERE p.billing_run_id = ? ORDER BY p.valid_from",
        (run_id,)).fetchall()
    return [RunPrice(
        contract_version_id=r["contract_version_id"], valid_from=str_to_date(r["valid_from"]),
        valid_until=str_to_date(r["valid_until"]), local_rate_chf_kwh=Decimal(r["local_rate_chf_kwh"]),
        feed_in_rate_chf_kwh=Decimal(r["feed_in_rate_chf_kwh"]), admin_fee_chf_kwh=Decimal(r["admin_fee_chf_kwh"]),
        rate_mode=r["rate_mode"], local_rate_nt_chf_kwh=_optional_decimal(r["local_rate_nt_chf_kwh"]),
        feed_in_rate_nt_chf_kwh=_optional_decimal(r["feed_in_rate_nt_chf_kwh"]),
        label=f"Vertrag v{r['version_number']}",
    ) for r in rows]


def _row_to_run(row, prices: list[RunPrice] | None = None) -> BillingRun:
    return BillingRun(
        id=row["id"],
        billing_period_id=row["billing_period_id"],
        version=row["version"],
        status=row["status"],
        community_id=row["community_ref_snapshot"],
        community_name=row["community_name_snapshot"],
        price_label=row["price_label"],
        prices=prices or [],
        fingerprint_version=row["fingerprint_version"],
        participant_count=row["participant_count"],
        total_local_kwh=Decimal(row["total_local_kwh"]),
        total_leg_amount_chf=Decimal(row["total_leg_amount_chf"]),
        total_grid_kwh=Decimal(row["total_grid_kwh"]),
        total_grid_amount_chf=Decimal(row["total_grid_amount_chf"]),
        computed_at=datetime.fromisoformat(row["computed_at"]),
        released_at=datetime.fromisoformat(row["released_at"]) if row["released_at"] else None,
        total_producer_credit_chf=Decimal(row["total_producer_credit_chf"]),
        quality_issues=_load_issues(row["quality_issues"])[0] + _load_issues(row["quality_issues"])[1],
        hard_issues=_load_issues(row["quality_issues"])[0],
        notes=_load_notes(row["quality_issues"]),
        result_fingerprint=row["result_fingerprint"],
        release_override_reason=row["release_override_reason"],
        money=_load_money(row),
        period_start=str_to_date(row["bp_start"]),
        period_end=str_to_date(row["bp_end"]),
        period_label=row["bp_label"] or "",
    )


@contextmanager
def _workflow_transaction(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Commit status and audit together; translate only SQLite lock conflicts."""
    try:
        with connect(db_path) as conn:
            with conn:
                yield conn
    except sqlite3.OperationalError as exc:
        if (getattr(exc, "sqlite_errorcode", 0) & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise BillingWorkflowError(
                "Datenbank ist vorübergehend gesperrt — bitte den Vorgang erneut versuchen."
            ) from exc
        raise


def save_draft(db_path: Path, preview: BillingPreview, *, unless: tuple[str, ...] = ()) -> BillingRun:
    """Persist a computed preview as a new draft BillingRun (a new version if the period already has runs).

    `unless`: refuse when a run with one of these statuses already shares a day (the automation never
    creates a second draft); checked under the write lock.
    """
    now = now_iso()
    with connect(db_path) as conn:
        with conn:
            if unless:
                conn.execute("BEGIN IMMEDIATE")
                if conn.execute(
                        _RUN_SELECT + f" WHERE billing_runs.community_id = ? AND billing_runs.status IN "
                        f"({', '.join('?' * len(unless))}) AND billing_periods.period_start <= ? "
                        "AND billing_periods.period_end >= ?",
                        (_leg(conn), *unless, date_to_str(preview.period_end),
                         date_to_str(preview.period_start))).fetchone() is not None:
                    raise BillingWorkflowError("Für diese Tage gibt es schon eine Abrechnung.")
            community_row_id = ensure_community_row_id(conn)
            community_row = conn.execute(
                "SELECT community_ref, name FROM communities WHERE id = ?", (community_row_id,),
            ).fetchone()

            period_row = conn.execute(
                "SELECT id FROM billing_periods WHERE community_id = ? AND period_start = ? AND period_end = ?",
                (community_row_id, date_to_str(preview.period_start), date_to_str(preview.period_end)),
            ).fetchone()
            if period_row:
                period_id = period_row["id"]
            else:
                cursor = conn.execute(
                    "INSERT INTO billing_periods (community_id, period_start, period_end, label, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (community_row_id, date_to_str(preview.period_start), date_to_str(preview.period_end), "", now),
                )
                period_id = cursor.lastrowid

            version = conn.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM billing_runs WHERE billing_period_id = ?",
                (period_id,),
            ).fetchone()["v"]

            cursor = conn.execute(
                """
                INSERT INTO billing_runs
                    (community_id, billing_period_id, version, status, community_ref_snapshot,
                     community_name_snapshot, price_label, participant_count,
                     total_local_kwh, total_leg_amount_chf, total_grid_kwh, total_grid_amount_chf,
                     total_producer_credit_chf, quality_issues, result_fingerprint, fingerprint_version,
                     computed_at, created_at, updated_at,
                     money_consumers_chf, money_producers_chf, money_admin_fee_chf, money_rounding_chf)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    community_row_id, period_id, version, BILLING_STATUS_DRAFT,
                    community_row["community_ref"], community_row["name"], preview.price_label,
                    len(preview.line_items),
                    str(preview.total_local_kwh), str(preview.total_leg_amount_chf),
                    str(preview.total_grid_kwh), str(preview.total_grid_amount_chf),
                    str(preview.total_producer_credit_chf),
                    json.dumps({
                        "hard": preview.availability.hard_issues,
                        "soft": [i for i in preview.availability.blocking_issues
                                 if i not in preview.availability.hard_issues],
                        "notes": preview.availability.notes,     # e.g. rounding of the grid operator
                    }, ensure_ascii=False),
                    _result_fingerprint(preview), FINGERPRINT_VERSION,
                    now, now, now,
                    *((str(preview.money.consumers), str(preview.money.producers), str(preview.money.admin_fee),
                       str(preview.money.rounding)) if preview.money else ("", "", "", "")),
                ),
            )
            run_id = cursor.lastrowid

            for price in preview.prices:
                conn.execute(
                    """
                    INSERT INTO billing_run_prices (community_id, billing_run_id, contract_version_id, valid_from,
                        valid_until, local_rate_chf_kwh, local_rate_nt_chf_kwh, feed_in_rate_chf_kwh,
                        feed_in_rate_nt_chf_kwh, admin_fee_chf_kwh, rate_mode)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (community_row_id, run_id, price.contract_version_id, date_to_str(price.valid_from),
                     date_to_str(price.valid_until), str(price.local_rate_chf_kwh),
                     _optional_text(price.local_rate_nt_chf_kwh), str(price.feed_in_rate_chf_kwh),
                     _optional_text(price.feed_in_rate_nt_chf_kwh), str(price.admin_fee_chf_kwh), price.rate_mode),
                )

            meter_row_ids = {r["mpid"]: r["id"] for r in conn.execute(
                "SELECT id, mpid FROM meters WHERE community_id = ?", (community_row_id,))}
            for item in preview.line_items:
                person = conn.execute(
                    "SELECT id, label, email, address_line, postal_code, city FROM participants "
                    "WHERE community_id = ? AND participant_code = ?",
                    (community_row_id, item.participant_id),
                ).fetchone()
                recipient = ""
                if person:
                    recipient = json.dumps({k: person[k] for k in ("label", "email", "address_line", "postal_code", "city")},
                                           ensure_ascii=False)
                record_id = conn.execute(
                    """
                    INSERT INTO billing_records
                        (billing_run_id, participant_id, participant_code_snapshot, participant_label,
                         local_received_kwh, local_amount_chf, grid_import_kwh, grid_amount_chf,
                         local_supplied_kwh, grid_export_kwh, producer_credit_chf, charge_chf, credit_chf,
                         net_amount_chf, recipient_snapshot, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id, person["id"] if person else None, item.participant_id, item.participant_label,
                        str(item.local_received_kwh), str(item.local_amount_chf),
                        str(item.grid_import_kwh), str(item.grid_amount_chf),
                        str(item.local_supplied_kwh), str(item.grid_export_kwh),
                        str(item.producer_credit_chf), str(item.charge_chf), str(item.credit_chf),
                        str(item.net_amount_chf), recipient, now,
                    ),
                ).lastrowid
                for meter in item.meters:
                    conn.execute(
                        "INSERT INTO billing_record_meters (billing_record_id, meter_id, mpid_snapshot, "
                        "local_received_kwh, grid_import_kwh, local_supplied_kwh, grid_export_kwh) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (record_id, meter_row_ids.get(meter.meter_id), meter.meter_id,
                         _optional_text(meter.local_received_kwh), _optional_text(meter.grid_import_kwh),
                         _optional_text(meter.local_supplied_kwh), _optional_text(meter.grid_export_kwh)),
                    )

            for day in preview.meter_days:
                conn.execute(
                    """
                    INSERT INTO billing_meter_days (billing_run_id, meter_id, mpid_snapshot, day, slot_count,
                        billed_slot_count, import_kwh, export_kwh, local_received_kwh, local_supplied_kwh,
                        grid_import_kwh, grid_export_kwh)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, meter_row_ids[day.meter_id], day.meter_id, date_to_str(day.day), day.slot_count,
                     day.billed_slot_count, str(day.import_kwh), str(day.export_kwh), str(day.local_received_kwh),
                     str(day.local_supplied_kwh), str(day.grid_import_kwh), str(day.grid_export_kwh)),
                )

            for src in preview.availability.sources:
                conn.execute(
                    "INSERT INTO billing_sources (billing_run_id, filename, sha256, origin, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (run_id, src.filename, src.sha256, src.origin, now),
                )

    logger.info(
        "Billing: saved draft run %d (period %s..%s, version %d, %d participant(s))",
        run_id, preview.period_start, preview.period_end, version, len(preview.line_items),
    )
    return get_billing_run(db_path, run_id).run


def _released_overlaps(conn: sqlite3.Connection, start: str, end: str, *, exclude_id: int | None) -> list[sqlite3.Row]:
    """Released runs of the LEG that share at least one day with [start, end] (ISO dates, inclusive)."""
    return conn.execute(
        _RUN_SELECT + " WHERE billing_runs.community_id = ? AND billing_runs.status = ? AND billing_runs.id IS NOT ? "
        "AND billing_periods.period_start <= ? AND billing_periods.period_end >= ? ORDER BY billing_runs.id",
        (_leg(conn), BILLING_STATUS_RELEASED, exclude_id, end, start)).fetchall()


def _metering_writer(db_path: Path) -> sqlite3.Connection:
    """metering.db reserved for writing, so no SDAT delivery can slip in between check and release."""
    from shareomat.database.metering import init_metering_db, metering_db_path

    path = metering_db_path(db_path)
    init_metering_db(path)
    conn = sqlite3.connect(path, timeout=5, isolation_level=None)
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("BEGIN IMMEDIATE")
    return conn


def _basis_revisions(conn: sqlite3.Connection, db_path: Path,
                     metering: sqlite3.Connection | None = None) -> tuple[int, tuple[str, int]]:
    """(data revision of the LEG, (its CommunityID, metering revision of that CommunityID)), see release_billing_run.

    Per LEG since P8d: only deliveries of this LEG's CommunityID count (sdat_store.leg_metering_revision);
    without one yet, every delivery does.
    """
    from shareomat.database.sdat_store import leg_metering_revision

    row = conn.execute("SELECT data_revision FROM communities WHERE id = ?", (_leg(conn),)).fetchone()
    data_revision = row["data_revision"] if row else 0
    return data_revision, leg_metering_revision(db_path, metering)


def release_billing_run(
    db_path: Path, run_id: int, *, override_reason: str = "", runtime: RuntimeConfig | None = None,
) -> BillingRun:
    """Release a draft — from this point its billing_records are permanently immutable.

    Hard issues (wrong or missing basis: nothing billable, missing or
    contradictory official values, unknown meters, clearing errors,
    unsupported storage) can never be released. Soft issues (substitute
    values, missing grid-operator confirmations) need a written reason,
    stored on the run and in the audit log. A run that shares a day with
    another released run of the LEG is always refused (ADR-0030). With `runtime`, the period is
    recomputed first and the release refused if anything changed since the
    draft was saved.

    Guard against changes during that recomputation (ADR-0012 pt. 7, B18):
    two revision counters, communities.data_revision (raised by triggers on
    every change the billing of this LEG depends on) and the metering
    revision in metering.db (every stored SDAT document).
    They are read before the recomputation and again while shareomat.db and
    metering.db are both reserved for writing; any difference refuses the
    release. Logins, documents, other LEGs and forecasts don't interfere.
    """
    metering = None
    try:
        with _workflow_transaction(db_path) as conn:
            revisions = _basis_revisions(conn, db_path)
            draft = get_billing_run(db_path, run_id).run
            recomputed = False
            if runtime is not None and draft.status == BILLING_STATUS_DRAFT \
                    and draft.fingerprint_version != FINGERPRINT_VERSION:
                raise BillingWorkflowError(
                    "Dieser Entwurf wurde vor dem Umbau (Schema 19) berechnet — bitte den Zeitraum neu berechnen und "
                    "als neuen Entwurf speichern."
                )
            if runtime is not None and draft.status == BILLING_STATUS_DRAFT and draft.result_fingerprint:
                recomputed = True
                try:
                    current = compute_billing_preview(
                        db_path, runtime, draft.period_start, draft.period_end,
                    )
                except IncompleteConfigError as exc:
                    raise BillingWorkflowError(
                        "Die Berechnungsgrundlage ist nicht mehr vollständig — bitte Einrichtung prüfen und neu "
                        "berechnen."
                    ) from exc
                if _result_fingerprint(current) != draft.result_fingerprint:
                    raise BillingWorkflowError(
                        "Seit dem Speichern des Entwurfs haben sich Messdaten, Mitgliedschaften oder Tarife geändert — "
                        "bitte den Zeitraum neu berechnen und als neuen Entwurf speichern."
                    )
            conn.execute("BEGIN IMMEDIATE")
            if recomputed:
                metering = _metering_writer(db_path)
                if _basis_revisions(conn, db_path, metering) != revisions:
                    raise BillingWorkflowError(
                        "Die Datenbank hat sich während der Freigabe geändert — bitte erneut prüfen und freigeben."
                    )
            row = conn.execute("SELECT status, quality_issues FROM billing_runs WHERE id = ? AND community_id = ?",
                               (run_id, _leg(conn))).fetchone()
            if row is None:
                raise BillingWorkflowError(f"Abrechnung {run_id} wurde nicht gefunden.")
            if row["status"] != BILLING_STATUS_DRAFT:
                raise BillingWorkflowError(
                    f"Nur Entwürfe können freigegeben werden (aktueller Status: {row['status']})."
                )
            # A day is billed once (ADR-0030). Under the write lock, so two releases can't both pass.
            overlaps = _released_overlaps(conn, date_to_str(draft.period_start), date_to_str(draft.period_end),
                                          exclude_id=run_id)
            if overlaps:
                raise BillingWorkflowError("Freigabe nicht möglich — "
                                           + overlap_text([_row_to_run(r) for r in overlaps]))
            hard_issues, soft_issues = _load_issues(row["quality_issues"])
            if hard_issues:
                raise BillingWorkflowError(
                    "Freigabe nicht möglich — nicht übersteuerbare Fehler: " + " ".join(hard_issues[:3])
                    + (" …" if len(hard_issues) > 3 else "")
                )
            issues = soft_issues
            reason = override_reason.strip()
            if issues and not reason:
                raise BillingWorkflowError(
                    f"Freigabe gesperrt — {len(issues)} offene Prüfpunkt(e): " + " ".join(issues[:3])
                    + (" …" if len(issues) > 3 else "")
                    + " Daten ergänzen und neu berechnen, oder mit schriftlicher Begründung freigeben."
                )
            now = now_iso()
            updated = conn.execute(
                "UPDATE billing_runs SET status = ?, released_at = ?, release_override_reason = ?, updated_at = ? "
                "WHERE id = ? AND status = ?",
                (BILLING_STATUS_RELEASED, now, reason if issues else "", now, run_id, BILLING_STATUS_DRAFT),
            )
            if updated.rowcount != 1:
                raise BillingWorkflowError("Freigabe nicht möglich — der Status wurde zwischenzeitlich geändert.")
            record_event(conn, "billing_run", run_id, "released",
                         f"trotz {len(issues)} Prüfpunkt(en), Begründung: {reason}" if issues else "Prüfungen bestanden")
    finally:
        if metering is not None:          # released only after shareomat.db committed (or rolled back)
            metering.execute("ROLLBACK")
            metering.close()
    logger.info("Billing: released run %d", run_id)
    return get_billing_run(db_path, run_id).run


def cancel_billing_run(db_path: Path, run_id: int) -> BillingRun:
    """Cancel a draft or a released run. Never edits billing_records — only the status changes.

    Takes the write lock before checking for issued documents, so it can't
    interleave with shareomat.database.invoicing.issue_documents.
    """
    with _workflow_transaction(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM billing_runs WHERE id = ? AND community_id = ?",
                           (run_id, _leg(conn))).fetchone()
        if row is None:
            raise BillingWorkflowError(f"Abrechnung {run_id} wurde nicht gefunden.")
        if row["status"] == BILLING_STATUS_CANCELLED:
            raise BillingWorkflowError("Abrechnung ist bereits storniert.")
        if row["status"] not in (BILLING_STATUS_DRAFT, BILLING_STATUS_RELEASED):
            raise BillingWorkflowError("Nur Entwürfe und freigegebene Abrechnungen können storniert werden.")
        issued = conn.execute(
            "SELECT COUNT(*) FROM billing_documents WHERE billing_run_id = ? AND status != 'cancelled'", (run_id,)
        ).fetchone()[0]
        if issued:
            raise BillingWorkflowError(
                f"Zu dieser Abrechnung sind {issued} Rechnung(en)/Gutschrift(en) erstellt — "
                "zuerst die Belege stornieren (nur ohne gebuchte Zahlungen möglich)."
            )
        now = now_iso()
        updated = conn.execute(
            "UPDATE billing_runs SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
            (BILLING_STATUS_CANCELLED, now, run_id, row["status"]),
        )
        if updated.rowcount != 1:
            raise BillingWorkflowError("Stornierung nicht möglich — der Status wurde zwischenzeitlich geändert.")
    logger.info("Billing: cancelled run %d", run_id)
    return get_billing_run(db_path, run_id).run


def delete_discarded_draft(db_path: Path, run_id: int) -> None:
    """Delete a discarded draft (cancelled, never released) with everything stored for it.

    Operator, 13.12.2026: discarded drafts interest nobody and must not pile up. A run that was ever
    released stays, cancelled or not; it never had a document if it was never released, but that is
    checked as well. The audit log keeps an entry. Afterwards the month counts as open again: the
    automation may draft it anew (until then a cancelled month stayed the operator's).
    """
    with _workflow_transaction(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT r.status, r.released_at, r.version, p.period_start, p.period_end "
                           "FROM billing_runs r JOIN billing_periods p ON p.id = r.billing_period_id "
                           "WHERE r.id = ? AND r.community_id = ?", (run_id, _leg(conn))).fetchone()
        if row is None:
            raise BillingWorkflowError(f"Abrechnung {run_id} wurde nicht gefunden.")
        if row["status"] != BILLING_STATUS_CANCELLED or row["released_at"]:
            raise BillingWorkflowError("Nur verworfene Entwürfe lassen sich löschen — eine Abrechnung, die je "
                                       "freigegeben war, bleibt erhalten.")
        if conn.execute("SELECT 1 FROM billing_documents WHERE billing_run_id = ? LIMIT 1", (run_id,)).fetchone():
            raise BillingWorkflowError("Zu dieser Abrechnung gibt es Belege — sie bleibt erhalten.")
        conn.execute("DELETE FROM billing_record_meters WHERE billing_record_id IN "
                     "(SELECT id FROM billing_records WHERE billing_run_id = ?)", (run_id,))
        for table in ("billing_records", "billing_meter_days", "billing_sources", "billing_run_prices"):
            conn.execute(f"DELETE FROM {table} WHERE billing_run_id = ?", (run_id,))
        conn.execute("DELETE FROM billing_runs WHERE id = ?", (run_id,))
        record_event(conn, "billing_run", run_id, "deleted",
                     f"verworfener Entwurf {row['period_start']}..{row['period_end']} Version {row['version']}")
    logger.info("Billing: deleted discarded draft %d", run_id)


def money_balance_problems(run: BillingRun, items: list[BillingLineItem]) -> list[str]:
    """Why the money of a run does not balance (empty = it does); checked before documents are issued.

    Exact checks, no tolerance and no balancing entry (B28, 0.6.31):
      * every line: net = charge - credit;
      * the charges add up to the commercially rounded sum of the exact consumer amounts, the credits to
        that of the exact producer amounts (that is how _allocate_cents distributes the cents);
      * consumer amounts - producer amounts = admin fee + grid-operator rounding, exactly (MoneyBalance).
    With an admin fee the invoices are therefore higher than the credits by the (rounded) fee; without
    fee and with an exact energy clearing both sides are equal, as before.

    Runs saved before 0.6.31 have no stored balance: for them the old rule (charges = credits) applies,
    which only holds without admin fee; otherwise the run has to be recomputed.
    """
    problems = [
        f"{i.participant_label}: Saldo CHF {i.net_amount_chf} ≠ Rechnung CHF {i.charge_chf} − Gutschrift CHF {i.credit_chf}."
        for i in items if i.net_amount_chf != i.charge_chf - i.credit_chf
    ]
    charges = sum((i.charge_chf for i in items), Decimal(0))
    credits = sum((i.credit_chf for i in items), Decimal(0))
    money = run.money
    if money is None:
        if charges != credits:
            problems.append(
                f"Rappenabstimmung fehlgeschlagen: Rechnungen CHF {charges} ≠ Gutschriften CHF {credits}. Diese "
                "Abrechnung wurde vor Version 0.6.31 gespeichert und enthält keine Angaben zur Verwaltungsgebühr — "
                "bitte stornieren, neu berechnen und freigeben."
            )
        return problems
    if charges != _chf(money.consumers):
        problems.append(f"Rappenabstimmung fehlgeschlagen: Rechnungen CHF {charges} ≠ gerundeter Bezug "
                        f"CHF {_chf(money.consumers)} (genau {money.consumers}).")
    if credits != _chf(money.producers):
        problems.append(f"Rappenabstimmung fehlgeschlagen: Gutschriften CHF {credits} ≠ gerundete Vergütung "
                        f"CHF {_chf(money.producers)} (genau {money.producers}).")
    if money.consumers - money.producers != money.admin_fee + money.rounding:
        problems.append(
            f"Geldabstimmung fehlgeschlagen: Bezug {money.consumers} − Vergütung {money.producers} = "
            f"{money.consumers - money.producers} CHF, erwartet Verwaltungsgebühr {money.admin_fee} + Rundung der "
            f"Netzbetreiber-Werte {money.rounding} = {money.admin_fee + money.rounding} CHF. Differenz ohne "
            "vertragliche Grundlage."
        )
    return problems


def list_billing_runs(db_path: Path) -> list[BillingRun]:
    """Return every billing run of the LEG (all periods, all statuses), newest first."""
    with connect(db_path) as conn:
        rows = conn.execute(_RUN_SELECT + " WHERE billing_runs.community_id = ? ORDER BY billing_runs.id DESC",
                            (_leg(conn),)).fetchall()
        return [_row_to_run(r, _run_prices(conn, r["id"])) for r in rows]


def get_billing_run(db_path: Path, run_id: int) -> BillingRunDetail:
    """Return one billing run with its full line items and source files."""
    with connect(db_path) as conn:
        row = conn.execute(_RUN_SELECT + " WHERE billing_runs.id = ? AND billing_runs.community_id = ?",
                           (run_id, _leg(conn))).fetchone()
        if row is None:
            raise BillingWorkflowError(f"Abrechnung {run_id} wurde nicht gefunden.")
        prices = _run_prices(conn, run_id)
        record_rows = conn.execute(
            "SELECT * FROM billing_records WHERE billing_run_id = ? ORDER BY participant_label",
            (run_id,),
        ).fetchall()
        meters_by_record: dict[int, list[MeterResult]] = {}
        for m in conn.execute(
                "SELECT brm.* FROM billing_record_meters brm JOIN billing_records br ON br.id = brm.billing_record_id "
                "WHERE br.billing_run_id = ? ORDER BY brm.id", (run_id,)):
            meters_by_record.setdefault(m["billing_record_id"], []).append(MeterResult(
                meter_id=m["mpid_snapshot"], local_received_kwh=_optional_decimal(m["local_received_kwh"]),
                grid_import_kwh=_optional_decimal(m["grid_import_kwh"]),
                local_supplied_kwh=_optional_decimal(m["local_supplied_kwh"]),
                grid_export_kwh=_optional_decimal(m["grid_export_kwh"])))
        source_rows = conn.execute(
            "SELECT * FROM billing_sources WHERE billing_run_id = ? ORDER BY filename",
            (run_id,),
        ).fetchall()

    line_items = [
        BillingLineItem(
            id=r["id"],
            participant_id=r["participant_code_snapshot"],
            participant_label=r["participant_label"],
            meter_ids=[m.meter_id for m in meters_by_record.get(r["id"], [])],
            meters=meters_by_record.get(r["id"], []),
            local_received_kwh=Decimal(r["local_received_kwh"]),
            local_amount_chf=Decimal(r["local_amount_chf"]),
            grid_import_kwh=Decimal(r["grid_import_kwh"]),
            grid_amount_chf=Decimal(r["grid_amount_chf"]),
            local_supplied_kwh=Decimal(r["local_supplied_kwh"]),
            grid_export_kwh=Decimal(r["grid_export_kwh"]),
            producer_credit_chf=Decimal(r["producer_credit_chf"]),
            charge_chf=Decimal(r["charge_chf"]),
            credit_chf=Decimal(r["credit_chf"]),
            net_amount_chf=Decimal(r["net_amount_chf"]),
        )
        for r in record_rows
    ]
    sources = [
        BillingSourceFile(id=r["id"], filename=r["filename"], sha256=r["sha256"], origin=r["origin"])
        for r in source_rows
    ]
    return BillingRunDetail(run=_row_to_run(row, prices), line_items=line_items, sources=sources)


def overlapping_released_runs(db_path: Path, start: date, end: date, *, exclude_id: int | None = None) -> list[BillingRun]:
    """Released runs of the LEG that already contain a day of [start, end] (ADR-0030)."""
    with connect(db_path) as conn:
        return [_row_to_run(r) for r in _released_overlaps(conn, date_to_str(start), date_to_str(end),
                                                           exclude_id=exclude_id)]


def overlap_text(runs: list[BillingRun]) -> str:
    """Which released billings already contain these days, and the way out."""
    named = ", ".join(f"Abrechnung {r.id} ({r.period_start.strftime('%d.%m.%Y')}–{r.period_end.strftime('%d.%m.%Y')}, "
                      f"Version {r.version})" for r in runs)
    return (f"Tage dieses Zeitraums sind schon freigegeben in: {named}. Ein Tag wird nur einmal verrechnet. Soll neu "
            "abgerechnet werden, zuerst jene Abrechnung stornieren (vorher ihre Belege).")


def list_meter_days(db_path: Path, run_id: int) -> list[MeterDay]:
    """The frozen daily values per metering point of a run (empty for runs taken over from schema 18)."""
    with connect(db_path) as conn:
        if conn.execute("SELECT 1 FROM billing_runs WHERE id = ? AND community_id = ?",
                        (run_id, _leg(conn))).fetchone() is None:
            raise BillingWorkflowError(f"Abrechnung {run_id} wurde nicht gefunden.")
        rows = conn.execute("SELECT * FROM billing_meter_days WHERE billing_run_id = ? ORDER BY mpid_snapshot, day",
                            (run_id,)).fetchall()
    return [MeterDay(
        meter_id=r["mpid_snapshot"], day=str_to_date(r["day"]), slot_count=r["slot_count"],
        billed_slot_count=r["billed_slot_count"], import_kwh=Decimal(r["import_kwh"]),
        export_kwh=Decimal(r["export_kwh"]), local_received_kwh=Decimal(r["local_received_kwh"]),
        local_supplied_kwh=Decimal(r["local_supplied_kwh"]), grid_import_kwh=Decimal(r["grid_import_kwh"]),
        grid_export_kwh=Decimal(r["grid_export_kwh"]),
    ) for r in rows]
