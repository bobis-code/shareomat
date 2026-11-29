# -*- coding: utf-8 -*-
"""
File: shareomat/web/pages/connections.py

Purpose:
    "Verbindungen" (System): set up the outgoing mailbox (SMTP), the
    Swisseldex mailbox and the MQTT broker in the web UI, and «Zugangsdaten
    sichern» (step P7, concept 14.6).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Routes (relative to /connections):
        GET  /                               the page
        POST /<section>                      save settings (smtp | swisseldex | mqtt)
        POST /<section>/secret               set or delete the password (password again, audit)
        POST /credentials/export             write an encrypted credentials file to the backup folder
        POST /credentials/import             restore one from the backup folder (passphrase)
        POST /smtp_profile/new               a further e-mail sender (E5)
        POST /smtp_profile/<id>              change it
        POST /smtp_profile/<id>/delete       delete it (not while a LEG uses it)
        POST /smtp_profile/<id>/secret       its password (password again, audit)
        POST /leg_sender                     the sender of a LEG (form: leg, profile; "" = standard)
        GET  /credentials/<file>             download it (server.py, password again)

    A section set by the add-on options or the configuration file is shown
    with its origin and can't be changed here. Passwords are never shown;
    every change of one needs the password again and is audited without the
    value (secrets.change). SMTP applies at once; Swisseldex and MQTT after a
    restart.

    Swisseldex is set per LEG (E4, P8d): with several LEGs, one block per
    active LEG; its forms carry the LEG key (field `leg`) and are handled in
    that LEG. Only the original LEG can come from the add-on options.
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

from shareomat.config import SMTP_SECURITY_MODES
from shareomat.credentials_file import FILE_NAME, MIN_PASSPHRASE, CredentialsFileError, file_name, open_sealed, seal
from shareomat.database.audit import log_event
from shareomat.database.backup import backup_dir
from shareomat.database.connection_settings import (
    RESTART_NEEDED,
    SECTIONS,
    ConnectionSettingsError,
    delete_secret,
    effective_runtime,
    save_section,
    secret_is_set,
    secret_key,
    section_from_options,
    set_secret,
    stored_section,
)
from shareomat.database.community import leg_row_id_by_key, list_legs, original_leg_row_id
from shareomat.database.smtp_profiles import (
    STANDARD_LABEL,
    SmtpProfileError,
    choose_leg_profile,
    delete_profile,
    get_profile,
    leg_profile_id,
    legs_using,
    list_profiles,
    save_profile,
)
from shareomat.leg_context import use_leg
from shareomat.secret_store import resolve as resolve_secret, smtp_profile_password_key
from shareomat.secret_store import SecretStore, SecretStoreError, store_path
from shareomat.web.rendering import FormError, RequestContext, form_bool, render_page
from shareomat.web.state import get_state

_TITLES = {"smtp": "E-Mail-Versand (SMTP)", "swisseldex": "Swisseldex (Messdaten des Netzbetreibers)",
           "mqtt": "MQTT (Home Assistant, Emsomat)"}
_SECRET_SOURCE_TEXT = {
    "store": "hinterlegt (hier eingegeben)",
    "secrets_file": "hinterlegt (aus der Add-on-Option bzw. Geheimnisdatei, hier nicht änderbar)",
    "environment": "hinterlegt (aus der Umgebungsvariable, hier nicht änderbar)",
}


# ── Private helpers ──────────────────────────────────────────────────────────


def _section_view(ctx: RequestContext, section: str, leg: dict | None = None) -> dict:
    """One block of the page; `leg` is the LEG of a Swisseldex block when there are several (current LEG)."""
    runtime = get_state().runtime
    from_options = runtime is not None and section_from_options(runtime, section, ctx.db_path)
    stored = stored_section(ctx.db_path, section)
    further = leg is not None and leg["id"] != original_leg_row_id(ctx.db_path)
    if further:
        current = SECTIONS[section][0](**(stored or {}))      # a further LEG: only what was saved here
    else:
        current = getattr(runtime, section) if runtime is not None else SECTIONS[section][0]()
    values = {name: getattr(current, name) for name in SECTIONS[section][1]}
    secret_set, source = secret_is_set(ctx.db_path, section)
    return {
        "name": section, "title": _TITLES[section] + (f" – {leg['name']} ({leg['key']})" if leg else ""),
        "leg_key": leg["key"] if leg else "", "dom": f"{section}_{leg['key']}" if leg else section,
        "from_options": from_options, "stored": stored is not None,
        "values": values, "restart": section in RESTART_NEEDED,
        "secret_status": _SECRET_SOURCE_TEXT.get(source, "nicht hinterlegt"), "secret_set": secret_set,
        "secret_changeable": not from_options and source in ("", "store"),
    }


def _section_views(ctx: RequestContext) -> list[dict]:
    views = []
    legs = list_legs(ctx.db_path)
    for section in SECTIONS:
        if section == "swisseldex" and len(legs) > 1:
            for leg in legs:
                with use_leg(leg["id"]):
                    views.append(_section_view(ctx, section, leg))
        else:
            views.append(_section_view(ctx, section))
    return views


def _profile_views(ctx: RequestContext) -> list[dict]:
    views = []
    for profile in list_profiles(ctx.db_path):
        values = {name: getattr(profile.config, name) for name in SECTIONS["smtp"][1]}
        _, source = resolve_secret(ctx.db_path, smtp_profile_password_key(profile.id))
        views.append({"id": profile.id, "name": profile.name, "values": values,
                      "secret_set": bool(source), "secret_status": _SECRET_SOURCE_TEXT.get(source, "nicht hinterlegt"),
                      "used_by": legs_using(ctx.db_path, profile.id)})
    return views


def _leg_senders(ctx: RequestContext) -> list[dict]:
    rows = []
    for leg in list_legs(ctx.db_path):
        with use_leg(leg["id"]):
            rows.append({"key": leg["key"], "name": leg["name"], "profile": leg_profile_id(ctx.db_path)})
    return rows


def _profile_from_form(ctx: RequestContext) -> tuple[str, dict]:
    values = _values_from_form(ctx, "smtp")
    return (ctx.form.get("name") or "").strip(), values


def _profile_post(ctx: RequestContext, segments: list[str]) -> None:
    """POST /smtp_profile/...: create, change, delete a further sender or set its password."""
    try:
        if segments == ["new"]:
            name, values = _profile_from_form(ctx)
            profile_id = save_profile(ctx.db_path, None, name, values)
            log_event(ctx.db_path, "connection", f"smtp_profile.{profile_id}", "created", f"Absenderprofil «{name}» angelegt")
            get_state().set_flash(f"Absenderprofil «{name}» angelegt. Das Passwort kann jetzt hinterlegt werden.", ok=True)
            return
        if len(segments) < 1 or get_profile(ctx.db_path, segments[0]) is None:
            raise FormError("Dieses Absenderprofil gibt es nicht.")
        profile_id = segments[0]
        if len(segments) == 1:
            name, values = _profile_from_form(ctx)
            save_profile(ctx.db_path, profile_id, name, values)
            log_event(ctx.db_path, "connection", f"smtp_profile.{profile_id}", "changed", f"Absenderprofil «{name}» gespeichert")
            get_state().set_flash(f"Absenderprofil «{name}» gespeichert. Wirkt sofort.", ok=True)
            return
        if segments[1:] == ["delete"]:
            delete_profile(ctx.db_path, profile_id)
            log_event(ctx.db_path, "connection", f"smtp_profile.{profile_id}", "deleted", "Absenderprofil gelöscht")
            get_state().set_flash("Absenderprofil gelöscht.", ok=True)
            return
        if segments[1:] == ["secret"]:
            key = smtp_profile_password_key(profile_id)
            store = SecretStore(store_path(ctx.db_path))
            if ctx.form.get("delete") == "1":
                if store.delete(key):
                    log_event(ctx.db_path, "secrets", key, "deleted", "Passwort eines Absenderprofils gelöscht")
                get_state().set_flash("Passwort gelöscht.", ok=True)
                return
            value = (ctx.form.get("secret") or "").strip()
            if not value:
                raise FormError("Bitte das neue Passwort eingeben.")
            store.set(key, value)
            log_event(ctx.db_path, "secrets", key, "changed", "Passwort eines Absenderprofils neu hinterlegt")
            get_state().set_flash("Passwort hinterlegt.", ok=True)
            return
    except (SmtpProfileError, SecretStoreError) as exc:
        raise FormError(str(exc))
    raise FormError("Unbekannte Aktion.")


def _choose_leg_sender(ctx: RequestContext) -> None:
    key = (ctx.form.get("leg") or "").strip()
    row_id = leg_row_id_by_key(ctx.db_path, key)
    if row_id is None:
        raise FormError("Diese LEG gibt es nicht.")
    profile_id = (ctx.form.get("profile") or "").strip()
    with use_leg(row_id):
        try:
            choose_leg_profile(ctx.db_path, profile_id)
        except SmtpProfileError as exc:
            raise FormError(str(exc))
    label = STANDARD_LABEL if not profile_id else f"Profil {get_profile(ctx.db_path, profile_id).name}"
    log_event(ctx.db_path, "connection", f"leg_sender.{key}", "changed", f"Absender von {key}: {label}")
    get_state().set_flash(f"Absender von {key}: {label}. Wirkt sofort.", ok=True)


def _leg_of_form(ctx: RequestContext, section: str):
    """use_leg() for the LEG named in the form (Swisseldex only), else no change; refuses an unknown LEG."""
    key = (ctx.form.get("leg") or "").strip()
    if not key:
        return nullcontext()
    row_id = leg_row_id_by_key(ctx.db_path, key) if section == "swisseldex" else None
    if row_id is None:
        raise FormError("Diese LEG gibt es nicht.")
    return use_leg(row_id)


def _audit_id(ctx: RequestContext, section: str) -> str:
    key = (ctx.form.get("leg") or "").strip()
    return f"{section}.{key}" if key else section


def _values_from_form(ctx: RequestContext, section: str) -> dict:
    names = SECTIONS[section][1]
    values: dict = {"enabled": form_bool(ctx, "enabled")}
    raw_port = (ctx.form.get("port") or "").strip()
    if not raw_port.isdigit():
        raise FormError("Der Port muss eine Zahl sein.")
    values["port"] = int(raw_port)
    for name in names:
        if name in ("enabled", "port"):
            continue
        if name == "tls_enabled":
            values[name] = form_bool(ctx, name)
        else:
            values[name] = (ctx.form.get(name) or "").strip()
    return values


def _refresh_runtime(ctx: RequestContext) -> None:
    """Make the web UI values effective for the running program (SMTP at once)."""
    state = get_state()
    if state.runtime is not None:
        state.register_runtime(effective_runtime(ctx.db_path, state.runtime))


def _credential_files(ctx: RequestContext) -> list[str]:
    if ctx.runtime is None:
        return []
    folder = backup_dir(ctx.runtime)
    if not folder.is_dir():
        return []
    return sorted((p.name for p in folder.iterdir() if FILE_NAME.match(p.name) and p.is_file()), reverse=True)


def _save_settings(ctx: RequestContext, section: str) -> None:
    runtime = get_state().runtime
    if runtime is not None and section_from_options(runtime, section, ctx.db_path):
        raise FormError("Diese Verbindung kommt aus der Add-on-Option bzw. Konfigurationsdatei und lässt sich "
                        "hier nicht ändern.")
    try:
        save_section(ctx.db_path, section, _values_from_form(ctx, section))
    except ConnectionSettingsError as exc:
        raise FormError(str(exc))
    log_event(ctx.db_path, "connection", _audit_id(ctx, section), "changed", f"{_TITLES[section]} gespeichert")
    _refresh_runtime(ctx)
    note = " Wirkt nach einem Neustart von Shareomat." if section in RESTART_NEEDED else " Wirkt sofort."
    get_state().set_flash(f"{_TITLES[section]} gespeichert.{note}", ok=True)


def _save_secret(ctx: RequestContext, section: str) -> None:
    view = _section_view(ctx, section)
    if not view["secret_changeable"]:
        raise FormError("Dieses Passwort kommt aus der Add-on-Option bzw. Umgebung und lässt sich hier nicht ändern.")
    key = secret_key(ctx.db_path, section)
    try:
        if ctx.form.get("delete") == "1":
            if delete_secret(ctx.db_path, section):
                log_event(ctx.db_path, "secrets", key, "deleted", f"Passwort {_TITLES[section]} gelöscht")
            get_state().set_flash("Passwort gelöscht.", ok=True)
        else:
            value = (ctx.form.get("secret") or "").strip()
            if not value:
                raise FormError("Bitte das neue Passwort eingeben.")
            set_secret(ctx.db_path, section, value)
            log_event(ctx.db_path, "secrets", key, "changed", f"Passwort {_TITLES[section]} neu hinterlegt")
            get_state().set_flash("Passwort hinterlegt.", ok=True)
    except ConnectionSettingsError as exc:
        raise FormError(f"Passwort nicht gespeichert: {exc}")
    _refresh_runtime(ctx)


def _export_credentials(ctx: RequestContext) -> None:
    if ctx.runtime is None:
        raise FormError("Keine Laufzeitkonfiguration: Sicherungsordner unbekannt.")
    passphrase = ctx.form.get("passphrase") or ""
    if passphrase != (ctx.form.get("passphrase_repeat") or ""):
        raise FormError("Die beiden Passphrasen stimmen nicht überein.")
    try:
        values = SecretStore(store_path(ctx.db_path)).items()
    except SecretStoreError as exc:
        raise FormError(f"Geheimnisspeicher nicht lesbar: {exc}")
    if not values:
        raise FormError("Hier sind keine Zugangsdaten hinterlegt; Werte aus der Add-on-Option bzw. Umgebung sind "
                        "dort gesichert.")
    try:
        content = seal(values, passphrase)
    except CredentialsFileError as exc:
        raise FormError(str(exc))
    folder = backup_dir(ctx.runtime)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / file_name(datetime.now(timezone.utc))
    if target.exists():
        raise FormError("Eine Datei mit diesem Zeitstempel besteht bereits. Bitte kurz warten.")
    with target.open("xb") as handle:
        handle.write(content)
    log_event(ctx.db_path, "secrets", target.name, "exported", f"{len(values)} Zugangsdaten verschlüsselt gesichert")
    get_state().set_flash(f"Zugangsdaten verschlüsselt gesichert: {target.name} (im Sicherungsordner).", ok=True)


def _import_credentials(ctx: RequestContext) -> None:
    name = (ctx.form.get("file") or "").strip()
    if not FILE_NAME.match(name) or name not in _credential_files(ctx):
        raise FormError("Bitte eine Zugangsdaten-Datei aus dem Sicherungsordner wählen.")
    path = backup_dir(ctx.runtime) / name
    try:
        values = open_sealed(path.read_bytes(), ctx.form.get("passphrase") or "")
        keys = SecretStore(store_path(ctx.db_path)).set_many(values)
    except (CredentialsFileError, SecretStoreError, OSError) as exc:
        raise FormError(f"Zugangsdaten nicht übernommen: {exc}")
    log_event(ctx.db_path, "secrets", name, "imported", f"{len(keys)} Zugangsdaten übernommen")
    _refresh_runtime(ctx)
    get_state().set_flash(f"{len(keys)} Zugangsdaten übernommen. Swisseldex und MQTT nach einem Neustart.", ok=True)


# ── Public functions ─────────────────────────────────────────────────────────


def credentials_file_path(ctx_runtime, name: str) -> Path | None:
    """The credentials file `name` in the backup folder, or None (only generated names)."""
    if ctx_runtime is None or not FILE_NAME.match(name or ""):
        return None
    path = backup_dir(ctx_runtime) / name
    return path if path.is_file() and not path.is_symlink() else None


def handle_get(ctx: RequestContext) -> str:
    return render_page(
        "connections/edit.html", ctx, "connections",
        sections=_section_views(ctx), smtp_security_modes=SMTP_SECURITY_MODES,
        smtp_profiles=_profile_views(ctx), leg_senders=_leg_senders(ctx), standard_label=STANDARD_LABEL,
        credential_files=_credential_files(ctx), min_passphrase=MIN_PASSPHRASE,
    )


def handle_post(ctx: RequestContext) -> str | None:
    segments = ctx.segments
    if segments == ["credentials", "export"]:
        _export_credentials(ctx)
        return None
    if segments == ["credentials", "import"]:
        _import_credentials(ctx)
        return None
    if segments[:1] == ["smtp_profile"]:
        _profile_post(ctx, segments[1:])
        return None
    if segments == ["leg_sender"]:
        _choose_leg_sender(ctx)
        return None
    if len(segments) == 1 and segments[0] in SECTIONS:
        with _leg_of_form(ctx, segments[0]):
            _save_settings(ctx, segments[0])
        return None
    if len(segments) == 2 and segments[0] in SECTIONS and segments[1] == "secret":
        with _leg_of_form(ctx, segments[0]):
            _save_secret(ctx, segments[0])
        return None
    raise FormError("Unbekannte Aktion.")

