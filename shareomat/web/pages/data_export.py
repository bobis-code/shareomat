# -*- coding: utf-8 -*-
"""
File: shareomat/web/pages/data_export.py

Purpose:
    "Datenexport" (Abrechnung): choose a released billing or a free period,
    participants, metering points, kinds and format, and fetch the ZIP
    (ADR-0029).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Routes (relative to /data-export, always of the current LEG):
        GET  /                    form, the own export and its progress (?run=<id> preselects a billing)
        POST /start               start an export in the background
        GET  /<id>/download       the ZIP (served by the web server itself)
        POST /<id>/delete         delete the file now instead of after an hour
    Everything needs the permission data.export; POSTs also the password
    again if the last entry is over 10 minutes old. Start, result and
    download are in the audit log.
"""

from __future__ import annotations

from datetime import date, timedelta

from shareomat.core.export.data import KIND_DAYS, KIND_METERS, KIND_PARTICIPANTS, KIND_QUARTERS, KINDS, ExportRequest
from shareomat.core.export.job import STATE_DONE, STATE_RUNNING, ExportJob, current_job, delete_job, find_job, start_export
from shareomat.core.export.writers import FORMAT_CSV, FORMAT_XLSX, ExportError
from shareomat.database.audit import log_event
from shareomat.database.billing import list_billing_runs
from shareomat.database.community import current_community_row_id
from shareomat.database.meters import list_meters
from shareomat.database.participants import list_participants
from shareomat.database.sqlite import connect
from shareomat.security.context import current_principal
from shareomat.web.rendering import FormError, RequestContext, render_page
from shareomat.web.state import get_state

KIND_LABELS = {
    KIND_PARTICIPANTS: "Ergebnis je Teilnehmer (mit Preisen)",
    KIND_METERS: "Ergebnis je Messpunkt",
    KIND_DAYS: "Tageswerte je Messpunkt",
    KIND_QUARTERS: "Viertelstundenwerte je Messpunkt",
}
FORMAT_LABELS = {FORMAT_XLSX: "Excel (.xlsx)", FORMAT_CSV: "CSV technisch"}


# ── Private helpers ──────────────────────────────────────────────────────────


def _leg_row_id(ctx: RequestContext) -> int | None:
    with connect(ctx.db_path) as conn:
        return current_community_row_id(conn)


def _runs(ctx: RequestContext):
    return [r for r in list_billing_runs(ctx.db_path) if r.released_at is not None]


def _choice(ctx: RequestContext, prefix: str, known: set[str]) -> frozenset[str] | None:
    """The ticked entries of one list; None (all) when nothing is ticked."""
    ticked = {key[len(prefix):] for key in ctx.form if key.startswith(prefix)}
    if not ticked <= known:
        raise FormError("Ungültige Auswahl.")
    return frozenset(ticked) or None


def _date(ctx: RequestContext, name: str) -> date:
    try:
        return date.fromisoformat(ctx.form.get(name, ""))
    except ValueError:
        raise FormError("Bitte ein gültiges Start- und Enddatum angeben.")


