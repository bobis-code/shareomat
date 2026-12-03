# -*- coding: utf-8 -*-
"""The list of day-ahead prices on «Externe Daten»: today and tomorrow per hour, a button that fetches them
without Emsomat, and an honest note when the CHF values used the neutral 1.0 instead of the SNB rate."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from shareomat.core.pipeline import export_price_forecast as forecast
from shareomat.database.day_ahead_prices import save_day_ahead_prices
from shareomat.external_data.market_forecast import MarketForecastError
from shareomat.models.external_data import DayAheadPricePoint
from shareomat.sparkplug.coordinator_store import coordinator_db_path, init_coordinator_db
from shareomat.web.pages import external_data
from tests.test_auth import _setup_admin, server  # noqa: F401  (server is a fixture)


def _today_local(hour: int, minute: int = 0) -> datetime:
    today = datetime.now(external_data._LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    return (today + timedelta(hours=hour, minutes=minute)).astimezone(timezone.utc)


def test_without_prices_the_page_says_so_and_creates_nothing(server):
    admin = _setup_admin(server)
    html = admin.get("/external-data")[2]
    assert "Day-Ahead-Preise (ENTSO-E)" in html and "Noch keine Day-Ahead-Preise" in html
    assert "nicht für die Abrechnung" in html and "Preise aus dem Vertrag" in html
    assert "fliesst in keine Abrechnung" in html and "Rückliefervergütung" not in html    # the BFE card, too
    assert not coordinator_db_path(server["db"]).exists()


def test_stored_prices_are_listed_per_hour_with_min_mean_max(server):
    admin = _setup_admin(server)
    store = coordinator_db_path(server["db"])
    init_coordinator_db(store)
    points = [DayAheadPricePoint(slot_start=_today_local(8), price_chf_kwh=Decimal("0.1000")),
              *[DayAheadPricePoint(slot_start=_today_local(9, m), price_chf_kwh=Decimal(p))
                for m, p in ((0, "0.0400"), (15, "0.0600"), (30, "0.0800"), (45, "0.1000"))]]
    save_day_ahead_prices(store, points)
    html = admin.get("/external-data")[2]
    assert "08:00" in html and "0.1000" in html
    assert "09:00" in html and "0.0700" in html and "Mittel aus 4 Werten" in html
    assert "Tiefst 0.0700" in html and "Höchst 0.1000" in html and "Mittel 0.0850" in html


def _fake_entsoe(monkeypatch, *, snb_ok: bool):
    monkeypatch.setattr("shareomat.secret_store.entsoe_api_token", lambda db_path: "TEST-TOKEN")
    start = _today_local(10)
    monkeypatch.setattr(forecast, "download_day_ahead_prices",
                        lambda a, b, api_token: [SimpleNamespace(start=start, price_eur_mwh=Decimal("100"))])
    if snb_ok:
        monkeypatch.setattr(forecast, "download_exchange_rates",
                            lambda a, b: [SimpleNamespace(rate_chf_per_eur=Decimal("0.9400"))])
    else:
        def down(a, b):
            raise MarketForecastError("SNB nicht erreichbar")
        monkeypatch.setattr(forecast, "download_exchange_rates", down)


def test_the_button_fetches_without_emsomat_and_names_the_rate(server, monkeypatch):
    admin = _setup_admin(server)
    _fake_entsoe(monkeypatch, snb_ok=True)
    assert admin.post("/external-data/day_ahead", {"csrf_token": admin.page_csrf("/external-data")})[0] == 303
    html = admin.get("/external-data")[2]
    assert "EUR/CHF 0.9400 (SNB-Monatsmittel)" in html and "10:00" in html and "0.0940" in html


def test_without_the_snb_rate_the_page_says_the_values_are_only_approximate(server, monkeypatch):
    admin = _setup_admin(server)
    _fake_entsoe(monkeypatch, snb_ok=False)
    admin.post("/external-data/day_ahead", {"csrf_token": admin.page_csrf("/external-data")})
    assert "Ersatzkurs 1.0: CHF-Werte nur ungefähr" in admin.get("/external-data")[2]


def test_without_a_token_nothing_is_fetched(server, monkeypatch):
    admin = _setup_admin(server)
    monkeypatch.setattr("shareomat.secret_store.entsoe_api_token", lambda db_path: "")
    admin.post("/external-data/day_ahead", {"csrf_token": admin.page_csrf("/external-data")})
    assert "Zuerst oben den ENTSO-E-Token hinterlegen" in admin.get("/external-data")[2]
    assert not coordinator_db_path(server["db"]).exists()


def test_the_emsomat_clock_still_gets_a_count_and_never_an_error(monkeypatch, tmp_path):
    store = tmp_path / "coordinator.db"
    init_coordinator_db(store)
    assert forecast.fetch_and_persist_day_ahead_prices(store, api_token="") == 0
    _fake_entsoe(monkeypatch, snb_ok=False)
    assert forecast.fetch_and_persist_day_ahead_prices(store, api_token="TEST-TOKEN") == 1
