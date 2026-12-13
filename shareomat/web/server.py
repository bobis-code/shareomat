# -*- coding: utf-8 -*-
"""
File: shareomat/web/server.py

Purpose:
    Minimal HTTP server for the Shareomat admin web interface — works
    standalone (Docker) and behind Home Assistant Ingress. Owns HTTP
    routing, file upload/download handling, and server lifecycle.
    Replaces the old shareomat/ha/ingress.py.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    No separate router/request/response framework — routing is a plain
    dict dispatch by the first path segment, and each web/pages/* module
    handles its own sub-routes (new/edit/toggle) via ctx.segments. See
    SHAREOMAT_UMBAU_STRUKTUR.md §10.

    Access control (shareomat/web/login.py): apart from the static files and
    the login pages, every request — pages, downloads, print views, uploads,
    actions — first passes login.gate(), which needs a valid login session
    and the permission for the action, BEFORE any body is read. Data-changing
    requests only happen via POST, each checked against the session's own
    CSRF token (see web/rendering.py) and a same-origin check.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from shareomat.config import DEFAULT_WEB_BIND
from shareomat.security.context import current_principal, set_principal
from shareomat.security.permissions import required_permission
from shareomat.web import login
from shareomat.web.navigation import url_for
from shareomat.web.pages import (
    account,
    analysis,
    apps,
    automation,
    billing,
    checklist,
    community,
    connections,
    contract,
    data_export,
    dashboard,
    legs as legs_page,
    users as users_page,
    documents,
    email_templates,
    external_data,
    invoices,
    meter_data,
    meters,
    participants,
    settings as settings_page,
    setup,
    tariffs,
)
from shareomat.web.rendering import FormError, Redirect, RequestContext, check_csrf, render_page
from shareomat.web.state import get_state

logger = logging.getLogger(__name__)

# HTML pages (concept 14.3): scripts, styles, images, forms and frames only from Shareomat itself.
# 'unsafe-inline' stays for now: the templates use inline handlers (onchange=...) and style attributes.
# It still blocks scripts, images and connections from other sites.
_HTML_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
             "img-src 'self' data:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'")

__all__ = ["WebServer", "get_state"]

_STATIC_DIR = Path(__file__).resolve().parent / "static"
# Return targets of forms (return_to=checklist / declaration): only these shapes are accepted, never a free URL.
_RETURN_MONTH = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])")
_RETURN_NUMBER = re.compile(r"[0-9]{1,12}")
_ALLOWED_DOCUMENT_EXT = {".pdf", ".jpg", ".jpeg", ".png"}
_MAX_DOCUMENT_BYTES = 20 * 1024 * 1024  # 20 MB per signed declaration
_DOCUMENT_MIME = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
_SOCKET_TIMEOUT_SECONDS = 30
_UPLOAD_CHUNK_SIZE = 64 * 1024  # 64 KB chunks for binary streaming
_MAX_UPLOAD_SECONDS = 120  # Total time budget per upload
_MAX_FORM_BYTES = 2 * 1024 * 1024        # normal admin forms (logged in)
_MAX_PUBLIC_FORM_BYTES = 16 * 1024       # login / first-login / logout (reachable without a session)


class _LiveEnergyUnavailable:
    """Stands in for the Live-Energie page if it cannot be loaded."""

    @staticmethod
    def handle_get(ctx: RequestContext) -> str:
        return render_page(
            "placeholders/coming_soon.html", ctx, "live_energy", title="Live-Energie nicht verfügbar",
            description="Live-Energie konnte nicht geladen werden. Details stehen im Add-on-Log. Verwaltung und Abrechnung sind nicht betroffen.",
        )

    @staticmethod
    def handle_post(ctx: RequestContext) -> None:
        raise FormError("Live-Energie ist derzeit nicht verfügbar.")


def _load_live_energy_page():
    try:
        from shareomat.web.pages import live_energy
    except Exception:
        logger.exception("Live-Energie page could not be loaded; the rest of the administration continues")
        return _LiveEnergyUnavailable
    return live_energy


_PAGE_MODULES = {
    "": dashboard,
    "account": account,
    "setup": setup,
    "community": community,
    "participants": participants,
    "meters": meters,
    "tariffs": tariffs,
    "contract": contract,
    "checklist": checklist,
    "email_templates": email_templates,
    "documents": documents,
    "meter_data": meter_data,
    "analysis": analysis,
    "billing": billing,
    "invoices": invoices,
    "data_export": data_export,
    "automation": automation,
    "live_energy": _load_live_energy_page(),
    "settings": settings_page,
    "connections": connections,
    "legs": legs_page,
    "users": users_page,
    "external_data": external_data,
    "apps": apps,
}


class _CsrfRejected(Exception):
    """Multipart upload with a wrong/missing CSRF token — refused before anything is stored."""


def _candidate_names(directory: Path, filename: str):
    """`filename`, then `name-2.ext`, `name-3.ext`, ... in `directory`."""
    first = directory / filename
    yield first
    n = 2
    while True:
        yield directory / f"{first.stem}-{n}{first.suffix}"
        n += 1


def _publish_upload(temp: Path, directory: Path, filename: str) -> Path:
    """Move the finished upload `temp` to the first free name — atomically, never replacing a file.

    Claiming the name and publishing the content is one step (`os.link` fails if the name exists), so two
    parallel uploads of the same name can't both pick it (audit round 7 P1-V7-01). On file systems without
    hard links the name is reserved with O_EXCL first; that empty file is ours alone, so replacing it is safe.
    """
    for target in _candidate_names(directory, filename):
        try:
            os.link(temp, target)
        except FileExistsError:
            continue
        except OSError:
            try:
                os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            except FileExistsError:
                continue
            try:
                temp.replace(target)
            except OSError:
                target.unlink(missing_ok=True)      # our own empty reservation, never someone else's file
                raise
            return target
        temp.unlink()
        return target


def _flatten_qs(query: str) -> dict[str, str]:
    """Parse a query/body string into a single-value-per-key dict (last value wins)."""
    parsed = parse_qs(query, keep_blank_values=True)
    return {k: v[-1] for k, v in parsed.items()}


class _Handler(BaseHTTPRequestHandler):
    """HTTP request handler for the Shareomat admin web interface.

    Every request needs a Shareomat login session (also behind Home
    Assistant Ingress) — see shareomat/web/login.py.
    """

    def setup(self) -> None:
        """Apply the socket read/write timeout on top of the base handler's setup."""
        super().setup()
        self.connection.settimeout(_SOCKET_TIMEOUT_SECONDS)
        self.pending_cookies: list[str] = []
        self._static_response = False
        self._html_response = False

    def end_headers(self) -> None:
        """Security headers on every response; login cookies set during this request."""
        for cookie in getattr(self, "pending_cookies", []):
            self.send_header("Set-Cookie", cookie)
        self.pending_cookies = []
        if not getattr(self, "_static_response", False):
            self.send_header("Cache-Control", "no-store")
            self.send_header("Pragma", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        # Home Assistant shows the add-on in an iframe of its own (same) origin.
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Content-Security-Policy",
                         _HTML_CSP if getattr(self, "_html_response", False) else "frame-ancestors 'self'")
        self._html_response = False
        super().end_headers()

    def log_message(self, fmt, *args) -> None:
        """Route BaseHTTPRequestHandler's access log through the module logger at debug level."""
        logger.debug("Web: " + fmt, *args)

    def _ingress_path(self) -> str:
        """Return the HA proxy path prefix so forms and links work behind Ingress."""
        return self.headers.get("X-Ingress-Path", "").rstrip("/")

    def _send_html(self, html: str, *, status: int = 200) -> None:
        body = html.encode("utf-8")
        self._html_response = True
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def _serve_maintenance(self) -> bool:
        """In maintenance mode every address (but the static files) gets the maintenance page, 503."""
        info = get_state().maintenance
        if info is None:
            return False
        from shareomat.web.maintenance import render_maintenance
        self._send_html(render_maintenance(info), status=503)
        return True

    def _serve_static_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self.send_response(404)
            self.end_headers()
            return
        size = path.stat().st_size
        self._static_response = True
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        with path.open("rb") as f:
            shutil.copyfileobj(f, self.wfile, length=1024 * 1024)

    # ── GET ──────────────────────────────────────────────────────────────

    def _leg_scope(self):
        """The LEG of this request from its address (/leg/<key>/…), as a use_leg() block; None for an unknown key.

        The prefix is removed from self.path, so routing stays as it was. Without a prefix the first LEG
        applies. Links carry /leg/<key> only once there is more than one LEG (shareomat.web.navigation).
        """
        from shareomat.database.community import leg_row_id_by_key, list_legs
        from shareomat.leg_context import use_leg

        db_path = get_state().db_path
        raw = urlparse(self.path)
        parts = raw.path.split("/")
        legs = list_legs(db_path) if db_path is not None else []
        self.leg_from_address = len(parts) >= 3 and parts[1] == "leg"     # read by login.gate
        if self.leg_from_address:
            row_id = leg_row_id_by_key(db_path, unquote(parts[2])) if db_path is not None else None
            if row_id is None:
                return None
            rest = "/" + "/".join(parts[3:])
            self.path = rest + (f"?{raw.query}" if raw.query else "")
            key = unquote(parts[2])
            return use_leg(row_id, f"/leg/{key}" if len(legs) > 1 else "")
        if len(legs) > 1:
            return use_leg(legs[0]["id"], f"/leg/{legs[0]['key']}")
        return use_leg(None)

    def _not_found(self) -> None:
        self.send_response(404)
        self.end_headers()

    def do_GET(self) -> None:
        """Static files and login pages are public; everything else only behind the login gate."""
        try:
            scope = self._leg_scope()
            if scope is None:
                self._not_found()
                return
            with scope:
                self._do_get()
        finally:
            set_principal(None)

    def _do_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        ingress_path = self._ingress_path()

        if path == "/static/app.css":
            self._serve_static_file(_STATIC_DIR / "app.css", "text/css; charset=utf-8")
            return
        if path == "/static/banner.png":
            self._serve_static_file(_STATIC_DIR / "banner.png", "image/png")
            return
        if self._serve_maintenance():
            return
        if path in login.PUBLIC_PATHS:
            login.handle_public(self, "GET", path, ingress_path, None, _flatten_qs(parsed.query))
            return

        gate_segments = [unquote(s) for s in path.split("/") if s]
        gate_route = gate_segments[0].replace("-", "_") if gate_segments else ""
        if not self._gate("GET", path, ingress_path, gate_route, gate_segments[1:]):
            return

        segments = [unquote(s) for s in path.split("/") if s]
        if len(segments) == 4 and segments[0] == "contract" and segments[1] == "participants" and segments[3] == "document":
            self._serve_signed_document(segments[2])
            return
        if len(segments) == 3 and segments[0] == "settings" and segments[1] == "backup":
            self._serve_backup(segments[2], ingress_path)
            return
        if len(segments) == 3 and segments[0] == "data-export" and segments[2] == "download":
            self._serve_export(segments[1], ingress_path)
            return
        if len(segments) == 3 and segments[0] == "connections" and segments[1] == "credentials":
            self._serve_credentials_file(segments[2], ingress_path)
            return
        if len(segments) == 3 and segments[0] == "invoices" and segments[2] == "pdf":
            self._serve_invoice_pdf(segments[1:], _flatten_qs(parsed.query), ingress_path)
            return
        if len(segments) == 5 and segments[0] == "contract" and segments[1] == "participants" \
                and segments[3] == "welcome" and segments[4] == "pdf":
            self._serve_welcome_pdf(segments[2], ingress_path)
            return
        if segments == ["checklist", "notice-pdf"] or (
                len(segments) == 4 and segments[0] == "documents" and segments[1] == "notices" and segments[3] == "pdf"):
            self._serve_notice_pdf(segments, _flatten_qs(parsed.query), ingress_path)
            return
        # URLs use hyphens ("meter-data"), but route names (_PAGE_MODULES keys,
        # ROUTE_PATHS keys, url_for() arguments) use underscores throughout —
        # normalize once here so route always means the same thing everywhere.
        route = segments[0].replace("-", "_") if segments else ""
        page = _PAGE_MODULES.get(route)
        if page is None:
            self.send_response(404)
            self.end_headers()
            return

        ctx = RequestContext(
            method="GET",
            ingress_path=ingress_path,
            segments=segments[1:],
            query=_flatten_qs(parsed.query),
        )
        try:
            html = page.handle_get(ctx)
        except Exception:
            # Never let an unexpected exception kill the connection with no response at
            # all — behind a reverse proxy (e.g. HA Ingress) that shows up as a bare
            # "502 Bad Gateway" with no clue what happened. Log the real traceback and
            # return a page that at least explains something broke.
            logger.exception("Unhandled error rendering GET %s", path)
            self._send_html(
                "<h1>Interner Fehler</h1><p>Beim Laden der Seite ist ein unerwarteter Fehler "
                "aufgetreten. Details stehen im Add-on-Log.</p>",
                status=500,
            )
            return
        self._send_html(html)

    # ── POST ─────────────────────────────────────────────────────────────

    def _parse_urlencoded_form(self, max_bytes: int = _MAX_FORM_BYTES) -> dict[str, str] | None:
        """The form fields, or None (after a 413 response) when the body is larger than max_bytes."""
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = -1
        if length > max_bytes or length < 0:
            self.send_response(413)
            self.send_header("Content-Length", "0")
            self.end_headers()
            self.close_connection = True
            return None
        if length == 0:
            return {}
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        return _flatten_qs(body)

    def do_POST(self) -> None:
        """Login pages are public; every other POST only behind the gate, which runs before the body is read."""
        try:
            scope = self._leg_scope()
            if scope is None:
                self._not_found()
                return
            with scope:
                self._do_post()
        finally:
            set_principal(None)

    def _gate(self, method: str, path: str, ingress_path: str, route: str, segments: list[str]) -> bool:
        return login.gate(self, method, path, ingress_path, route, segments)

    def _do_post(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        ingress_path = self._ingress_path()
        content_type = self.headers.get("Content-Type", "")

        if self._serve_maintenance():
            return
        if path in login.PUBLIC_PATHS:
            form = self._parse_urlencoded_form(_MAX_PUBLIC_FORM_BYTES)
            if form is not None:
                login.handle_public(self, "POST", path, ingress_path, form, {})
            return
        if path == "/logout":
            form = self._parse_urlencoded_form(_MAX_PUBLIC_FORM_BYTES)
            if form is not None:
                login.handle_logout(self, ingress_path, form)
            return

        gate_segments = [unquote(s) for s in path.split("/") if s]
        gate_route = gate_segments[0].replace("-", "_") if gate_segments else ""
        if not self._gate("POST", path, ingress_path, gate_route, gate_segments[1:]):
            return          # nothing read, nothing stored, nothing run

        segments = [unquote(s) for s in path.split("/") if s]
        route = segments[0].replace("-", "_") if segments else ""
        page = _PAGE_MODULES.get(route)
        if page is None or not hasattr(page, "handle_post"):
            self.send_response(404)
            self.end_headers()
            return

        if "multipart/form-data" in content_type and route == "contract" and len(segments) == 4 \
                and segments[1] == "participants" and segments[3] == "confirm":
            form = self._receive_signed_document(segments[2], content_type)
            if form is None:
                self._redirect(url_for(ingress_path, "contract"))
                return
        else:
            form = self._parse_urlencoded_form()
            if form is None:
                return
        ctx = RequestContext(method="POST", ingress_path=ingress_path, segments=segments[1:], form=form)

        try:
            check_csrf(ctx)
            self._check_recent_auth(route, segments[1:], form)
            redirect_to = page.handle_post(ctx)
        except FormError as exc:
            get_state().set_flash(str(exc), ok=False)
            redirect_to = None
            self._discard_unreferenced_upload(form.get("_uploaded_location", ""))
        except Redirect as exc:
            redirect_to = exc.location
        except Exception:
            # Same reasoning as do_GET: an unhandled exception here must never just
            # drop the connection (looks like "502 Bad Gateway" through a proxy) — turn
            # it into a normal flash-and-redirect so the user sees *something* and the
            # real cause is in the log.
            logger.exception("Unhandled error handling POST %s", path)
            get_state().set_flash(
                "Unerwarteter Fehler — Details stehen im Add-on-Log.", ok=False,
            )
            redirect_to = None

        if redirect_to is None and form.get("return_to") == "automation":
            # Forms of the control page post to the existing pages and come back here (fixed target, own LEG key).
            key = form.get("return_leg", "")
            redirect_to = self._automation_address(ingress_path, key) + "#" + quote(form.get("return_anchor", ""), safe="")
        if redirect_to is None and form.get("return_to") == "invoice_settings":
            # The bank-account forms: an error stays on the settings tab, where it can be read (ADR-0038).
            redirect_to = url_for(ingress_path, "invoices") + "?tab=settings"
        if redirect_to is None and form.get("return_to") == "checklist":
            # Forms on the checklist post to the existing pages and come back here.
            # Only this fixed target is accepted (no open redirect).
            participant = form.get("return_participant") or ""
            query = [f"p={quote(participant, safe='')}"] if participant else []
            if _RETURN_MONTH.fullmatch(form.get("return_month") or ""):
                query.append(f"m={form['return_month']}")
            redirect_to = url_for(ingress_path, "checklist") + ("?" + "&".join(query) if query else "") + (
                "#detail" if participant else "")
        if redirect_to is None and form.get("return_to") == "declaration":
            # Forms on one participant's Beitritt page come back to that page; only a number is accepted.
            assignment = form.get("return_assignment") or ""
            if _RETURN_NUMBER.fullmatch(assignment):
                redirect_to = url_for(ingress_path, "contract", suffix=f"/participants/{int(assignment)}/declaration")
        if redirect_to is None:
            redirect_to = url_for(ingress_path, route)
        self._redirect(redirect_to)

    def _automation_address(self, ingress_path: str, key: str) -> str:
        """The control page of the LEG `key` if it exists, else of the current LEG."""
        from shareomat.database.community import list_legs
        db_path = get_state().db_path
        legs = list_legs(db_path) if db_path is not None else []
        if len(legs) > 1 and any(leg["key"] == key for leg in legs):
            return f"{ingress_path}/leg/{key}/automation"
        return url_for(ingress_path, "automation")

    _RECENT_AUTH_MESSAGES = {
        "payment_profile.change": "Zur Sicherheit bitte Ihr Shareomat-Passwort eingeben, um das Bankkonto zu ändern.",
        "backup.manage": "Zur Sicherheit bitte Ihr Shareomat-Passwort eingeben (Sicherungen enthalten alle Daten).",
        "raw_backup.configure": "Zur Sicherheit bitte Ihr Shareomat-Passwort eingeben, um die Rohdatensicherung zu ändern.",
        "secrets.change": "Zur Sicherheit bitte Ihr Shareomat-Passwort eingeben, um Zugangsdaten zu ändern.",
        "legs.manage": "Zur Sicherheit bitte Ihr Shareomat-Passwort eingeben, um LEGs anzulegen oder zu archivieren.",
        "users.manage": "Zur Sicherheit bitte Ihr Shareomat-Passwort eingeben, um Benutzer oder Rechte zu ändern.",
        "automation.manage": "Zur Sicherheit bitte Ihr Shareomat-Passwort eingeben, um die Automatik zu ändern.",
        "data.export": "Zur Sicherheit bitte Ihr Shareomat-Passwort eingeben, um Daten zu exportieren.",
    }

    def _check_recent_auth(self, route: str, segments: list[str], form: dict) -> None:
        """Bank account and backups need the password again if the last entry is over 10 minutes old."""
        principal = current_principal()
        message = self._RECENT_AUTH_MESSAGES.get(required_permission("POST", route, segments))
        if principal is None or message is None:
            return
        if not login.recent_auth_required(principal):
            return
        if not login.confirm_recent_auth(principal, form.get("confirm_password", "")):
            raise FormError(message)

    # ── Backups ("Sicherung erstellen" on the settings page) ───────────

    def _serve_backup(self, name: str, ingress_path: str) -> None:
        """Download one backup ZIP: only generated names, only from the backup folder, only after a recent password entry."""
        from shareomat.database.audit import log_event
        from shareomat.database.backup import backup_dir, find_backup

        state = get_state()
        principal = current_principal()
        if principal is None or login.recent_auth_required(principal):
            state.set_flash("Zum Herunterladen einer Sicherung bitte zuerst Ihr Passwort bestätigen.", ok=False)
            self._redirect(url_for(ingress_path, "settings"))
            return
        info = find_backup(backup_dir(state.runtime), name) if state.runtime and state.db_path else None
        if info is None:
            self.send_response(404)
            self.end_headers()
            return
        log_event(state.db_path, "backup", info.name, "downloaded", f"{info.size} Bytes")
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{info.name}"')
        self.send_header("Content-Length", str(info.size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with info.path.open("rb") as handle:
            shutil.copyfileobj(handle, self.wfile, length=1024 * 1024)

    def _serve_export(self, job_id: str, ingress_path: str) -> None:
        """Download a finished data export: only the user who made it, only in its LEG (ADR-0029)."""
        from shareomat.database.audit import log_event

        state = get_state()
        job = data_export.downloadable(state.db_path, job_id) if state.db_path else None
        try:
            handle = job.path.open("rb") if job is not None else None
        except OSError:
            handle = None
        if handle is None:
            state.set_flash("Diesen Export gibt es nicht (mehr).", ok=False)
            self._redirect(url_for(ingress_path, "data_export"))
            return
        with handle:
            size = os.fstat(handle.fileno()).st_size
            log_event(state.db_path, "export", job.id[:8], "downloaded", f"{job.description}; {size} Bytes")
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{job.download_name}"')
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            shutil.copyfileobj(handle, self.wfile, length=1024 * 1024)

    def _serve_credentials_file(self, name: str, ingress_path: str) -> None:
        """Download an encrypted credentials file: only generated names, only after a recent password entry."""
        from shareomat.database.audit import log_event

        state = get_state()
        principal = current_principal()
        if principal is None or login.recent_auth_required(principal):
            state.set_flash("Zum Herunterladen bitte zuerst Ihr Passwort bestätigen (eine Aktion auf der Seite).",
                            ok=False)
            self._redirect(url_for(ingress_path, "connections"))
            return
        path = connections.credentials_file_path(state.runtime, name)
        if path is None:
            self.send_response(404)
            self.end_headers()
            return
        log_event(state.db_path, "secrets", name, "downloaded", "verschlüsselte Zugangsdaten-Datei")
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ── Document PDFs (the attachment of an e-mail, or the PDF test) ───

    def _serve_invoice_pdf(self, segments: list[str], query: dict, ingress_path: str) -> None:
        """One document item as the PDF Shareomat would attach; on any problem back to the page with the reason."""
        from shareomat.core.delivery.document_mail import DocumentMailError
        from shareomat.core.delivery.pdf import PdfError
        from shareomat.web.pages import invoices as invoices_page

        try:
            name, data = invoices_page.pdf_download(get_state().db_path, segments, query)
        except (DocumentMailError, PdfError, FormError) as exc:
            get_state().set_flash(f"PDF nicht erzeugt: {exc}", ok=False)
            if segments[0].isdigit():
                self._redirect(url_for(ingress_path, "invoices", suffix=f"/{segments[0]}"))
            else:
                self._redirect(url_for(ingress_path, "invoices") + "?tab=settings")
            return
        self._send_pdf(name, data)

    def _serve_welcome_pdf(self, assignment_id_raw: str, ingress_path: str) -> None:
        """The contract package as the welcome e-mail attaches it; on a problem back to the preview."""
        from shareomat.core.delivery.pdf import PdfError
        from shareomat.core.delivery.welcome_mail import WelcomeMailError
        from shareomat.web.pages import contract as contract_page

        try:
            name, data = contract_page.welcome_pdf(get_state().db_path, assignment_id_raw)
        except (WelcomeMailError, PdfError) as exc:
            get_state().set_flash(f"PDF nicht erzeugt: {exc}", ok=False)
            self._redirect(url_for(ingress_path, "contract"))
            return
        self._send_pdf(name, data)

    def _serve_notice_pdf(self, segments: list[str], query: dict, ingress_path: str) -> None:
        """A contract notice as PDF: previewed (checklist) or stored (documents); on a problem back with the reason."""
        from shareomat.core.delivery.pdf import PdfError
        from shareomat.web.pages import checklist as checklist_page
        from shareomat.web.pages import documents as documents_page

        db_path = get_state().db_path
        try:
            if segments[0] == "checklist":
                name, data = checklist_page.notice_draft_pdf(db_path, query)
            else:
                name, data = documents_page.notice_pdf(db_path, segments[2])
        except (PdfError, FormError) as exc:
            get_state().set_flash(f"PDF nicht erzeugt: {exc}", ok=False)
            self._redirect(url_for(ingress_path, "checklist" if segments[0] == "checklist" else "documents"))
            return
        self._send_pdf(name, data)

    def _send_pdf(self, name: str, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f'inline; filename="{name}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ── Signed join declarations (stored next to the database) ─────────

    def _serve_signed_document(self, assignment_id_raw: str) -> None:
        """Serve one stored signed Beitrittserklärung (only behind the admin UI's own access control) and log the access."""
        from shareomat.database.audit import log_event
        from shareomat.web.pages.contract import document_for_assignment

        db_path = get_state().db_path
        try:
            assignment_id = int(assignment_id_raw)
        except ValueError:
            assignment_id = -1
        doc = document_for_assignment(db_path, assignment_id) if db_path else None
        if doc is None:
            self.send_response(404)
            self.end_headers()
            return
        log_event(db_path, "assignment", assignment_id, "document_viewed", doc.name)
        data = doc.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", _DOCUMENT_MIME.get(doc.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Disposition", f'inline; filename="{doc.name}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _discard_unreferenced_upload(self, location: str) -> None:
        """Delete a just-stored signed document when the form it came with was rejected."""
        if not location:
            return
        from shareomat.database.sqlite import connect
        from shareomat.web.pages.contract import documents_dir

        db_path = get_state().db_path
        with connect(db_path) as conn:
            used = conn.execute(
                "SELECT 1 FROM participant_contract WHERE signed_document_location = ? LIMIT 1", (location,),
            ).fetchone()
        if not used:
            (documents_dir(db_path) / Path(location).name).unlink(missing_ok=True)

    def _receive_signed_document(self, assignment_id_raw: str, content_type: str) -> dict[str, str] | None:
        """Parse the multipart signature form; store an attached document under its SHA-256.

        Returns the form fields (plus _uploaded_location/_uploaded_sha256 when
        a file came along) for the normal page handler, or None after setting
        a flash message when the upload itself failed.
        """
        import hashlib

        from shareomat.web.pages.contract import documents_dir

        db_path = get_state().db_path
        if db_path is None:
            get_state().set_flash("Upload fehlgeschlagen: System noch nicht bereit.", ok=False)
            return None
        target = documents_dir(db_path)
        try:
            target.mkdir(parents=True, exist_ok=True)
            fields, saved = self._read_multipart(
                target, content_type, allowed_ext=_ALLOWED_DOCUMENT_EXT, max_bytes=_MAX_DOCUMENT_BYTES,
            )
        except _CsrfRejected:
            self.close_connection = True      # the rest of the body was not read
            get_state().set_flash(
                "Ungültige Anfrage (Sicherheits-Token fehlt oder ist abgelaufen). Bitte die Seite neu laden.", ok=False,
            )
            return None
        except Exception as exc:
            logger.error("Signed document upload failed: %s", exc)
            get_state().set_flash(f"Upload fehlgeschlagen: {exc}", ok=False)
            return None
        if fields is None:
            get_state().set_flash("Upload fehlgeschlagen: ungültige Formulardaten.", ok=False)
            return None
        if fields.get("csrf_token") != get_state().csrf_token:
            if saved is not None:
                saved[1].unlink(missing_ok=True)
            get_state().set_flash(
                "Ungültige Anfrage (Sicherheits-Token fehlt oder ist abgelaufen). Bitte die Seite neu laden.", ok=False,
            )
            return None
        if saved is not None:
            _name, path, _size = saved
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            final = target / f"beitritt-{assignment_id_raw}-{digest[:16]}{path.suffix.lower()}"
            if final.exists():
                path.unlink()
            else:
                path.replace(final)
            fields["_uploaded_location"] = final.name
            fields["_uploaded_sha256"] = digest
        return fields

    # ── File upload (multipart, streamed) ───────────────────────────────

    def _read_multipart(
        self, dest_dir: Path, content_type: str, *, allowed_ext: set[str], max_bytes: int,
    ) -> tuple[dict[str, str] | None, tuple[str, Path, int] | None]:
        """Parse multipart/form-data, streaming at most one file part into dest_dir.

        Returns (fields, saved) — fields are the plain form fields BEFORE the
        file part (so forms must put the file input last), saved is
        (original filename, stored path, bytes) or None when no file was
        attached. (None, None) for a malformed request. The file is stored
        under a temporary name the caller renames (the meter-data upload that
        kept the original name went with the CSV path in 0.6.34). Intentionally
        small and dependency-free —
        Shareomat's web layer uses only the standard library plus Jinja2.
        """
        if "multipart/form-data" not in content_type:
            return None, None

        boundary = b""
        for segment in content_type.split(";"):
            seg = segment.strip()
            if seg.lower().startswith("boundary="):
                boundary = seg[9:].strip('"').encode()
                break
        if not boundary:
            return None, None

        length = int(self.headers.get("Content-Length", 0))
        if length <= 0 or length > max_bytes:
            logger.warning("Upload: invalid Content-Length %d", length)
            if length > max_bytes:
                raise ValueError(f"Datei zu gross (max. {max_bytes // (1024 * 1024)} MB).")
            return None, None

        remaining = length
        deadline = time.monotonic() + _MAX_UPLOAD_SECONDS
        fields: dict[str, str] = {}

        def _check_deadline() -> None:
            if time.monotonic() > deadline:
                raise TimeoutError("Upload exceeded total time limit")

        def _readline() -> bytes:
            nonlocal remaining
            if remaining <= 0:
                return b""
            _check_deadline()
            line = self.rfile.readline(remaining)
            remaining -= len(line)
            return line

        def _read_chunk() -> bytes:
            nonlocal remaining
            if remaining <= 0:
                return b""
            _check_deadline()
            n = min(_UPLOAD_CHUNK_SIZE, remaining)
            data = self.rfile.read(n)
            remaining -= len(data)
            return data

        boundary_line = b"--" + boundary
        end_boundary_line = boundary_line + b"--"
        body_boundary = b"\r\n--" + boundary

        while remaining > 0:
            line = _readline().rstrip(b"\r\n")
            if line == boundary_line:
                break
            if line == end_boundary_line:
                return fields, None
        else:
            return None, None

        filename = ""
        while remaining > 0:
            headers: list[str] = []
            while remaining > 0:
                line = _readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                headers.append(line.decode("utf-8", errors="ignore").strip())

            part_name = ""
            part_filename = ""
            for header_line in headers:
                if "Content-Disposition" not in header_line:
                    continue
                for token in header_line.split(";"):
                    token = token.strip()
                    if token.lower().startswith("name=") and not token.lower().startswith("filename="):
                        part_name = token[5:].strip('"').strip("'").strip()
                    elif token.lower().startswith("filename="):
                        part_filename = Path(token[9:].strip('"').strip("'").strip()).name

            if part_filename:
                filename = part_filename
                # The CSRF token comes before the file part (forms put the file input last). Check it NOW,
                # before a single byte is written: a refused upload must never touch the target folder.
                if fields.get("csrf_token") != get_state().csrf_token:
                    raise _CsrfRejected()
                break

            # Plain field (or an empty file input): read its value, then go on with the next part.
            value_lines: list[bytes] = []
            next_part = False
            while remaining > 0:
                line = _readline()
                stripped = line.rstrip(b"\r\n")
                if stripped == boundary_line:
                    next_part = True
                    break
                if stripped == end_boundary_line:
                    break
                value_lines.append(stripped)
            if part_name:
                fields[part_name] = b"\n".join(value_lines).decode("utf-8", errors="replace")
            if not next_part:
                return fields, None
        else:
            return fields, None

        ext = Path(filename).suffix.lower()
        if ext not in allowed_ext:
            logger.warning("Upload: rejected file type '%s'", ext)
            raise ValueError(f"Dateityp '{ext}' nicht erlaubt ({', '.join(sorted(allowed_ext))}).")

        dest_name = f".upload-{uuid.uuid4().hex}{ext}"
        temp_dest = dest_dir / f".{filename}.upload-{uuid.uuid4().hex}.tmp"
        total = 0
        overlap = len(body_boundary)
        buf = b""
        found_boundary = False

        try:
            with temp_dest.open("wb") as f:
                while True:
                    chunk = _read_chunk()
                    buf += chunk
                    idx = buf.find(body_boundary)
                    if idx != -1:
                        if idx > 0:
                            f.write(buf[:idx])
                            total += idx
                        found_boundary = True
                        break
                    safe = len(buf) - overlap
                    if safe > 0:
                        f.write(buf[:safe])
                        total += safe
                        buf = buf[safe:]
                    if not chunk:
                        break

            if not found_boundary:
                return None, None

            dest = _publish_upload(temp_dest, dest_dir, dest_name)
            return fields, (filename, dest, total)
        finally:
            if temp_dest.exists():
                temp_dest.unlink()


class _TrackingHTTPServer(ThreadingHTTPServer):
    """Knows how many requests are still running, so a shutdown can wait for them."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._active = 0
        self._idle = threading.Condition()

    def process_request(self, request, client_address) -> None:
        with self._idle:
            self._active += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._request_ended()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_ended()

    def _request_ended(self) -> None:
        with self._idle:
            self._active -= 1
            self._idle.notify_all()

    def wait_until_idle(self, timeout: float) -> int:
        """Wait for running requests; returns how many are still running at the end."""
        with self._idle:
            self._idle.wait_for(lambda: self._active == 0, timeout=timeout)
            return self._active


class WebServer(threading.Thread):
    """Daemon thread running the admin web server (standalone or behind HA Ingress)."""

    def __init__(self, port: int = 8099, bind: str = DEFAULT_WEB_BIND) -> None:
        super().__init__(name="shareomat-web", daemon=True)
        self._port = port
        self._bind = bind
        self._server: _TrackingHTTPServer | None = None
        self._state_lock = threading.Lock()
        self._stop_requested = False

    def stop(self, timeout: float = 15.0) -> bool:
        """Accept nothing new, then let running requests finish, for at most `timeout` seconds.

        Handler threads are daemons: one still running at the deadline, for
        example because of a blocked client, ends with the process, and SQLite
        rolls back its open transaction. Returns True if all requests finished.
        Safe to call twice and before the server has started.
        """
        with self._state_lock:
            if self._stop_requested:
                return True
            self._stop_requested = True
            server = self._server
        if server is None:
            return True
        server.shutdown()
        server.server_close()
        still_running = server.wait_until_idle(timeout)
        if still_running:
            logger.warning("Web server stopped with %d request(s) still running after %.0f s", still_running, timeout)
            return False
        logger.info("Web server stopped, no request running")
        return True

    def run(self) -> None:
        """Start the HTTP server and serve until stop() shuts it down."""
        try:
            server = _TrackingHTTPServer((self._bind, self._port), _Handler)
            with self._state_lock:
                if self._stop_requested:
                    server.server_close()
                    return
                self._server = server
            logger.info("Web server listening on %s port %d", self._bind, self._port)
            server.serve_forever()
        except Exception as exc:
            logger.error("Web server error: %s", exc)
