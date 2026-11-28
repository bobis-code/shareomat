# -*- coding: utf-8 -*-
"""
File: shareomat/database/tariffs.py

Purpose:
    The LEG price of a day, as the settlement core uses it (a Tariff),
    taken from the contract version in force that day.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Since schema 19 the price exists only in the contract (ADR-0012 pt. 2):
    there is no tariff table and no way to set a price past the contract.
    Tariff.id is the id of the contract version, Tariff.name "Vertrag vN".
    The grid rate was an informational control value of the old tariff row
    and is 0 here; Shareomat never billed it.

    The schema-19 migration (shareomat.database.migration19.checks) proved
    for every billed day of every run that schema 18 took the same price
    from its tariff row.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from shareomat.database.contract_versions import get_contract_version_for_date
from shareomat.models.contract import ContractVersion
from shareomat.models.tariff import Tariff


def tariff_of_version(version: ContractVersion) -> Tariff:
    """The prices of one contract version as the settlement core's Tariff."""
    return Tariff(
        local_rate_chf_kwh=version.local_rate_chf_kwh,
        grid_rate_chf_kwh=Decimal("0"),
        feed_in_rate_chf_kwh=version.feed_in_rate_chf_kwh,
        admin_fee_chf_kwh=version.admin_fee_chf_kwh,
        rate_mode=version.rate_mode,
        local_rate_nt_chf_kwh=version.local_rate_nt_chf_kwh,
        feed_in_rate_nt_chf_kwh=version.feed_in_rate_nt_chf_kwh,
        name=f"Vertrag v{version.version}",
        valid_from=version.valid_from,
        valid_until=version.valid_until,
        active=True,
        id=version.id,
    )


def get_tariff_for_date(db_path: Path, as_of: date) -> Tariff | None:
    """The LEG price on `as_of`: that of the published contract version in force, or None."""
    version = get_contract_version_for_date(db_path, as_of)
    return tariff_of_version(version) if version is not None else None
