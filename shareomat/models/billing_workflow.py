# -*- coding: utf-8 -*-
"""
File: shareomat/models/billing_workflow.py

Purpose:
    Domain models for the interactive "Abrechnungen" (billing) workflow:
    a user-selected period, an immutable computed/released run against
    that period, its per-participant line items, and its source-file
    audit trail. Distinct from shareomat.models.billing (MatchResult /
    BillingRecord), which are the ad-hoc, per-automatic-cycle report
    types — this module is the persisted, versioned, status-tracked
    counterpart used by shareomat.database.billing.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    A BillingRun is a snapshot: once released, its BillingLineItems never
    change even if participants/meters/tariffs are edited afterward. Only
    local_amount_chf is what Shareomat actually bills; grid_amount_chf is
    informational (EBL bills the participant's grid consumption directly)
    and must never be summed into a Shareomat invoice total.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal


@dataclass
class BillingPeriod:
    """A named date range that one or more BillingRuns can be computed against."""

    period_start: date
    period_end: date
    label: str = ""
    id: int | None = None


@dataclass
class MeterResult:
    """The frozen result of one metering point within a line item (schema 19, E7).

    The kWh are exact; None for a result taken over from schema 18, which never
    stored values per meter (a released run is never recomputed, ADR-0001).
    """

    meter_id: str                          # metering point id (mpid) as billed
    local_received_kwh: Decimal | None = None
    grid_import_kwh: Decimal | None = None
    local_supplied_kwh: Decimal | None = None
    grid_export_kwh: Decimal | None = None


@dataclass
class MeterDay:
    """Frozen values of one metering point on one local calendar day of a run (E7)."""

    meter_id: str
    day: date
    slot_count: int            # 92 / 96 / 100 quarter hours (DST)
    billed_slot_count: int     # quarter hours of this meter that were billed
    import_kwh: Decimal
    export_kwh: Decimal
    local_received_kwh: Decimal
    local_supplied_kwh: Decimal
    grid_import_kwh: Decimal
    grid_export_kwh: Decimal


@dataclass
class RunPrice:
    """Which contract price applied in which part of a run (billing_run_prices, ADR-0012 pt. 2)."""

    contract_version_id: int
    valid_from: date
    valid_until: date
    local_rate_chf_kwh: Decimal
    feed_in_rate_chf_kwh: Decimal
    admin_fee_chf_kwh: Decimal
    rate_mode: str
    local_rate_nt_chf_kwh: Decimal | None = None
    feed_in_rate_nt_chf_kwh: Decimal | None = None
    label: str = ""            # "Vertrag vN"


@dataclass
class BillingLineItem:
    """One participant's snapshot line item within a BillingRun."""

    participant_id: str
    participant_label: str
    meter_ids: list[str]
    local_received_kwh: Decimal
    local_amount_chf: Decimal          # what Shareomat actually bills this participant
    grid_import_kwh: Decimal           # informational only — EBL bills this directly
    grid_amount_chf: Decimal           # informational only — never added to local_amount_chf
    local_supplied_kwh: Decimal = Decimal(0)
    grid_export_kwh: Decimal = Decimal(0)
    producer_credit_chf: Decimal = Decimal(0)   # Gutschrift for LEG energy supplied (exact amount shown to 4 dp)
    charge_chf: Decimal = Decimal(0)            # the exact amount rounded once to 0.01 — the invoice line
    credit_chf: Decimal = Decimal(0)            # the exact credit rounded once to 0.01 — the credit line
    net_amount_chf: Decimal = Decimal(0)        # charge - credit: > 0 to pay, < 0 to be paid out
    id: int | None = None
    # Exact, unrounded amounts of a fresh computation (not stored): charge/credit are rounded from
    # these, never from the 4-dp values above (that would round twice). None for a stored line.
    local_amount_exact_chf: Decimal | None = None
    producer_credit_exact_chf: Decimal | None = None
    meters: list[MeterResult] = field(default_factory=list)


@dataclass
class BillingSourceFile:
    """One source meter-data file that contributed to a BillingRun, for audit purposes."""

    filename: str
    sha256: str
    origin: str  # "inbox" | "archive"
    id: int | None = None


