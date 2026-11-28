# -*- coding: utf-8 -*-
"""
File: shareomat/models/meter.py

Purpose:
    Domain model for one official grid/operator meter (master data),
    mapped to a participant.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Pure data container — no business logic, no I/O.
    Raw meter *readings* (IntervalReading, EnergySlot) and inbox file
    descriptors (ImportFile) live in shareomat.models.meter_data — this
    module holds only meter master data.

    Identity model:
        meter_id       — real technical meter ID from EBL/grid operator
        participant_id — business/billing identity the meter belongs to

    valid_from/valid_until are the lifetime of the metering point. Which
    participant it belongs to on a day is a MeterAssignment (schema 19,
    ADR-0012 pt. 3); Meter.participant_id is the participant of the current
    assignment, for display. active means "not archived".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass
class Meter:
    """One official grid/operator meter mapped to a participant."""

    meter_id: str
    participant_id: str
    label: str
    role: str  # METER_ROLE_* from shareomat.leg_const
    valid_from: date | None = None
    valid_until: date | None = None
    active: bool = True
    # For the grid operator's participation form (EBL): output of the generation
    # plant in kWp (None = not entered / no plant) and the connection capacity as
    # the grid operator states it (free text, e.g. "3 x 25 A" or "17 kVA").
    generation_kwp: Decimal | None = None
    connection_power: str = ""


@dataclass
class MeterAssignment:
    """Which participant a metering point belongs to, from when until when (None = open)."""

    meter_id: str              # metering point id (mpid)
    participant_id: str        # participant code
    valid_from: date | None
    valid_until: date | None
    reason: str
    id: int | None = None
    created_by: str = ""

    def covers(self, day: date) -> bool:
        return (self.valid_from is None or self.valid_from <= day) and (
            self.valid_until is None or day <= self.valid_until)
