# -*- coding: utf-8 -*-
"""Step P9 (ADR-0022): the installation's MQTT/Sparkplug connection belongs to the first LEG. Forecast, prices
for Emsomat, the live layer and HA discovery work in that LEG, whichever LEG a web request is in."""

from __future__ import annotations

import pytest

import main as app
from shareomat.database.community import create_community, current_community_row_id, list_legs, save_community
from shareomat.database.sqlite import connect, init_db
from shareomat.leg_context import use_leg
from shareomat.live import masterdata
from shareomat.live.service import LiveParams, LiveStatusService
from shareomat.models.community import Community
from tests.test_auth import _setup_admin, server  # noqa: F401  (server is a fixture)


@pytest.fixture
def legs(tmp_path):
    db = tmp_path / "shareomat.db"
    init_db(db)
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha"))
    create_community(db, Community(community_id="TEST-B", name="LEG Beta"))
    ids = {leg["key"]: leg["id"] for leg in list_legs(db)}
    return db, ids["leg-0001"], ids["leg-0002"]


def _current(db) -> int:
    with connect(db) as conn:
        return current_community_row_id(conn)


def test_the_live_layer_reads_its_own_leg_also_from_another_legs_request(legs, monkeypatch):
    db, alpha, beta = legs
    seen = []
    real = masterdata.load_sources

    def spy(db_path):
        seen.append(_current(db_path))
        return real(db_path)

    monkeypatch.setattr(masterdata, "load_sources", spy)
    service = LiveStatusService(db, LiveParams(), leg_row_id=alpha)
    with use_leg(beta):                       # e.g. a change on a live page of LEG Beta
        service.reload_masterdata()
        service.meter_rows()
    assert seen and set(seen) == {alpha} and service.leg_row_id == alpha


def test_the_configuration_for_emsomat_is_the_first_legs(legs, monkeypatch):
    db, alpha, beta = legs
    seen = []
    monkeypatch.setattr(app, "build_leg_config", lambda db_path, runtime: seen.append(_current(db_path)) or "config")
    with use_leg(beta):
        assert app._first_leg_config(db, runtime=None) == "config"
    assert seen == [alpha]


def test_forecast_prices_and_leg_data_run_in_the_first_leg(legs, monkeypatch):
    db, alpha, beta = legs
    seen = []

    class Host:
        emsomat_online = True

    monkeypatch.setattr(app, "_maybe_recompute_demand_forecast", lambda db_path: seen.append(("forecast", _current(db_path))))
    monkeypatch.setattr(app, "_maybe_recompute_export_price_forecast", lambda db_path: seen.append(("prices", _current(db_path))))
    monkeypatch.setattr(app, "_publish_coordinator_if_running",
                        lambda host, config, db_path: seen.append(("publish", _current(db_path))))
    with use_leg(beta):
        app._run_coordinator_tasks(Host(), "config", db)
    assert seen == [("forecast", alpha), ("prices", alpha), ("publish", alpha)]


def test_without_a_readable_database_the_default_leg_applies(tmp_path):
    assert app._first_leg_row_id(tmp_path / "fehlt.db") is None
    assert not (tmp_path / "fehlt.db").exists()


def test_a_live_page_of_another_leg_shows_no_values_of_the_first(server):
    from shareomat.web.state import get_state

    db = server["db"]
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha"))
    create_community(db, Community(community_id="TEST-B", name="LEG Beta"))
    alpha = next(leg["id"] for leg in list_legs(db) if leg["key"] == "leg-0001")
    get_state().register_live_service(LiveStatusService(db, LiveParams(), leg_row_id=alpha))
    try:
        browser = _setup_admin(server)
        _, _, other = browser.get("/leg/leg-0002/live-energy")
        _, _, own = browser.get("/leg/leg-0001/live-energy")
    finally:
        get_state().register_live_service(None)
    assert "nur für die zuerst angelegte" in other
    assert "nur für die zuerst angelegte" not in own
