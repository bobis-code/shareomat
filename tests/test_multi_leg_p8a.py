# -*- coding: utf-8 -*-
"""Step P8a (ADR-0012 pt. 1, concept 11.3): the LEG of a request comes from its address, every page and
every write works on that LEG only, and an installation with one LEG keeps its addresses."""

from __future__ import annotations

import sqlite3

import pytest

from shareomat.database.community import create_community, list_legs, save_community
from shareomat.database.participants import create_participant, list_participants
from shareomat.leg_context import use_leg
from shareomat.models.community import Community
from shareomat.models.participant import Participant
from shareomat.web.navigation import url_for
from tests.test_auth import Browser, _setup_admin, server  # noqa: F401  (server is a fixture)


def _two_legs(db):
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha"))
    key_b = create_community(db, Community(community_id="TEST-B", name="LEG Beta"))
    legs = {leg["key"]: leg["id"] for leg in list_legs(db)}
    with use_leg(legs["leg-0001"]):
        create_participant(db, Participant("P001", "Haus Alpha"))
    with use_leg(legs[key_b]):
        create_participant(db, Participant("P001", "Haus Beta"))     # same code in another LEG
    return legs


def test_keys_are_generated_and_never_reused(server):
    db = server["db"]
    _two_legs(db)
    assert [leg["key"] for leg in list_legs(db)] == ["leg-0001", "leg-0002"]
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM participants WHERE community_id = 2")
    conn.execute("DELETE FROM communities WHERE id = 2")
    conn.commit()
    conn.close()
    assert create_community(db, Community(community_id="TEST-C", name="LEG Gamma")) == "leg-0003"


def test_every_page_shows_only_its_leg(server):
    db = server["db"]
    _two_legs(db)
    browser = _setup_admin(server)
    _, _, alpha = browser.get("/leg/leg-0001/participants")
    _, _, beta = browser.get("/leg/leg-0002/participants")
    assert "Haus Alpha" in alpha and "Haus Beta" not in alpha
    assert "Haus Beta" in beta and "Haus Alpha" not in beta
    assert 'href="/leg/leg-0002/participants' in beta          # links stay in the LEG
    assert "LEG Alpha" in beta and "LEG Beta" in beta            # the LEG selector


def test_a_form_writes_into_the_leg_of_its_address(server):
    db = server["db"]
    legs = _two_legs(db)
    browser = _setup_admin(server)
    csrf = browser.page_csrf("/leg/leg-0002/participants")
    status, headers, _ = browser.post("/leg/leg-0002/participants/new",
                                      {"csrf_token": csrf, "participant_id": "P002", "label": "Neu in Beta"})
    assert status == 303 and headers["Location"].startswith("/leg/leg-0002/")
    with use_leg(legs["leg-0002"]):
        assert {p.participant_id for p in list_participants(db)} == {"P001", "P002"}
    with use_leg(legs["leg-0001"]):
        assert {p.participant_id for p in list_participants(db)} == {"P001"}


def test_an_unknown_or_archived_leg_is_not_found(server):
    db = server["db"]
    _two_legs(db)
    browser = _setup_admin(server)
    assert browser.get("/leg/leg-0099/participants")[0] == 404
    conn = sqlite3.connect(db)
    conn.execute("UPDATE communities SET archived_at = 'x' WHERE key = 'leg-0002'")
    conn.commit()
    conn.close()
    assert browser.get("/leg/leg-0002/participants")[0] == 404


def test_one_leg_keeps_its_addresses_and_installation_pages_never_get_a_leg(server):
    db = server["db"]
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha"))
    browser = _setup_admin(server)
    _, _, html = browser.get("/participants")
    assert 'href="/participants' in html and "/leg/" not in html
    with use_leg(1, "/leg/leg-0001"):
        assert url_for("", "participants") == "/leg/leg-0001/participants"
        assert url_for("", "settings") == "/settings" and url_for("", "connections") == "/connections"


@pytest.mark.parametrize("path", ["/leg/leg-0002/participants/P001/edit"])
def test_an_id_of_another_leg_is_not_reached_through_the_address(server, path):
    db = server["db"]
    _two_legs(db)
    browser = _setup_admin(server)
    _, _, html = browser.get(path)
    assert "Haus Beta" in html and "Haus Alpha" not in html


def test_a_billing_run_of_another_leg_is_not_found(server):
    from shareomat.database import billing

    db = server["db"]
    legs = _two_legs(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO billing_periods (id, community_id, period_start, period_end, created_at) "
                 "VALUES (1, ?, '2026-11-01', '2026-11-30', 'x')", (legs["leg-0001"],))
    conn.execute("INSERT INTO billing_runs (id, community_id, billing_period_id, version, community_ref_snapshot, "
                 "community_name_snapshot, price_label, computed_at, created_at, updated_at) "
                 "VALUES (1, ?, 1, 1, 'TEST-A', 'LEG Alpha', 'Vertrag v1', '2026-12-01T00:00:00+00:00', 'x', 'x')", (legs["leg-0001"],))
    conn.commit()
    conn.close()
    with use_leg(legs["leg-0001"]):
        assert billing.get_billing_run(db, 1).run.id == 1
    with use_leg(legs["leg-0002"]):
        assert billing.list_billing_runs(db) == []
        with pytest.raises(billing.BillingWorkflowError, match="nicht gefunden"):
            billing.get_billing_run(db, 1)
        with pytest.raises(billing.BillingWorkflowError, match="nicht gefunden"):
            billing.cancel_billing_run(db, 1)


# ── P8b: create and archive LEGs ─────────────────────────────────────────────


def test_the_installation_admin_creates_and_archives_legs(server):
    from shareomat.database.audit import list_events
    from shareomat.security.permissions import required_permission

    db = server["db"]
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha"))
    browser = _setup_admin(server)
    csrf = browser.page_csrf("/legs")
    assert browser.post("/legs/new", {"csrf_token": csrf, "name": "LEG Beta", "community_ref": "TEST-B"})[0] == 303
    assert [leg["key"] for leg in list_legs(db)] == ["leg-0001", "leg-0002"]
    status, _, html = browser.post("/legs/new", {"csrf_token": csrf, "name": "Doppelt", "community_ref": "TEST-B"})
    assert "schon zu einer LEG" in browser.get("/legs")[2]
    assert browser.post("/legs/leg-0002/archive", {"csrf_token": csrf})[0] == 303
    assert [leg["key"] for leg in list_legs(db)] == ["leg-0001"]
    browser.post("/legs/leg-0001/archive", {"csrf_token": csrf})
    assert "letzte LEG" in browser.get("/legs")[2] and [leg["key"] for leg in list_legs(db)] == ["leg-0001"]
    assert {e.action for e in list_events(db, entity="community")} >= {"created", "archived"}
    assert required_permission("POST", "legs", ["new"]) == "legs.manage"
