# -*- coding: utf-8 -*-
"""The audit log of one LEG: a participant code such as "P001" exists in every LEG, its history must not mix."""

from __future__ import annotations

from shareomat.database.audit import list_events, log_event
from shareomat.leg_context import use_leg
from tests.test_auth import _setup_admin, server  # noqa: F401  (server is a fixture)
from tests.test_leg_roles_p8c import _browser_for, _two_legs, _user


def _write(db, legs) -> None:
    for key, text in (("leg-0001", "Verlauf Alpha"), ("leg-0002", "Verlauf Beta")):
        with use_leg(legs[key]):
            log_event(db, "participant", "P001", "accepted", text)
            log_event(db, "assignment", 1, "welcome", text)


def test_the_same_code_in_two_legs_shows_only_the_own_history(server):  # noqa: F811
    db = server["db"]
    legs = _two_legs(db)
    _write(db, legs)
    for key, own in (("leg-0001", "Verlauf Alpha"), ("leg-0002", "Verlauf Beta")):
        with use_leg(legs[key]):
            for entity, entity_id in (("participant", "P001"), ("assignment", 1)):
                assert [e.detail for e in list_events(db, entity=entity, entity_id=entity_id)] == [own]
            others = {e.detail for e in list_events(db)} & {"Verlauf Alpha", "Verlauf Beta"}
            assert others == {own}


def test_events_of_the_installation_stay_visible_in_every_leg(server):  # noqa: F811
    db = server["db"]
    legs = _two_legs(db)
    log_event(db, "backup", "x.zip", "created", "1 Byte")
    for row_id in legs.values():
        with use_leg(row_id):
            assert [e.action for e in list_events(db, entity="backup")] == ["created"]


def test_the_pages_of_a_leg_admin_never_show_the_other_leg(server):  # noqa: F811
    _setup_admin(server)
    db = server["db"]
    legs = _two_legs(db)
    _write(db, legs)
    _user(db, "verwalter", {legs["leg-0002"]: "leg_admin"})
    browser = _browser_for(server, "verwalter")
    seen = ""
    for path in ("/leg/leg-0002/contract/participants/P001", "/leg/leg-0002/checklist?p=P001"):
        status, _, html = browser.get(path)
        assert status == 200 and "Verlauf Alpha" not in html, path
        seen += html
    assert "Verlauf Beta" in seen          # the pages do show the history, so the check above means something