def _request(ctx: RequestContext) -> tuple[ExportRequest, str]:
    """(request, description for the audit log) from the form; unknown values are refused."""
    kinds = tuple(k for k in KINDS if ctx.form.get(f"kind_{k}") == "on")
    fmt = ctx.form.get("file_format", "")
    if fmt not in FORMAT_LABELS:
        raise FormError("Bitte ein Format wählen.")
    run_text = ctx.form.get("source", "")
    if run_text == "period":
        run_id, start, end = None, _date(ctx, "start"), _date(ctx, "end")
        known_participants = {p.participant_id for p in list_participants(ctx.db_path)}
        known_meters = {m.meter_id for m in list_meters(ctx.db_path)}
        what = f"Zeitraum {start.isoformat()} bis {end.isoformat()} (nicht freigegeben)"
    else:
        run = next((r for r in _runs(ctx) if f"run:{r.id}" == run_text), None)
        if run is None:
            raise FormError("Diese Abrechnung gibt es nicht oder sie wurde nie freigegeben.")
        from shareomat.database.billing import get_billing_run, list_meter_days
        detail = get_billing_run(ctx.db_path, run.id)
        run_id, start, end = run.id, run.period_start, run.period_end
        known_participants = ({i.participant_id for i in detail.line_items}
                              | {p.participant_id for p in list_participants(ctx.db_path)})
        known_meters = ({m.meter_id for i in detail.line_items for m in i.meters}
                        | {d.meter_id for d in list_meter_days(ctx.db_path, run.id)}
                        | {m.meter_id for m in list_meters(ctx.db_path)})
        what = f"Abrechnung {run.id} ({start.isoformat()} bis {end.isoformat()}, Version {run.version}, {run.status})"
    participants = _choice(ctx, "participant:", known_participants)
    meters = _choice(ctx, "meter:", known_meters)
    request = ExportRequest(kinds=kinds, fmt=fmt, start=start, end=end, run_id=run_id, participants=participants,
                            meters=meters)
    description = (f"{what}; {', '.join(kinds)}; {fmt}; "
                   f"Teilnehmer: {len(participants) if participants else 'alle'}; "
                   f"Messpunkte: {len(meters) if meters else 'alle'}")
    return request, description


def _own_job(ctx: RequestContext, job_id: str) -> ExportJob:
    principal, leg = current_principal(), _leg_row_id(ctx)
    job = find_job(job_id, user_id=principal.user_id, leg_row_id=leg) if principal and leg is not None else None
    if job is None:
        raise FormError("Diesen Export gibt es nicht (mehr).")
    return job


def _start(ctx: RequestContext) -> None:
    principal, leg = current_principal(), _leg_row_id(ctx)
    if principal is None or leg is None or ctx.runtime is None:
        raise FormError("Zuerst die Gemeinschaft einrichten.")
    request, description = _request(ctx)
    log_event(ctx.db_path, "export", "", "requested", description)
    try:
        start_export(ctx.db_path, ctx.runtime, request, principal=principal, leg_row_id=leg, description=description)
    except ExportError as exc:
        raise FormError(str(exc))
    get_state().set_flash("Export gestartet. Die Datei erscheint hier, sobald sie fertig ist.", ok=True)


# ── Public functions ─────────────────────────────────────────────────────────


def downloadable(ctx_db_path, job_id: str) -> ExportJob | None:
    """The finished export of the current user and LEG, for the download by the web server."""
    principal = current_principal()
    with connect(ctx_db_path) as conn:
        leg = current_community_row_id(conn)
    if principal is None or leg is None:
        return None
    job = find_job(job_id, user_id=principal.user_id, leg_row_id=leg)
    return job if job is not None and job.state == STATE_DONE and job.path.is_file() else None


def handle_get(ctx: RequestContext) -> str:
    principal, leg = current_principal(), _leg_row_id(ctx)
    last_month = date.today().replace(day=1) - timedelta(days=1)
    return render_page(
        "data_export/view.html", ctx, "data_export",
        runs=_runs(ctx), chosen_run=ctx.query.get("run", ""), kinds=KIND_LABELS, formats=FORMAT_LABELS,
        participants=list_participants(ctx.db_path), meters=list_meters(ctx.db_path),
        default_start=last_month.replace(day=1).isoformat(), default_end=last_month.isoformat(),
        job=current_job(principal.user_id, leg) if principal and leg is not None else None, running=STATE_RUNNING,
        done=STATE_DONE)


def handle_post(ctx: RequestContext) -> str | None:
    if ctx.segments == ["start"]:
        _start(ctx)
        return None
    if len(ctx.segments) == 2 and ctx.segments[1] == "delete":
        job = _own_job(ctx, ctx.segments[0])
        try:
            delete_job(job)
        except ExportError as exc:
            raise FormError(str(exc))
        log_event(ctx.db_path, "export", job.id[:8], "deleted", "Datei vom Benutzer gelöscht")
        get_state().set_flash("Exportdatei gelöscht.", ok=True)
        return None
    raise FormError("Unbekannte Aktion.")
