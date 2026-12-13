# -*- coding: utf-8 -*-
"""
File: shareomat/web/pages/billing.py

Purpose:
    "Abrechnungen" admin page: pick a period, check available meter data,
    preview a computed billing, save it as a draft, release it, or
    cancel it, and browse previously saved (immutable) billing runs.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Routes (relative to /billing, dispatched via ctx.segments):
        GET  /                       overview of all billing runs
        GET  /new                    period picker
        GET  /preview?period_start=&period_end=   live (recomputed) preview
        POST /save                   recompute once more and persist as a draft
        GET  /<id>                   saved, immutable run detail (link to the data export)
        POST /<id>/release           draft -> released
        POST /<id>/cancel            draft|released -> cancelled
        POST /<id>/delete            delete a discarded draft (never released, ADR-0035)
"""

from __future__ import annotations

from datetime import date

from shareomat.database.billing import (
    BillingWorkflowError,
    cancel_billing_run,
    compute_billing_preview,
    delete_discarded_draft,
    get_billing_run,
    list_billing_runs,
    overlap_text,
    overlapping_released_runs,
    release_billing_run,
    save_draft,
)
from shareomat.database.config_builder import IncompleteConfigError
from shareomat.web.navigation import url_for
from shareomat.web.rendering import FormError, Redirect, RequestContext, render_page
from shareomat.web.state import get_state


def _parse_period(ctx: RequestContext, source: dict[str, str]) -> tuple[date, date]:
    try:
        period_start = date.fromisoformat(source.get("period_start", ""))
        period_end = date.fromisoformat(source.get("period_end", ""))
    except ValueError:
        raise FormError("Bitte ein gültiges Start- und Enddatum angeben.")
    return period_start, period_end


def _release_reason(ctx: RequestContext, run_id: int) -> str:
    """The written reason of a release: each open check point ticked and given its own reason.

    Operator, 13.12.2026: one reason for all points was not enough ("gezielt freigeben"). Stored as one
    text, point by point, in the existing field (release_override_reason). With hard issues there is
    nothing to give a reason for: release_billing_run refuses them itself.
    """
    try:
        run = get_billing_run(ctx.db_path, run_id).run
    except BillingWorkflowError:
        return ""
    if run.hard_issues:
        return ""
    soft = [issue for issue in run.quality_issues if issue not in run.hard_issues]
    lines, open_points = [], []
    for number, issue in enumerate(soft, start=1):
        reason = ctx.form.get(f"reason_{number}", "").strip()
        if ctx.form.get(f"checked_{number}") != "1" or not reason:
            open_points.append(str(number))
            continue
        lines.append(f"{number}. {issue}\n   Begründung: {reason}")
    if open_points:
        raise FormError("Freigabe nicht möglich — Prüfpunkt " + ", ".join(open_points)
                        + " ist nicht abgehakt und begründet.")
    return "\n".join(lines)


def _overlap(ctx: RequestContext, start: date, end: date, run_id: int | None = None) -> str:
    """Why this period can't be released (again), or ""."""
    runs = overlapping_released_runs(ctx.db_path, start, end, exclude_id=run_id)
    return overlap_text(runs) if runs else ""


def handle_get(ctx: RequestContext) -> str:
    """Route to the billing list, new-period form, preview, or one run's detail view."""
    if not ctx.segments:
        runs = list_billing_runs(ctx.db_path)
        return render_page("billing/list.html", ctx, "billing", runs=runs)

    if ctx.segments == ["new"]:
        return render_page("billing/new.html", ctx, "billing", today=date.today().isoformat())

    if ctx.segments == ["preview"]:
        period_start, period_end = _parse_period(ctx, ctx.query)
        try:
            preview = compute_billing_preview(ctx.db_path, ctx.runtime, period_start, period_end)
        except IncompleteConfigError as exc:
            return render_page(
                "placeholders/coming_soon.html", ctx, "billing",
                title="Einrichtung unvollständig", description=str(exc),
            )
        except BillingWorkflowError as exc:
            return render_page(
                "placeholders/coming_soon.html", ctx, "billing",
                title="Ungültiger Zeitraum", description=str(exc),
            )
        return render_page("billing/preview.html", ctx, "billing", preview=preview,
                           overlap=_overlap(ctx, preview.period_start, preview.period_end))

    # /billing/<id>
    try:
        run_id = int(ctx.segments[0])
    except ValueError:
        return render_page("placeholders/coming_soon.html", ctx, "billing",
                            title="Seite nicht gefunden", description="")
    try:
        detail = get_billing_run(ctx.db_path, run_id)
    except BillingWorkflowError:
        return render_page("placeholders/coming_soon.html", ctx, "billing",
                            title="Abrechnung nicht gefunden", description="")
    from shareomat.database.invoicing import recipient_changes
    run = detail.run
    overlap = _overlap(ctx, run.period_start, run.period_end, run_id) if run.status != "cancelled" else ""
    return render_page("billing/detail.html", ctx, "billing", detail=detail, overlap=overlap,
                       recipient_changes=recipient_changes(ctx.db_path, run_id) if detail.run.status == "draft" else [])


def handle_post(ctx: RequestContext) -> str | None:
    """Save a draft, release, or cancel a billing run, depending on the sub-path."""
    if ctx.segments == ["save"]:
        period_start, period_end = _parse_period(ctx, ctx.form)
        try:
            preview = compute_billing_preview(ctx.db_path, ctx.runtime, period_start, period_end)
        except (IncompleteConfigError, BillingWorkflowError) as exc:
            raise FormError(str(exc))
        run = save_draft(ctx.db_path, preview)
        get_state().set_flash(f"Abrechnung als Entwurf gespeichert (Version {run.version}).", ok=True)
        raise Redirect(url_for(ctx.ingress_path, "billing", suffix=f"/{run.id}"))

    if len(ctx.segments) == 2 and ctx.segments[1] == "release":
        run_id = int(ctx.segments[0])
        try:
            release_billing_run(ctx.db_path, run_id, override_reason=_release_reason(ctx, run_id),
                                runtime=ctx.runtime)
        except BillingWorkflowError as exc:
            raise FormError(str(exc))
        get_state().set_flash("Abrechnung freigegeben.", ok=True)
        raise Redirect(url_for(ctx.ingress_path, "billing", suffix=f"/{run_id}"))

    if len(ctx.segments) == 2 and ctx.segments[1] == "cancel":
        run_id = int(ctx.segments[0])
        try:
            run = cancel_billing_run(ctx.db_path, run_id)
        except BillingWorkflowError as exc:
            raise FormError(str(exc))
        get_state().set_flash("Entwurf verworfen." if run.released_at is None else "Abrechnung storniert.", ok=True)
        raise Redirect(url_for(ctx.ingress_path, "billing", suffix=f"/{run_id}"))

    if len(ctx.segments) == 2 and ctx.segments[1] == "delete":
        run_id = int(ctx.segments[0])
        try:
            delete_discarded_draft(ctx.db_path, run_id)
        except BillingWorkflowError as exc:
            raise FormError(str(exc))
        get_state().set_flash("Verworfener Entwurf gelöscht.", ok=True)
        raise Redirect(url_for(ctx.ingress_path, "billing"))

    raise FormError("Unbekannte Aktion.")