@dataclass(frozen=True)
class MoneyBalance:
    """The exact money totals of a billing, fixed when its draft is saved (0.6.31, B28).

    consumers: sum of the exact consumer amounts (the invoices are these, rounded to the cent)
    producers: sum of the exact producer amounts (the credits are these, rounded to the cent)
    admin_fee: LEG kWh received x the agreed fee per kWh, computed from energy and fee,
               not from the amounts
    rounding:  feed-in rate x (LEG kWh received - LEG kWh supplied): what remains because the grid
               operator rounds the official split per quarter hour (0 with an exact energy clearing)

    Invariant: consumers - producers == admin_fee + rounding, exactly. It holds whenever every
    price window keeps Bezugspreis = Produzentenvergütung + Verwaltungsgebühr; anything else is
    a margin without contractual basis.
    """

    consumers: Decimal
    producers: Decimal
    admin_fee: Decimal
    rounding: Decimal


@dataclass
class BillingRun:
    """One immutable computed (draft) or released billing snapshot for a BillingPeriod."""

    billing_period_id: int
    version: int
    status: str  # BILLING_STATUS_DRAFT | _RELEASED | _CANCELLED
    community_id: str              # CommunityID as of the run (snapshot)
    community_name: str            # LEG name as of the run (snapshot)
    price_label: str               # "Vertrag v1 / Vertrag v2"
    participant_count: int
    total_local_kwh: Decimal
    total_leg_amount_chf: Decimal
    total_grid_kwh: Decimal
    total_grid_amount_chf: Decimal
    computed_at: datetime
    released_at: datetime | None = None
    total_producer_credit_chf: Decimal = Decimal(0)
    quality_issues: list[str] = field(default_factory=list)   # all (hard + soft)
    hard_issues: list[str] = field(default_factory=list)      # never releasable
    notes: list[str] = field(default_factory=list)            # never blocking, kept with the run (rounding etc.)
    release_override_reason: str = ""
    result_fingerprint: str = ""
    money: MoneyBalance | None = None   # None for runs saved before 0.6.31
    prices: list[RunPrice] = field(default_factory=list)
    fingerprint_version: int = 2       # 1: computed before schema 19 (shareomat.database.billing)
    period_start: date | None = None  # joined in from billing_periods for display convenience
    period_end: date | None = None
    period_label: str = ""
    id: int | None = None


@dataclass
class BillingRunDetail:
    """A BillingRun together with its line items and source files (for the detail page)."""

    run: BillingRun
    line_items: list[BillingLineItem]
    sources: list[BillingSourceFile]


@dataclass
class DataAvailability:
    """Which configured meters have/lack data for a period, and which data is unrecognized."""

    meters_with_data: list[str]
    meters_missing_data: list[str]
    unknown_meter_ids: list[str]
    reading_count: int
    sources: list[BillingSourceFile] = field(default_factory=list)
    # Reasons a computed billing must not be released as is (missing quarter
    # hours, conflicting duplicates, unparseable files, unconfirmed members,
    # clearing mismatch, ...). Empty = quality gate passed.
    blocking_issues: list[str] = field(default_factory=list)
    # Subset of blocking_issues that can never be released, not even with a reason.
    hard_issues: list[str] = field(default_factory=list)
    # Meters with data that were deliberately not counted, with the reason.
    excluded: dict[str, str] = field(default_factory=dict)
    # Information only, never blocking (e.g. rounding of the grid operator's
    # values to 0.001 kWh). Not part of the stored quality issues.
    notes: list[str] = field(default_factory=list)


@dataclass
class BillingPreview:
    """The live (not yet saved) result of computing a billing for an arbitrary period."""

    period_start: date
    period_end: date
    availability: DataAvailability
    price_label: str
    line_items: list[BillingLineItem]
    # Exact money totals (0.6.31); not part of the result fingerprint.
    money: MoneyBalance | None = None
    prices: list[RunPrice] = field(default_factory=list)
    meter_days: list[MeterDay] = field(default_factory=list)

    @property
    def total_local_kwh(self) -> Decimal:
        """Sum of local (LEG-shared) energy received across all line items."""
        return sum((i.local_received_kwh for i in self.line_items), Decimal(0))

    @property
    def total_leg_amount_chf(self) -> Decimal:
        """Sum of the amount Shareomat actually bills (local share only)."""
        return sum((i.local_amount_chf for i in self.line_items), Decimal(0))

    @property
    def total_producer_credit_chf(self) -> Decimal:
        """Sum of the credits owed to producers for LEG energy supplied."""
        return sum((i.producer_credit_chf for i in self.line_items), Decimal(0))

    @property
    def total_grid_kwh(self) -> Decimal:
        """Sum of grid-drawn energy across all line items (informational, not billed by Shareomat)."""
        return sum((i.grid_import_kwh for i in self.line_items), Decimal(0))

    @property
    def total_grid_amount_chf(self) -> Decimal:
        """Sum of the grid amount EBL bills directly (informational, not billed by Shareomat)."""
        return sum((i.grid_amount_chf for i in self.line_items), Decimal(0))
