# -*- coding: utf-8 -*-
"""
File: shareomat/database/billing_eligibility.py

Purpose:
    Decide, per local calendar day, which meters may take part in the LEG
    settlement: the metering point must exist that day (its lifetime), be
    assigned to a participant that day (meter_assignments, schema 19), and
    — once the community works with contracts — that participant must be
    an effective member of the contract version in force that day.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Effective member on day d (contract mode): an assignment of the
    version in force on d whose membership covers d (joined_at <= d, no
    left_at before d), a signature that counts for that version (given on
    it or an earlier version of the same membership, see
    shareomat.database.participant_contract), d >= effective_start_at when
    the grid operator confirmed one, and — for a carried member of a
    version published "with consent of all" — recorded consent (consent_at).
    With a re-entry a version can have two rows of one participant; the
    membership covering d (else the nearest one) decides (ADR-0009).
    The community-level start confirmed by the grid operator
    (vnb_confirmed_start) is a hard lower bound: before it the grid
    operator allocates no LEG energy at all.

    Things that make a preview unreliable but don't change who is counted
    (missing grid-operator confirmation, ...) are reported as release
    blockers by shareomat.database.billing, not silently dropped here.

    Without any published contract there is no price (ADR-0012 pt. 2):
    the assigned meters are listed, and billing reports the days without a
    LEG price. Archived participants and meters are not checked here: an
    archived one has no running assignment (shareomat.database.meters), and
    the schema-19 migration gave inactive ones none.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from shareomat.database.community import get_community
from shareomat.database.contract_versions import get_contract_version_for_date, list_contract_versions
from shareomat.database.meter_assignments import assignments_by_meter
from shareomat.database.meters import list_meters
from shareomat.database.participant_contract import list_assignments_for_version
from shareomat.leg_const import CONTRACT_STATUS_PUBLISHED, CONTRACT_STATUS_WITHDRAWN
from shareomat.models.meter import Meter, MeterAssignment


@dataclass
class DayEligibility:
    """Who may take part on one local day, and why others may not."""

    meters: dict[str, str] = field(default_factory=dict)          # meter_id -> participant_id
    excluded: dict[str, str] = field(default_factory=dict)        # meter_id -> reason
    unconfirmed_participants: set[str] = field(default_factory=set)  # counted, but grid operator hasn't confirmed


def _meter_exists(meter: Meter, day: date) -> bool:
    """The metering point's lifetime covers the day."""
    if meter.valid_from is not None and day < meter.valid_from:
        return False
    if meter.valid_until is not None and day > meter.valid_until:
        return False
    return True


def _owner(assignments: list[MeterAssignment], day: date) -> str | None:
    """The participant the metering point is assigned to on `day` (no overlap by construction)."""
    for assignment in assignments:
        if assignment.covers(day):
            return assignment.participant_id
    return None


def _assignment_for_day(rows: list, day: date):
    """The row whose membership covers `day`; otherwise the latest one begun before it, else the first.

    One row per participant and version except after a re-entry; then the
    reasons stay the same as with a single membership ("nach dem Austritt",
    "vor dem Beitritt").
    """
    if not rows:
        return None
    ordered = sorted(rows, key=lambda a: (a.joined_at or date.min, a.id or 0))
    covering = [a for a in ordered
                if (a.joined_at is None or a.joined_at <= day) and (a.left_at is None or a.left_at >= day)]
    if covering:
        return covering[-1]
    begun = [a for a in ordered if a.joined_at is None or a.joined_at <= day]
    return begun[-1] if begun else ordered[0]


class EligibilityResolver:
    """Caches master data once per billing preview and answers eligibility per day."""

    def __init__(self, db_path) -> None:
        self._db_path = db_path
        self._meters = list_meters(db_path)
        self._assignments = assignments_by_meter(db_path)
        # Sticky: once a version was ever published (also if later withdrawn), the
        # community stays in contract mode — withdrawing must not fall back to
        # "every active participant is billed".
        self.contract_mode = any(
            v.status in (CONTRACT_STATUS_PUBLISHED, CONTRACT_STATUS_WITHDRAWN) for v in list_contract_versions(db_path)
        )
        community = get_community(db_path)
        self.community_confirmed_start = community.vnb_confirmed_start if community else None
        self._cache: dict[date, DayEligibility] = {}
        self._assignments_by_version: dict[int, list] = {}

    def for_day(self, day: date) -> DayEligibility:
        cached = self._cache.get(day)
        if cached is not None:
            return cached
        result = DayEligibility()
        members: dict[str, list] | None = None
        version = None
        if self.contract_mode:
            version = get_contract_version_for_date(self._db_path, day)
            members = {}
            if version is not None:
                rows = self._assignments_by_version.get(version.id)
                if rows is None:
                    rows = list_assignments_for_version(self._db_path, version.id)
                    self._assignments_by_version[version.id] = rows
                for assignment in rows:
                    members.setdefault(assignment.participant_id, []).append(assignment)

        for meter in self._meters:
            if meter.role == "grid" or not _meter_exists(meter, day):
                continue
            pid = _owner(self._assignments.get(meter.meter_id, []), day)
            if pid is None:
                continue
            if self.contract_mode:
                assignment = _assignment_for_day(members.get(pid, []), day)
                reason = self._membership_problem(day, version, assignment)
                if reason:
                    result.excluded[meter.meter_id] = reason
                    continue
                if assignment.vnb_confirmed_at is None:
                    result.unconfirmed_participants.add(pid)
            result.meters[meter.meter_id] = pid
        self._cache[day] = result
        return result

    def _membership_problem(self, day: date, version, assignment) -> str:
        if version is None:
            return "kein Vertrag in Kraft"
        if self.community_confirmed_start is not None and day < self.community_confirmed_start:
            return "vor dem vom Netzbetreiber bestätigten LEG-Start"
        if assignment is None:
            return f"nicht Mitglied von Vertrag v{version.version}"
        if assignment.accepted_at is None:
            return "Beitritt nicht unterschrieben"
        if assignment.joined_at is not None and day < assignment.joined_at:
            return "vor dem Beitritt"
        if assignment.left_at is not None and day > assignment.left_at:
            return "nach dem Austritt"
        if assignment.effective_start_at is not None and day < assignment.effective_start_at:
            return "vor dem vom Netzbetreiber bestätigten Beginn"
        if version.consent_based and assignment.accepted_version not in (None, version.version) \
                and assignment.consent_at is None:
            return f"Zustimmung zu v{version.version} fehlt"
        return ""
