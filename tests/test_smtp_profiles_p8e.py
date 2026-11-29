# -*- coding: utf-8 -*-
"""Step P8e (E5): e-mail senders per LEG. The installation's SMTP connection is the standard profile; further
named profiles can be chosen per LEG and shared; a LEG never falls back silently to another mailbox."""

from __future__ import annotations

import sqlite3

import pytest

from shareomat.config import PathConfig, RuntimeConfig, SmtpConfig
from shareomat.database.community import create_community, list_legs, save_community
from shareomat.database.smtp_profiles import (
    STANDARD_LABEL,
    SmtpProfileError,
    leg_profile_id,
    list_profiles,
    save_profile,
    sender_for_current_leg,
)
from shareomat.database.sqlite import init_db
from shareomat.leg_context import use_leg
from shareomat.models.community import Community
from shareomat.secret_store import SecretStore, is_known_secret, store_path
from shareomat.security.permissions import required_permission
from shareomat.web.pages import connections, invoices
from shareomat.web.rendering import FormError, RequestContext, _mail_sender
from shareomat.web.state import get_state

SECRET = "TEST-SMTP-PROFIL-4d1e"
STANDARD = SmtpConfig(enabled=True, host="smtp.example.ch", port=465, security="ssl", username="standard",
                      password="TEST-STANDARD", from_address="standard@example.ch", from_name="Standard")


@pytest.fixture
def legs(tmp_path):
    db = tmp_path / "data" / "shareomat.db"
    init_db(db)
    save_community(db, Community(community_id="TEST-A", name="LEG Alpha"))
    create_community(db, Community(community_id="TEST-B", name="LEG Beta"))
    runtime = RuntimeConfig(paths=PathConfig(inbox=tmp_path / "i", archive=tmp_path / "a", reports=tmp_path / "r",
                                             state=tmp_path / "state", backups=tmp_path / "sicherungen"),
                            smtp=STANDARD)
    get_state().register_db(db)
    get_state().register_runtime(runtime)
    ids = {leg["key"]: leg["id"] for leg in list_legs(db)}
    return db, runtime, ids["leg-0001"], ids["leg-0002"]


def _post(*segments, **form):
    return connections.handle_post(RequestContext(method="POST", ingress_path="", segments=list(segments), form=form))


def _new_profile(name="Beta-Absender", address="beta@example.ch"):
    _post("smtp_profile", "new", name=name, enabled="on", host="mail.example.ch", port="587", security="starttls",
          username="beta", from_address=address, from_name="LEG Beta")


def test_without_a_choice_every_leg_sends_from_the_standard_profile(legs):
    db, runtime, alpha, beta = legs
    for leg in (alpha, beta):
        with use_leg(leg):
            sender = sender_for_current_leg(db, runtime)
            assert sender.config == STANDARD and sender.label == STANDARD_LABEL and leg_profile_id(db) == ""


def test_a_leg_sends_from_its_chosen_profile(legs):
    db, runtime, alpha, beta = legs
    _new_profile()
    [profile] = list_profiles(db)
    assert profile.id == "smtp-01" and profile.config.password == ""
    _post("smtp_profile", "smtp-01", "secret", secret=SECRET)
    assert SecretStore(store_path(db)).get("smtp.password.smtp-01") == SECRET
    _post("leg_sender", leg="leg-0002", profile="smtp-01")
    with use_leg(beta):
        sender = sender_for_current_leg(db, runtime)
        assert sender.config.from_address == "beta@example.ch" and sender.config.password == SECRET
        assert invoices._smtp().from_address == "beta@example.ch"            # the sending path
        assert "beta@example.ch" in _mail_sender() and "Beta-Absender" in _mail_sender()
    with use_leg(alpha):
        assert sender_for_current_leg(db, runtime).config == STANDARD
        assert "standard@example.ch" in _mail_sender()


def test_several_legs_share_a_profile_and_it_is_not_deleted_while_used(legs):
    db, runtime, alpha, beta = legs
    _new_profile()
    _post("leg_sender", leg="leg-0001", profile="smtp-01")
    _post("leg_sender", leg="leg-0002", profile="smtp-01")
    _post("smtp_profile", "smtp-01", "secret", secret=SECRET)
    with pytest.raises(FormError, match="noch verwendet"):
        _post("smtp_profile", "smtp-01", "delete")
    _post("leg_sender", leg="leg-0001", profile="")
    _post("leg_sender", leg="leg-0002", profile="")
    _post("smtp_profile", "smtp-01", "delete")
    assert list_profiles(db) == [] and SecretStore(store_path(db)).get("smtp.password.smtp-01") == ""


def test_a_missing_profile_never_falls_back_to_another_mailbox(legs):
    db, runtime, alpha, beta = legs
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO community_settings (community_id, setting_key, setting_value, updated_at) "
                 "VALUES (?, 'smtp_profile', 'smtp-09', 'x')", (beta,))
    conn.commit()
    conn.close()
    with use_leg(beta):
        sender = sender_for_current_leg(db, runtime)
        assert not sender.config.enabled and sender.config.from_address == "" and "fehlt" in sender.label


def test_profiles_are_checked_like_the_connection(legs):
    db, runtime, alpha, beta = legs
    _new_profile()
    with pytest.raises(FormError, match="schon"):
        _new_profile(name="beta-absender")
    with pytest.raises(FormError, match="Absenderadresse"):
        _new_profile(name="Ohne Adresse", address="")
    with pytest.raises(SmtpProfileError, match="Namen"):
        save_profile(db, None, " ", {})
    with pytest.raises(FormError, match="gibt es nicht"):
        _post("leg_sender", leg="leg-0002", profile="smtp-77")
    with pytest.raises(FormError, match="gibt es nicht"):
        _post("leg_sender", leg="leg-0099", profile="")


def test_the_page_shows_profiles_and_the_sender_of_each_leg(legs):
    db, runtime, alpha, beta = legs
    _new_profile()
    _post("leg_sender", leg="leg-0002", profile="smtp-01")
    html = connections.handle_get(RequestContext(method="GET", ingress_path=""))
    assert "Absender je LEG" in html and "Absenderprofil «Beta-Absender»" in html
    assert "verwendet von leg-0002" in html and SECRET not in html


def test_a_profile_password_needs_the_password_again_and_is_a_known_secret():
    assert required_permission("POST", "connections", ["smtp_profile", "smtp-01", "secret"]) == "secrets.change"
    assert required_permission("POST", "connections", ["smtp_profile", "new"]) == "system.configure"
    assert required_permission("POST", "connections", ["leg_sender"]) == "system.configure"
    assert is_known_secret("smtp.password.smtp-01") and not is_known_secret("smtp.password.smtp-1")
