# -*- coding: utf-8 -*-
"""Step P7 (concept 14.6): connections set up in the web UI, the order of the sources, passwords only as
status, and «Zugangsdaten sichern» as a file encrypted with a passphrase."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from shareomat.config import PathConfig, RuntimeConfig, SmtpConfig, _provided_sections
from shareomat.credentials_file import CredentialsFileError, open_sealed, seal
from shareomat.database.audit import list_events
from shareomat.database.connection_settings import effective_runtime, save_section, stored_section
from shareomat.database.sqlite import init_db
from shareomat.secret_store import SMTP_PASSWORD, SWISSELDEX_PASSWORD, SecretStore, register_fixed_secrets, store_path
from shareomat.security.permissions import required_permission
from shareomat.web.pages import connections
from shareomat.web.rendering import FormError, RequestContext
from shareomat.web.state import get_state

SECRET = "TEST-SMTP-GEHEIM-7f3a"
PASSPHRASE = "eine lange Test-Passphrase"


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "data" / "shareomat.db"
    init_db(path)
    runtime = RuntimeConfig(paths=PathConfig(inbox=tmp_path / "i", archive=tmp_path / "a", reports=tmp_path / "r",
                                             state=tmp_path / "state", backups=tmp_path / "sicherungen"))
    get_state().register_db(path)
    get_state().register_runtime(runtime)
    return path


def _post(*segments, **form):
    return connections.handle_post(RequestContext(method="POST", ingress_path="", segments=list(segments), form=form))


def _page() -> str:
    return connections.handle_get(RequestContext(method="GET", ingress_path=""))


# ── the encrypted file ───────────────────────────────────────────────────────


def test_the_credentials_file_round_trips_and_holds_no_readable_value():
    content = seal({SMTP_PASSWORD: SECRET}, PASSPHRASE)
    assert SECRET.encode() not in content and json.loads(content)["format"] == "shareomat-zugangsdaten-1"
    assert open_sealed(content, PASSPHRASE) == {SMTP_PASSWORD: SECRET}


@pytest.mark.parametrize("change", ["passphrase", "ciphertext", "created_at"])
def test_a_wrong_passphrase_or_a_changed_file_is_refused_without_a_value(change):
    data = json.loads(seal({SMTP_PASSWORD: SECRET}, PASSPHRASE))
    passphrase = PASSPHRASE
    if change == "passphrase":
        passphrase = PASSPHRASE + "x"
    elif change == "ciphertext":
        data["ciphertext"] = data["ciphertext"][:-4] + ("AAAA" if not data["ciphertext"].endswith("AAAA") else "BBBB")
    else:
        data["created_at"] = "2000-01-01T00:00:00+00:00"
    with pytest.raises(CredentialsFileError) as info:
        open_sealed(json.dumps(data).encode(), passphrase)
    assert SECRET not in str(info.value)


def test_a_short_passphrase_is_refused():
    with pytest.raises(CredentialsFileError, match="mindestens"):
        seal({SMTP_PASSWORD: SECRET}, "kurz")


# ── order of the sources ─────────────────────────────────────────────────────


def test_an_addon_section_counts_only_when_switched_on_or_naming_a_user():
    assert _provided_sections({"smtp": {"enabled": False, "host": "smtp.gmail.com", "username": ""}}) == frozenset()
    assert _provided_sections({"smtp": {"enabled": True}, "swisseldex": {"username": "u"}}) == {"smtp", "swisseldex"}


def test_web_values_fill_what_the_options_leave_open_and_never_win_over_them(db):
    save_section(db, "smtp", {"enabled": True, "host": "mail.example.ch", "port": 587, "security": "starttls",
                              "username": "u", "from_address": "lev@example.ch", "from_name": "Test-LEG"})
    SecretStore(store_path(db)).set(SMTP_PASSWORD, SECRET)
    open_runtime = RuntimeConfig(paths=get_state().runtime.paths)
    smtp = effective_runtime(db, open_runtime).smtp
    assert (smtp.enabled, smtp.host, smtp.port, smtp.password) == (True, "mail.example.ch", 587, SECRET)
    from_options = replace(open_runtime, smtp=SmtpConfig(enabled=True, host="aus.option.ch"),
                           provided_sections=frozenset({"smtp"}))
    assert effective_runtime(db, from_options).smtp.host == "aus.option.ch"


# ── the page ─────────────────────────────────────────────────────────────────


def test_smtp_saved_on_the_page_applies_at_once(db):
    _post("smtp", enabled="on", host="mail.example.ch", port="465", security="ssl", username="u",
          from_address="lev@example.ch", from_name="Test-LEG")
    assert get_state().runtime.smtp.host == "mail.example.ch"
    assert stored_section(db, "smtp")["port"] == 465


def test_swisseldex_and_mqtt_need_a_restart_and_bad_values_are_refused(db):
    _post("swisseldex", enabled="on", host="datahub.example.ch", port="21", username="u")
    with pytest.raises(FormError, match="Port"):
        _post("mqtt", enabled="on", broker="broker.example.ch", port="70000", username="")
    with pytest.raises(FormError, match="Server"):
        _post("mqtt", enabled="on", broker="", port="1883", username="")


def test_a_section_from_the_options_is_shown_and_not_changeable(db):
    get_state().register_runtime(replace(get_state().runtime, smtp=SmtpConfig(enabled=True, host="aus.option.ch"),
                                         provided_sections=frozenset({"smtp"})))
    register_fixed_secrets({SMTP_PASSWORD: (SECRET, "secrets_file")})
    html = _page()
    assert "aus.option.ch" in html and "hier nicht änderbar" in html and SECRET not in html
    with pytest.raises(FormError, match="nicht ändern"):
        _post("smtp", enabled="on", host="x.example.ch", port="465", security="ssl", from_address="a@example.ch")
    with pytest.raises(FormError, match="nicht ändern"):
        _post("smtp", "secret", secret="neu")


def test_a_password_is_never_shown_and_audited_without_its_value(db):
    _post("swisseldex", "secret", secret=SECRET)
    html = _page()
    assert SECRET not in html and "hinterlegt (hier eingegeben)" in html
    _post("swisseldex", "secret", delete="1")
    assert not SecretStore(store_path(db)).has(SWISSELDEX_PASSWORD)
    events = list_events(db, entity="secrets")
    assert {e.action for e in events} >= {"changed", "deleted"} and not [e for e in events if SECRET in e.detail]


def test_credentials_are_exported_encrypted_and_restored_with_the_passphrase(db, tmp_path, monkeypatch):
    _post("smtp", "secret", secret=SECRET)
    _post("credentials", "export", passphrase=PASSPHRASE, passphrase_repeat=PASSPHRASE)
    [name] = connections._credential_files(RequestContext(method="GET", ingress_path=""))
    assert SECRET.encode() not in (tmp_path / "sicherungen" / name).read_bytes()
    monkeypatch.setenv("SHAREOMAT_SECRET_STORE_PATH", str(tmp_path / "neuer-rechner" / "secrets.json"))
    with pytest.raises(FormError, match="Passphrase falsch"):
        _post("credentials", "import", file=name, passphrase="falsche Passphrase!!")
    _post("credentials", "import", file=name, passphrase=PASSPHRASE)
    assert SecretStore(store_path(db)).get(SMTP_PASSWORD) == SECRET
    with pytest.raises(FormError):
        _post("credentials", "import", file="../secrets.json", passphrase=PASSPHRASE)


def test_passwords_and_the_credentials_file_need_the_password_again():
    assert required_permission("POST", "connections", ["smtp", "secret"]) == "secrets.change"
    assert required_permission("POST", "connections", ["credentials", "export"]) == "secrets.change"
    assert required_permission("GET", "connections", ["credentials", "x.json"]) == "secrets.change"
    assert required_permission("POST", "connections", ["smtp"]) == "system.configure"
    assert required_permission("GET", "connections", []) == "view"
