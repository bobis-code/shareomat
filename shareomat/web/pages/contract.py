# -*- coding: utf-8 -*-
"""
File: shareomat/web/pages/contract.py

Purpose:
    "Vertrag" admin page: the LEG contract is the source of truth for LEG
    prices. A draft is freely editable; publishing snapshots it, enforces
    the contractually required notice period, and creates the tariff it
    describes.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Routes (relative to /contract, dispatched via ctx.segments):
        GET  /                             overview + versions list + create/edit form + Teilnehmer
        GET  /?edit=<id>                   form bound to an existing draft (in-place update)
        GET  /?copy_from=<id>              form prefilled from any version, for a NEW draft
        GET  /participants/<id>/declaration  one participant's Beitrittserklärung
        GET  /participants/<id>/declaration/print  same, standalone printable page
        GET  /participants/<id>/package/print      declaration + full contract text in one document
        GET  /participants/<id>/welcome            the welcome e-mail with the package as PDF, with the send button
        (GET /participants/<id>/welcome/pdf is served by the web server: the attachment as a file)
        GET  /versions/<id>/snapshot        the stored contract text exactly as hashed (text_sha256)
        GET  /versions/<id>/print           full contract text of one version, printable
        (GET /participants/<id>/document is served by the web server itself —
         see shareomat.web.server — because it returns a file, not HTML)
        POST /settings                      save ContractSettings prefill defaults
        POST /draft/create                  insert a new draft
        POST /draft/update                   update an existing draft in place (field: version_id)
        POST /draft/delete                   delete a draft (field: version_id)
        POST /publish                        publish a draft (field: version_id)
        POST /withdraw                       withdraw a not-yet-effective published version (field: version_id)
        POST /end                            end an active contract (fields: version_id, end_date, confirm_name)
        POST /participants/add                assign a participant to the current contract version
        POST /participants/<id>/issue         record that the Beitrittserklärung was handed out
        POST /participants/<id>/welcome       send the welcome e-mail (confirm, resend) or record it as found
                                              in the mailbox's "Gesendet" folder (found_in_sent)
        POST /participants/<id>/confirm       record the signed Beitrittserklärung (+ evidence/document;
                                              multipart when a file is attached)
        POST /participants/<id>/notify        record that an existing participant was informed of this version
        POST /participants/<id>/vnb-notified  record the report to the grid operator
        POST /participants/<id>/vnb-confirmed record the grid operator's confirmation + effective start
        POST /participants/<id>/depart        record a participant's departure

    Rendering the legal text reuses the same Jinja2 environment as every
    other page (shareomat.web.rendering._env) rather than building a
    second templating setup — contract/legal_text.html is rendered
    standalone (not extending base.html) to a plain string, which is what
    gets stored as contract_versions.contract_text_snapshot. The same
    approach renders contract/beitrittserklaerung.html for one
    participant's join declaration.
"""

from __future__ import annotations

import calendar
import hashlib
from dataclasses import replace
from pathlib import Path
from datetime import date
from decimal import Decimal, DecimalException

from shareomat.core.price_validation import PriceValidationError, finite_decimal

from shareomat.core.participant_roles import ParticipantRoles, participant_roles, roles_by_participant
from shareomat.database.audit import list_events
from shareomat.database.community import get_community
from shareomat.database.contract_notices import local_today, notice_documents
from shareomat.database.contract_settings import get_contract_settings, save_contract_settings
from shareomat.database.contract_versions import (
    ContractWorkflowError,
    _add_months,
    delete_draft,
    end_contract,
    get_contract_version,
    get_contract_version_for_date,
    get_latest_relevant_version,
    contract_gap,
    get_participant_version,
    list_contract_versions,
    publish_version,
    save_draft_version,
    update_draft_version,
    withdraw_version,
)
from shareomat.database.participant_contract import (
    ACCEPTANCE_METHODS,
    ParticipantContractAssignment,
    ParticipantContractError,
    assign_contract,
    get_assignment,
    list_assignments_for_version,
    CORRECTION_FIELDS,
    NOTICE_METHODS,
    correct_assignment,
    mark_accepted,
    mark_consent,
    mark_declaration_issued,
    mark_notified,
    mark_vnb_confirmed,
    mark_vnb_notified,
    record_departure,
    remove_signature,
)
from shareomat.database.meters import list_meters
from shareomat.database.participants import get_participant, list_participants
from shareomat.database.supplier_tariffs import get_supplier_tariff, list_supplier_tariffs
from shareomat.leg_const import CONTRACT_STATUS_DRAFT
from shareomat.models.contract import BILLING_CYCLE_MONTHLY, BILLING_CYCLES, ContractSettings, ContractVersion
from shareomat.models.contract_notice import SENDABLE_NOTICE_METHODS
from shareomat.models.participant import Participant
from shareomat.models.external_data import SupplierTariff
from shareomat.models.tariff import RATE_MODE_FLAT
from shareomat.web.pages.checklist import notice_preview_for
from shareomat.web.pages.meters import METER_ROLE_STORAGE_HINT
from shareomat.database.memberships import list_memberships
from shareomat.core.paperless import PaperlessValueError, document_link, parse_number
from shareomat.config import SmtpConfig, smtp_problems
from shareomat.core.delivery.pdf import pdf_unavailable_reason, render_pdf
from shareomat.core.delivery.welcome_mail import (
    WelcomeMailError,
    WelcomePackage,
    confirm_welcome_found,
    preview_welcome,
    send_welcome,
    welcome_attachment_name,
)
from shareomat.web.navigation import url_for
from shareomat.web.rendering import (
    FormError, RequestContext, form_bool, form_date, form_decimal, form_required, render_page,
)
from shareomat.web.rendering import _env as jinja_env
from shareomat.web.state import get_state


def _form_int(ctx: RequestContext, field_name: str, *, default: int) -> int:
    """Parse an optional positive integer form field, falling back to `default` when blank."""
    raw = (ctx.form.get(field_name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise FormError(f"'{field_name}' muss eine ganze Zahl sein.")
    if value <= 0:
        raise FormError(f"'{field_name}' muss mindestens 1 sein.")
    return value


_RAPPEN_PER_CHF = Decimal("100")


def _form_rappen(ctx: RequestContext, field_name: str, *, label: str) -> Decimal:
    """Parse a required price field entered in Rappen and convert it to CHF/kWh.

    The admin form takes prices in Rp./kWh (e.g. "11.50") since that is
    the unit LEG price sheets are usually communicated in — everywhere
    else in the app (ContractVersion, tariffs, billing) stores CHF/kWh, so
    the conversion happens once, right here, at the form boundary. Decimal
    division by 100 is exact (no float rounding), so no precision is lost.
    """
    try:
        return form_decimal(ctx, field_name, label=label) / _RAPPEN_PER_CHF
    except DecimalException as exc:
        raise FormError(f"'{label}': Zahl liegt ausserhalb des technischen Rechenbereichs.") from exc


def _require_month_start(value: date, *, label: str) -> None:
    """Raise FormError unless `value` is the first day of its month (VSE: Eintritte auf Monatsersten)."""
    if value.day != 1:
        raise FormError(f"'{label}' muss auf einen Monatsersten fallen (gewählt: {value.isoformat()}).")


def _require_month_end(value: date, *, label: str) -> None:
    """Raise FormError unless `value` is the last day of its month (VSE: Austritte auf Monatsletzten)."""
    last_day = calendar.monthrange(value.year, value.month)[1]
    if value.day != last_day:
        raise FormError(f"'{label}' muss auf einen Monatsletzten fallen (gewählt: {value.isoformat()}).")


def _vnb_notice_warning(version: ContractVersion, valid_from: date) -> str | None:
    """A non-blocking flash warning if `valid_from` leaves less than the grid-operator notice period.

    Art. 19g Abs. 1 StromVV: forming the LEG 3 months ahead, changes of
    participants 1 month ahead. Joining the founding version (the first
    published one, superseding nothing) is part of forming the LEG -> 3
    months; joining a later version -> 1 month. Calendar months, not
    30-day blocks. A reminder only — the actual report and the grid
    operator's confirmation are recorded per participant.
    """
    required_months = 3 if version.supersedes_version_id is None else 1
    earliest_comfortable = _add_months(date.today(), required_months)
    if valid_from >= earliest_comfortable:
        return None
    return (
        f"Meldefrist an den Netzbetreiber knapp — mindestens {required_months} Monat(e) im Voraus "
        f"(Art. 19g Abs. 1 StromVV), also für den {valid_from.strftime('%d.%m.%Y')} spätestens am "
        f"{_add_months(valid_from, -required_months).strftime('%d.%m.%Y')}. Starttermin mit dem Netzbetreiber abstimmen."
    )


def _check_grid_operator(ctx: RequestContext, operator: str) -> str:
    """The grid operator is a third party (e.g. EBL) — never the community itself."""
    community = get_community(ctx.db_path)
    if community is not None:
        own_names = {n.strip().casefold() for n in (community.name, community.community_id) if n.strip()}
        if operator.strip().casefold() in own_names:
            raise FormError(
                f"„{operator}“ ist der Name dieser Gemeinschaft, nicht der Netzbetreiber. Bitte den "
                "Verteilnetzbetreiber eintragen (z. B. EBL)."
            )
    return operator


def _settings_from_form(ctx: RequestContext) -> ContractSettings:
    return ContractSettings(
        representative_name=(ctx.form.get("representative_name") or "").strip(),
        representative_address_line=(ctx.form.get("representative_address_line") or "").strip(),
        representative_postal_code=(ctx.form.get("representative_postal_code") or "").strip(),
        representative_city=(ctx.form.get("representative_city") or "").strip(),
        representative_email=(ctx.form.get("representative_email") or "").strip(),
        grid_operator=_check_grid_operator(ctx, form_required(ctx, "grid_operator", label="Netzbetreiber")),
        distribution_method=_form_distribution_method(ctx),
    )


def _compute_rates(*, local_rate: Decimal, admin_fee: Decimal) -> Decimal:
    """Derive the Produzentenvergütung from the LEG-Bezugspreis and the Verwaltungsgebühr.

    The LEG sets its own price (LEG-Mustervertrag §3; Mehrparteien-
    Spezifikation §12 Variante 3): consumers pay local_rate per LEG-kWh, the administration
    keeps admin_fee of it, producers receive the rest. The grid operator's
    reference price plays no part here. A fee larger than the price would
    mean a negative producer rate — rejected rather than silently clamped.
    """
    if local_rate < 0 or admin_fee < 0:
        raise FormError("LEG-Bezugspreis und Verwaltungsgebühr dürfen nicht negativ sein.")
    feed_in_rate = local_rate - admin_fee
    if feed_in_rate < 0:
        raise FormError(
            f"Die Verwaltungsgebühr ({admin_fee * _RAPPEN_PER_CHF} Rp./kWh) übersteigt den "
            f"LEG-Bezugspreis ({local_rate * _RAPPEN_PER_CHF} Rp./kWh)."
        )
    return feed_in_rate


def _reference_label(tariff: SupplierTariff) -> str:
    return f"{tariff.source} – {tariff.product}" if tariff.product else tariff.source


def _reference_from_form(ctx: RequestContext) -> tuple[str, Decimal, Decimal | None]:
    """Resolve the picked grid-operator product to an informational snapshot (label, HT/ET, NT).

    "current" keeps the snapshot the draft already had (its product may since
    have been deleted from the Tarife tab); "" means no reference.
    """
    choice = (ctx.form.get("reference_tariff_id") or "").strip()
    if not choice:
        return "", Decimal("0"), None
    if choice == "current":
        nt_raw = ctx.form.get("current_reference_price_nt") or ""
        try:
            return (
                (ctx.form.get("current_reference_product") or "").strip(),
                finite_decimal(ctx.form.get("current_reference_price") or "0"),
                finite_decimal(nt_raw) if nt_raw else None,
            )
        except PriceValidationError as exc:
            raise FormError(str(exc)) from exc
    try:
        tariff = get_supplier_tariff(ctx.db_path, int(choice))
    except ValueError:
        tariff = None
    if tariff is None:
        raise FormError("Das gewählte Referenzprodukt wurde nicht gefunden.")
    return _reference_label(tariff), tariff.energy_rate_ht_chf_kwh or Decimal("0"), tariff.energy_rate_nt_chf_kwh


def _version_from_form(ctx: RequestContext) -> ContractVersion:
    """Build a not-yet-persisted ContractVersion from the create/edit form's fields."""
    local_rate = _form_rappen(ctx, "local_rate_chf_kwh", label="LEG-Bezugspreis")
    admin_fee = _form_rappen(ctx, "admin_fee_chf_kwh", label="Verwaltungsgebühr")
    feed_in_rate = _compute_rates(local_rate=local_rate, admin_fee=admin_fee)
    reference_product, reference_price, reference_price_nt = _reference_from_form(ctx)

    return ContractVersion(
        community_id="", version=0, status=CONTRACT_STATUS_DRAFT, contract_text_snapshot="",
        vnb_reference_price_chf_kwh=reference_price, vnb_reference_price_nt_chf_kwh=reference_price_nt,
        reference_product=reference_product,
        local_rate_chf_kwh=local_rate, feed_in_rate_chf_kwh=feed_in_rate,
        admin_fee_chf_kwh=admin_fee, rate_mode=RATE_MODE_FLAT,
        representative_name=(ctx.form.get("representative_name") or "").strip(),
        representative_address_line=(ctx.form.get("representative_address_line") or "").strip(),
        representative_postal_code=(ctx.form.get("representative_postal_code") or "").strip(),
        representative_city=(ctx.form.get("representative_city") or "").strip(),
        representative_email=(ctx.form.get("representative_email") or "").strip(),
        grid_operator=_check_grid_operator(ctx, form_required(ctx, "grid_operator", label="Netzbetreiber")),
        distribution_method=_form_distribution_method(ctx),
        price_notice_period_months=_form_int(ctx, "price_notice_period_months", default=4),
        contract_notice_period_months=_form_int(ctx, "contract_notice_period_months", default=6),
        termination_notice_period_months=_form_int(ctx, "termination_notice_period_months", default=4),
        payment_term_days=_form_int(ctx, "payment_term_days", default=30),
        billing_cycle=_form_billing_cycle(ctx),
        valid_from=form_date(ctx, "valid_from"),
        valid_until=form_date(ctx, "valid_until"),
    )


_DISTRIBUTION_METHOD = "proportional zum Verbrauch"


def _form_distribution_method(ctx: RequestContext) -> str:
    """Only the statutory proportional key is supported — the contract text and the settlement implement exactly that.

    Another key would need matching contract wording AND a matching
    allocation in the billing; until both exist it is rejected rather than
    printed into a contract the software doesn't honour.
    """
    value = (ctx.form.get("distribution_method") or _DISTRIBUTION_METHOD).strip()
    if value != _DISTRIBUTION_METHOD:
        raise FormError(f"Als Verteilschlüssel wird nur „{_DISTRIBUTION_METHOD}“ unterstützt.")
    return value


def _form_billing_cycle(ctx: RequestContext) -> str:
    value = (ctx.form.get("billing_cycle") or BILLING_CYCLE_MONTHLY).strip()
    if value not in BILLING_CYCLES:
        raise FormError(f"Unbekannter Abrechnungsrhythmus '{value}'.")
    return value


def _blank_form_version(db_path, settings: ContractSettings) -> ContractVersion:
    """A not-yet-persisted draft prefilled from the latest contract version (if any) and the settings defaults."""
    latest = get_latest_relevant_version(db_path)
    return ContractVersion(
        community_id="", version=0, status=CONTRACT_STATUS_DRAFT, contract_text_snapshot="",
        vnb_reference_price_chf_kwh=latest.vnb_reference_price_chf_kwh if latest else Decimal("0"),
        vnb_reference_price_nt_chf_kwh=latest.vnb_reference_price_nt_chf_kwh if latest else None,
        reference_product=latest.reference_product if latest else "",
        local_rate_chf_kwh=latest.local_rate_chf_kwh if latest else Decimal("0"),
        feed_in_rate_chf_kwh=latest.feed_in_rate_chf_kwh if latest else Decimal("0"),
        admin_fee_chf_kwh=latest.admin_fee_chf_kwh if latest else Decimal("0"),
        rate_mode=RATE_MODE_FLAT,
        representative_name=settings.representative_name,
        representative_address_line=settings.representative_address_line,
        representative_postal_code=settings.representative_postal_code,
        representative_city=settings.representative_city,
        representative_email=settings.representative_email,
        grid_operator=settings.grid_operator,
        distribution_method=settings.distribution_method,
        termination_notice_period_months=latest.termination_notice_period_months if latest else 4,
        payment_term_days=latest.payment_term_days if latest else 30,
        billing_cycle=latest.billing_cycle if latest else BILLING_CYCLE_MONTHLY,
    )


def _reference_choices(db_path, form_version: ContractVersion, settings: ContractSettings) -> dict:
    """Template data for picking the grid operator and its reference product (both from the Tarife tab)."""
    products = list_supplier_tariffs(db_path, include_inactive=False)
    operators = sorted(
        {t.source for t in products}
        | {o for o in (form_version.grid_operator, settings.grid_operator) if o}
    )
    selected = next(
        (t.id for t in products
         if form_version.reference_product and _reference_label(t) == form_version.reference_product),
        None,
    )
    return {
        "grid_operators": operators,
        "reference_products": [
            {
                "id": t.id, "operator": t.source, "label": _reference_label(t),
                "valid_from": t.valid_from, "valid_until": t.valid_until,
                "ht": t.energy_rate_ht_chf_kwh, "nt": t.energy_rate_nt_chf_kwh,
            }
            for t in products
        ],
        "selected_reference_id": selected,
        # The draft's reference snapshot no longer matches any offered product
        # (deleted/deactivated in the Tarife tab) -> offer to keep it as is.
        "keep_current_reference": bool(form_version.reference_product) and selected is None,
    }


_LEGAL_TEXT_TEMPLATE = "contract/legal_text.html"

_MONTH_WORDS = {1: "ein", 2: "zwei", 3: "drei", 4: "vier", 5: "fünf", 6: "sechs", 7: "sieben", 8: "acht",
                9: "neun", 10: "zehn", 11: "elf", 12: "zwölf"}


def _months_adjective(months: int) -> str:
    """4 -> "viermonatigen", as in the Mustervertrag's "einer viermonatigen Kündigungsfrist"."""
    word = _MONTH_WORDS.get(months)
    return f"{word}monatigen" if word else f"{months}-monatigen"


def legal_text_template_sha256() -> str:
    """Hash of the current contract template source — identifies the wording revision a draft is rendered from."""
    source, _filename, _uptodate = jinja_env.loader.get_source(jinja_env, _LEGAL_TEXT_TEMPLATE)
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def render_contract_text(version: ContractVersion, community_name: str) -> str:
    """Render the full LEG contract text for one version to a plain string (no page chrome/nav)."""
    template = jinja_env.get_template(_LEGAL_TEXT_TEMPLATE)
    return template.render(
        community_name=community_name,
        grid_operator=version.grid_operator,
        distribution_method=version.distribution_method,
        price_notice_period_months=version.price_notice_period_months,
        contract_notice_period_months=version.contract_notice_period_months,
        termination_notice_period_months=version.termination_notice_period_months,
        termination_notice_word=_months_adjective(version.termination_notice_period_months),
        payment_term_days=version.payment_term_days,
        billing_cycle_label=BILLING_CYCLES.get(version.billing_cycle, version.billing_cycle),
        representative_name=version.representative_name,
        representative_address_line=version.representative_address_line,
        representative_postal_code=version.representative_postal_code,
        representative_city=version.representative_city,
        representative_email=version.representative_email,
        tariff=version,
        version=version,
    )


def render_declaration(
    assignment: ParticipantContractAssignment, participant: Participant, version: ContractVersion,
    community_name: str, roles: ParticipantRoles,
) -> str:
    """Render one participant's Beitrittserklärung for the contract version they are assigned to.

    The ticked role (beziehen/liefern/Prosumer/Speicher) and the listed
    Messpunktnummern come from the participant's active meters — a
    participant has no type of its own.
    """
    template = jinja_env.get_template("contract/beitrittserklaerung.html")
    return template.render(
        community_name=community_name, version=version, participant=participant, assignment=assignment,
        roles=roles, storage_hint=METER_ROLE_STORAGE_HINT,
    )


def documents_dir(db_path: Path) -> Path:
    """Where signed Beitrittserklärungen are stored — next to the database, so the same backup covers both."""
    return Path(db_path).parent / "documents" / "beitritte"


def document_for_assignment(db_path: Path, assignment_id: int) -> Path | None:
    """The stored signed document of one assignment, constrained to documents_dir(), or None."""
    assignment = get_assignment(db_path, assignment_id)
    if assignment is None or not assignment.signed_document_location:
        return None
    path = documents_dir(db_path) / Path(assignment.signed_document_location).name
    return path if path.is_file() else None


def _joinable_versions(db_path) -> list[ContractVersion]:
    """Published versions a participant can be assigned to: the one in force plus every scheduled later one."""
    today = date.today()
    in_force = get_contract_version_for_date(db_path)
    scheduled = [
        v for v in list_contract_versions(db_path)
        if v.status == "published" and v.valid_from is not None and v.valid_from > today
    ]
    scheduled.sort(key=lambda v: v.valid_from)
    return ([in_force] if in_force else []) + scheduled


def _declaration_context(ctx: RequestContext):
    try:
        assignment_id = int(ctx.segments[1])
    except ValueError:
        return None
    assignment = get_assignment(ctx.db_path, assignment_id)
    version = get_contract_version(ctx.db_path, assignment.contract_version_id) if assignment else None
    participant = get_participant(ctx.db_path, assignment.participant_id) if assignment else None
    if assignment is None or version is None or participant is None:
        return None
    community = get_community(ctx.db_path)
    roles = participant_roles(m for m in list_meters(ctx.db_path) if m.participant_id == participant.participant_id)
    if assignment.declaration_snapshot:
        # Frozen when handed out/signed: never re-rendered from today's master data.
        return assignment, participant, version, assignment.declaration_snapshot, []
    if assignment.signature_assignment_id and assignment.signature_assignment_id != assignment.id:
        # Carried into this version: show what was actually signed (on the earlier
        # version), never a freshly rendered declaration that nobody signed (P4).
        signed = get_assignment(ctx.db_path, assignment.signature_assignment_id)
        if signed is not None and signed.declaration_snapshot:
            return assignment, participant, version, signed.declaration_snapshot, []
        return assignment, participant, version, (
            f"<p>Unterschrieben wurde die Beitrittserklärung zu Version {assignment.signature_version} am "
            f"{assignment.accepted_at.strftime('%d.%m.%Y')}. Ihr Text wurde damals nicht eingefroren "
            "(vor Einführung dieser Funktion); massgebend ist das Original (Nachweis oben).</p>"
        ), []
    text = render_declaration(assignment, participant, version, community.name if community else "", roles)
    return assignment, participant, version, text, _declaration_issues(participant, version, roles)


def _current_declaration_text(ctx: RequestContext, assignment_id: int) -> str:
    """The declaration as it would print right now — frozen by the issue/confirm actions."""
    original = ctx.segments
    ctx.segments = ["participants", str(assignment_id)]
    try:
        found = _declaration_context(ctx)
    finally:
        ctx.segments = original
    if found is None:
        return ""
    _assignment, _participant, _version, text, issues = found
    if issues:
        raise FormError("Beitrittserklärung nicht unterschriftsreif: " + " ".join(issues))
    return text


def _declaration_issues(participant: Participant, version: ContractVersion, roles: ParticipantRoles) -> list[str]:
    """Why a declaration is not ready to be signed yet — shown prominently (also on the printout)."""
    issues = []
    if version.status != "published" or not version.text_sha256:
        issues.append(f"Vertragsversion {version.version} ist nicht veröffentlicht — der Text kann sich noch ändern.")
    missing = [label for label, value in (
        ("Adresse", participant.address_line), ("PLZ", participant.postal_code), ("Ort", participant.city),
        ("E-Mail", participant.email),
    ) if not (value or "").strip()]
    if missing:
        issues.append("Teilnehmerangaben fehlen: " + ", ".join(missing) + ".")
    if not roles.meter_ids:
        issues.append("Kein aktiver Messpunkt zugewiesen — Messpunktnummer und Rolle fehlen.")
    return issues


def _print_page(assignment, participant, version, text: str, issues: list[str], *, package: bool,
                for_pdf: bool = False) -> str:
    """Standalone page of the declaration, or of the package (declaration + full contract text)."""
    package_sha256 = ""
    if package and assignment.declaration_sha256 and version.text_sha256:
        package_sha256 = hashlib.sha256(
            (assignment.declaration_sha256 + version.text_sha256).encode("ascii")).hexdigest()
    return jinja_env.get_template("contract/print.html").render(
        title=("Vertragspaket " if package else "Beitrittserklärung ") + participant.label,
        body=text, appendix=version.contract_text_snapshot if package else "",
        version=version, sha256=version.text_sha256, issues=issues,
        declaration_sha256=assignment.declaration_sha256, package_sha256=package_sha256, for_pdf=for_pdf,
    )


def welcome_package(assignment_id: int) -> WelcomePackage | None:
    """What the welcome e-mail of one assignment attaches: the package page as it prints right now."""
    found = _declaration_context(RequestContext(method="GET", ingress_path="",
                                                segments=["participants", str(assignment_id)]))
    if found is None:
        return None
    assignment, participant, version, text, issues = found
    return WelcomePackage(
        assignment=assignment, participant=participant, version=version, declaration_text=text,
        page_html=_print_page(assignment, participant, version, text, issues, package=True, for_pdf=True),
        issues=tuple(issues))


def welcome_pdf(db_path, assignment_id_raw: str) -> tuple[str, bytes]:
    """(file name, PDF) for GET /contract/participants/<id>/welcome/pdf — exactly the attachment."""
    package = welcome_package(int(assignment_id_raw)) if assignment_id_raw.isdigit() else None
    if package is None:
        raise WelcomeMailError("Zuordnung nicht gefunden.")
    return welcome_attachment_name(package), render_pdf(package.page_html)


def _welcome_preview_page(ctx: RequestContext) -> str:
    package = welcome_package(int(ctx.segments[1])) if ctx.segments[1].isdigit() else None
    if package is None:
        return render_page("placeholders/coming_soon.html", ctx, "contract",
                           title="Zuordnung nicht gefunden", description="")
    preview, refused = None, ""
    try:
        preview = preview_welcome(ctx.db_path, package)
    except WelcomeMailError as exc:
        refused = str(exc)
    base = f"/participants/{package.assignment.id}"
    return render_page(
        "contract/welcome_preview.html", ctx, "contract", package=package, preview=preview, refused=refused,
        problems=_mail_problems(), base=base,
        pdf_url=url_for(ctx.ingress_path, "contract", suffix=base + "/welcome/pdf"))


def _send_welcome(ctx: RequestContext, assignment_id: int) -> str:
    """POST /participants/<id>/welcome: send after the preview, or record that the mailbox shows it was sent."""
    back = url_for(ctx.ingress_path, "contract", suffix=f"/participants/{assignment_id}/welcome")
    package = welcome_package(assignment_id)
    if package is None:
        raise FormError("Zuordnung nicht gefunden.")
    if form_bool(ctx, "found_in_sent"):
        try:
            confirm_welcome_found(ctx.db_path, package)
        except WelcomeMailError as exc:
            raise FormError(str(exc))
        get_state().set_flash("Als gesendet erfasst (im Postfach unter «Gesendet» gefunden).", ok=True)
        return back
    problems = _mail_problems()
    if problems:
        raise FormError("E-Mail-Versand nicht möglich: " + problems[0])
    if not form_bool(ctx, "confirm"):
        raise FormError("Bitte bestätigen, dass Empfänger, Text und PDF geprüft sind.")
    try:
        sent = send_welcome(ctx.db_path, _leg_smtp(), package, resend=form_bool(ctx, "resend"))
    except WelcomeMailError as exc:
        get_state().set_flash(("Ergebnis unklar — " if exc.uncertain else "Nicht gesendet — ") + str(exc), ok=False)
        return back
    get_state().set_flash(f"Willkommens-E-Mail mit Vertragspaket an {sent.to} gesendet. Die Beitrittserklärung gilt "
                          "als ausgestellt (in der gesendeten Fassung).", ok=True)
    return back


def _leg_smtp() -> SmtpConfig:
    """The mailbox of this LEG (its sender profile, else the standard profile, E5)."""
    from shareomat.database.smtp_profiles import sender_for_current_leg
    return sender_for_current_leg(get_state().db_path, get_state().runtime).config


def _mail_problems() -> list[str]:
    problems = smtp_problems(_leg_smtp())
    reason = pdf_unavailable_reason()
    return problems + ([reason] if reason else [])


def handle_get(ctx: RequestContext) -> str:
    """Render the overview/Teilnehmer/create-edit-form, or one participant's declaration."""
    if len(ctx.segments) == 3 and ctx.segments[0] == "versions" and ctx.segments[2] == "print":
        try:
            version = get_contract_version(ctx.db_path, int(ctx.segments[1]))
        except ValueError:
            version = None
        if version is None:
            return render_page("placeholders/coming_soon.html", ctx, "contract",
                                title="Vertragsversion nicht gefunden", description="")
        return jinja_env.get_template("contract/print.html").render(
            title=f"Gesellschaftsvertrag v{version.version}", body=version.contract_text_snapshot,
            version=version, sha256=version.text_sha256,
        )

    if len(ctx.segments) == 3 and ctx.segments[0] == "versions" and ctx.segments[2] == "snapshot":
        try:
            version = get_contract_version(ctx.db_path, int(ctx.segments[1]))
        except ValueError:
            version = None
        # Byte-identical to what text_sha256 was computed from (UTF-8), so the
        # checksum on the printout can be re-computed from this download.
        return version.contract_text_snapshot if version is not None else ""

    if len(ctx.segments) == 4 and ctx.segments[0] == "participants" and ctx.segments[3] == "print" \
            and ctx.segments[2] in ("declaration", "package"):
        found = _declaration_context(ctx)
        if found is None:
            return render_page("placeholders/coming_soon.html", ctx, "contract",
                                title="Beitrittserklärung nicht gefunden", description="")
        assignment, participant, version, text, issues = found
        return _print_page(assignment, participant, version, text, issues, package=ctx.segments[2] == "package")

    if len(ctx.segments) == 3 and ctx.segments[0] == "participants" and ctx.segments[2] == "welcome":
        return _welcome_preview_page(ctx)

    if len(ctx.segments) == 3 and ctx.segments[0] == "participants" and ctx.segments[2] == "declaration":
        found = _declaration_context(ctx)
        if found is None:
            return render_page("placeholders/coming_soon.html", ctx, "contract",
                                title="Beitrittserklärung nicht gefunden", description="")
        assignment, participant, version, declaration_text, issues = found
        paperless_url = getattr(ctx.runtime, "paperless_url", "") if ctx.runtime else ""
        token = (ctx.query.get("t") or "") if ctx.query.get("batch") == "notice" else ""
        shown = notice_preview_for(ctx.db_path, token, assignment.id) if token else None
        notice_preview, batch_version = shown if shown else (None, None)
        return render_page(
            "contract/declaration.html", ctx, "contract",
            declaration_text=declaration_text, participant=participant, version=version, assignment=assignment,
            issues=issues, current=assignment, m=assignment, notice_methods=NOTICE_METHODS, today=date.today(),
            paperless_url=paperless_url, paperless_link=lambda number: document_link(paperless_url, number),
            acceptance_methods=ACCEPTANCE_METHODS,
            send_methods=SENDABLE_NOTICE_METHODS, local_today=local_today(),
            notice_docs=notice_documents(ctx.db_path, [assignment]),
            events=list_events(ctx.db_path, entity="participant", entity_id=participant.participant_id),
            return_to_declaration=True, notice_preview=notice_preview, batch_version=batch_version,
            token=token if notice_preview else "",
        )

    settings = get_contract_settings(ctx.db_path)
    community = get_community(ctx.db_path)
    current_version = get_contract_version_for_date(ctx.db_path)
    participant_version = get_participant_version(ctx.db_path)
    versions = list_contract_versions(ctx.db_path)

    all_participants = list_participants(ctx.db_path)
    participant_lookup = {p.participant_id: p for p in all_participants}
    joinable = _joinable_versions(ctx.db_path)
    # One block per joinable version (the one in force and/or scheduled ones);
    # "unassigned" = not yet on the LAST joinable version, where new members go by default.
    version_assignments = [(v, list_assignments_for_version(ctx.db_path, v.id)) for v in joinable]
    assignments: list[ParticipantContractAssignment] = version_assignments[0][1] if version_assignments else []
    # Who can be added: everyone without a running membership (new members and
    # re-entries after a departure — ADR-0009).
    running = {m.participant_id for m in list_memberships(ctx.db_path)
               if m.left_at is None or m.left_at >= date.today()}
    unassigned_participants = [p for p in all_participants if p.participant_id not in running]

    form_version: ContractVersion | None = None
    form_mode = "create"

    edit_raw = ctx.query.get("edit")
    copy_from_raw = ctx.query.get("copy_from")
    if edit_raw:
        try:
            candidate = get_contract_version(ctx.db_path, int(edit_raw))
        except ValueError:
            candidate = None
        if candidate is not None and candidate.status == CONTRACT_STATUS_DRAFT:
            form_version = candidate
            form_mode = "update"
    elif copy_from_raw:
        try:
            source = get_contract_version(ctx.db_path, int(copy_from_raw))
        except ValueError:
            source = None
        if source is not None:
            form_version = replace(
                source, id=None, version=0, status=CONTRACT_STATUS_DRAFT,
                valid_from=None, valid_until=None, supersedes_version_id=None,
            )

    if form_version is None:
        form_version = _blank_form_version(ctx.db_path, settings)

    return render_page(
        "contract/view.html", ctx, "contract",
        settings=settings, community=community, current_version=current_version,
        participant_version=participant_version, joinable_versions=joinable,
        version_assignments=version_assignments, acceptance_methods=ACCEPTANCE_METHODS,
        billing_cycles=BILLING_CYCLES, founding_warning=_founding_warning(community, versions),
        versions=versions, form_version=form_version, form_mode=form_mode, today=date.today(),
        **_reference_choices(ctx.db_path, form_version, settings),
        assignments=assignments, participant_lookup=participant_lookup,
        unassigned_participants=unassigned_participants,
        participant_roles=roles_by_participant(list_meters(ctx.db_path)),
        draft_gaps={v.id: contract_gap(get_latest_relevant_version(ctx.db_path), v.valid_from)
                    for v in versions if v.status == CONTRACT_STATUS_DRAFT},
    )


def _founding_warning(community, versions: list[ContractVersion]) -> str | None:
    """Warn while the founding version is published but the grid operator hasn't confirmed that start."""
    published = sorted(
        (v for v in versions if v.status == "published" and v.valid_from is not None), key=lambda v: v.valid_from,
    )
    if not published:
        return None
    founding = published[0]
    confirmed = community.vnb_confirmed_start if community else None
    if confirmed is not None and confirmed <= founding.valid_from:
        return None
    if confirmed is not None:
        return (
            f"Der Netzbetreiber hat den Start erst per {confirmed.strftime('%d.%m.%Y')} bestätigt, der Vertrag "
            f"gilt ab {founding.valid_from.strftime('%d.%m.%Y')}. Bis dahin teilt der Netzbetreiber keinen LEG-Strom zu."
        )
    return (
        f"Vertrag gilt ab {founding.valid_from.strftime('%d.%m.%Y')} — die Bestätigung des Netzbetreibers für diesen "
        "Start ist unter „Gemeinschaft“ noch nicht erfasst. Ohne sie teilt der Netzbetreiber keinen LEG-Strom zu."
    )


def _recorded_by(ctx: RequestContext) -> str:
    return get_contract_settings(ctx.db_path).representative_name or "LEG-Vertreter"


def handle_post(ctx: RequestContext) -> str | None:
    """Dispatch settings/draft-create/draft-update/draft-delete/publish/withdraw/end actions."""
    if ctx.segments == ["settings"]:
        save_contract_settings(ctx.db_path, _settings_from_form(ctx))
        get_state().set_flash("Vorschlagswerte gespeichert.", ok=True)
        return None

    if ctx.segments == ["draft", "create"]:
        community = get_community(ctx.db_path)
        if community is None:
            raise FormError('Keine Gemeinschaft eingerichtet — zuerst unter "Gemeinschaft" anlegen.')
        version = _version_from_form(ctx)
        version.template_sha256 = legal_text_template_sha256()
        # The version number is only assigned on insert, but the closing
        # identification block in the rendered text needs it — save first,
        # then render with the now-known number and patch the text in.
        saved = save_draft_version(ctx.db_path, version)
        saved.contract_text_snapshot = render_contract_text(saved, community.name)
        saved = update_draft_version(ctx.db_path, saved.id, saved)
        get_state().set_flash(f"Entwurf Version {saved.version} erstellt.", ok=True)
        return None

    if ctx.segments == ["draft", "update"]:
        try:
            version_id = int(ctx.form.get("version_id", ""))
        except ValueError:
            raise FormError("Ungültige Vertragsversion.")
        community = get_community(ctx.db_path)
        if community is None:
            raise FormError('Keine Gemeinschaft eingerichtet — zuerst unter "Gemeinschaft" anlegen.')
        existing = get_contract_version(ctx.db_path, version_id)
        if existing is None:
            raise FormError(f"Vertragsversion {version_id} wurde nicht gefunden.")
        version = _version_from_form(ctx)
        version.version = existing.version
        version.template_sha256 = legal_text_template_sha256()
        version.contract_text_snapshot = render_contract_text(version, community.name)
        try:
            update_draft_version(ctx.db_path, version_id, version)
        except ContractWorkflowError as exc:
            raise FormError(str(exc))
        get_state().set_flash("Entwurf gespeichert.", ok=True)
        return None

    if ctx.segments == ["draft", "delete"]:
        try:
            version_id = int(ctx.form.get("version_id", ""))
        except ValueError:
            raise FormError("Ungültige Vertragsversion.")
        try:
            delete_draft(ctx.db_path, version_id)
        except ContractWorkflowError as exc:
            raise FormError(str(exc))
        get_state().set_flash("Entwurf gelöscht.", ok=True)
        return None

    if ctx.segments == ["publish"]:
        try:
            version_id = int(ctx.form.get("version_id", ""))
        except ValueError:
            raise FormError("Ungültige Vertragsversion.")
        is_founding = get_latest_relevant_version(ctx.db_path) is None
        consent_of_all = form_bool(ctx, "consent_of_all")
        try:
            version = publish_version(ctx.db_path, version_id, consent_of_all=consent_of_all,
                                      accept_gap=form_bool(ctx, "accept_gap"))
        except ContractWorkflowError as exc:
            raise FormError(str(exc))
        message = f"Vertragsversion {version.version} veröffentlicht."
        if version.consent_based:
            message += (" Ohne Ankündigungsfrist, weil alle Gesellschafter zustimmen — die Zustimmung jedes "
                        "Teilnehmers jetzt unter „Checkliste“ mit Nachweis erfassen.")
        elif get_latest_relevant_version(ctx.db_path) and not is_founding:
            message += " Die Mitteilung an die Teilnehmer ist jetzt unter „Checkliste“ offen."
        if is_founding and version.valid_from and version.valid_from < _add_months(date.today(), 3):
            message += (
                " Hinweis: Die Bildung der LEG ist dem Netzbetreiber üblicherweise 3 Monate im Voraus zu "
                "melden (Art. 19g Abs. 1 StromVV) — Starttermin mit dem Netzbetreiber abstimmen."
            )
        get_state().set_flash(message, ok=True)
        return None

    if ctx.segments == ["withdraw"]:
        try:
            version_id = int(ctx.form.get("version_id", ""))
        except ValueError:
            raise FormError("Ungültige Vertragsversion.")
        try:
            withdrawn = withdraw_version(ctx.db_path, version_id)
        except ContractWorkflowError as exc:
            raise FormError(str(exc))
        if withdrawn.status == "withdrawn":
            get_state().set_flash(
                f"Version {withdrawn.version} zurückgezogen und mit allen Unterschriften archiviert. Eine korrigierte "
                "Fassung kann jetzt veröffentlicht werden (auch mit demselben Startdatum); die Teilnehmer "
                "unterschreiben die neue Fassung neu.", ok=True,
            )
        else:
            get_state().set_flash("Veröffentlichung zurückgezogen — wieder ein Entwurf.", ok=True)
        return None

    if ctx.segments == ["end"]:
        try:
            version_id = int(ctx.form.get("version_id", ""))
        except ValueError:
            raise FormError("Ungültige Vertragsversion.")
        end_date = form_date(ctx, "end_date")
        if end_date is None:
            raise FormError("Enddatum ist erforderlich.")
        community = get_community(ctx.db_path)
        expected_name = community.name if community else ""
        if (ctx.form.get("confirm_name") or "").strip() != expected_name:
            raise FormError("Zur Bestätigung bitte den Namen der Gemeinschaft exakt eingeben.")
        try:
            end_contract(ctx.db_path, version_id, end_date)
        except ContractWorkflowError as exc:
            raise FormError(str(exc))
        get_state().set_flash("Vertrag beendet.", ok=True)
        return None

    if ctx.segments == ["participants", "add"]:
        joinable = _joinable_versions(ctx.db_path)
        if not joinable:
            raise FormError("Kein veröffentlichter Vertrag — zuerst eine Vertragsversion veröffentlichen.")
        current_version = joinable[-1]
        requested = (ctx.form.get("contract_version_id") or "").strip()
        if requested:
            matching = [v for v in joinable if str(v.id) == requested]
            if not matching:
                raise FormError("Diese Vertragsversion kann nicht (mehr) gewählt werden.")
            current_version = matching[0]
        participant_id = form_required(ctx, "participant_id", label="Teilnehmer")
        valid_from = form_date(ctx, "valid_from")
        if valid_from is None:
            raise FormError("'Beitritt per' ist erforderlich.")
        _require_month_start(valid_from, label="Beitritt per")
        if current_version.valid_from and valid_from < current_version.valid_from:
            raise FormError(
                f"'Beitritt per' liegt vor dem Inkrafttreten des Vertrags "
                f"({current_version.valid_from.strftime('%d.%m.%Y')})."
            )

        participant = get_participant(ctx.db_path, participant_id)
        if participant is None:
            raise FormError(f"Teilnehmer '{participant_id}' wurde nicht gefunden.")
        roles = participant_roles(m for m in list_meters(ctx.db_path) if m.participant_id == participant_id)
        if not roles.meter_ids:
            raise FormError(
                f"'{participant.label}' hat keinen aktiven Messpunkt mit Rolle — zuerst unter „Messpunkte“ "
                "zuweisen (die Rolle in der LEG ergibt sich aus den Messpunkten)."
            )

        warning = _vnb_notice_warning(current_version, valid_from)
        try:
            assign_contract(
                ctx.db_path, participant_id, current_version.id,
                joined_at=valid_from, accepted_at=None,
            )
        except ParticipantContractError as exc:
            raise FormError(str(exc))
        message = f"Teilnehmer '{participant.label}' zum Vertrag hinzugefügt — Beitrittserklärung noch zu bestätigen."
        if warning:
            message = f"{message} {warning}"
        get_state().set_flash(message, ok=True)
        return None

    if len(ctx.segments) == 3 and ctx.segments[0] == "participants":
        try:
            assignment_id = int(ctx.segments[1])
        except ValueError:
            raise FormError("Ungültige Zuordnung.")
        action = ctx.segments[2]

        def _run(fn, message: str) -> None:
            try:
                fn()
            except ParticipantContractError as exc:
                raise FormError(str(exc))
            get_state().set_flash(message, ok=True)

        if action == "welcome":
            return _send_welcome(ctx, assignment_id)

        if action == "issue":
            issued_at = form_date(ctx, "issued_at") or date.today()
            snapshot = _current_declaration_text(ctx, assignment_id)
            _run(lambda: mark_declaration_issued(ctx.db_path, assignment_id, issued_at, snapshot=snapshot),
                 "Beitrittserklärung als ausgestellt erfasst und in dieser Fassung eingefroren.")
            return None

        if action == "confirm":
            signed_at = form_date(ctx, "signed_at")
            if signed_at is None:
                raise FormError("Das Datum der Unterschrift ist erforderlich.")
            method = form_required(ctx, "acceptance_method", label="Art der Zustimmung")
            signed_by = form_required(ctx, "signed_by", label="Unterzeichnet von")
            paper_location = (ctx.form.get("paper_original_location") or "").strip()[:200]
            paperless_id, paperless_asn = _paperless(ctx, "signed_")
            if not ctx.form.get("_uploaded_sha256") and not paper_location and paperless_id is None:
                raise FormError(
                    "Nachweis fehlt: das unterschriebene Dokument hochladen, die Paperless-Nr. oder den Ablageort "
                    "des Papieroriginals angeben."
                )
            snapshot = _current_declaration_text(ctx, assignment_id)
            _run(lambda: mark_accepted(
                ctx.db_path, assignment_id, signed_at, method=method, signed_by=signed_by,
                recorded_by=_recorded_by(ctx),
                document_location=ctx.form.get("_uploaded_location", ""),
                document_sha256=ctx.form.get("_uploaded_sha256", ""),
                paper_location=paper_location, snapshot=snapshot,
                paperless_id=paperless_id, paperless_asn=paperless_asn,
            ), "Unterschrift erfasst." + (" Dokument gespeichert." if ctx.form.get("_uploaded_sha256") else ""))
            return None

        if action == "notify":
            notified_at = form_date(ctx, "notified_at") or date.today()
            evidence = (ctx.form.get("notice_evidence") or "").strip()[:500]
            method = (ctx.form.get("notice_method") or "").strip()
            if method and method not in NOTICE_METHODS:
                raise FormError("Unbekannte Versandart.")
            if not method and not evidence:
                raise FormError("Bitte die Versandart wählen oder angeben, wie mitgeteilt wurde.")
            paperless_id, paperless_asn = _paperless(ctx, "notice_")
            _run(lambda: mark_notified(ctx.db_path, assignment_id, notified_at, evidence=evidence, method=method,
                                       paperless_id=paperless_id, paperless_asn=paperless_asn,
                                       recorded_by=_recorded_by(ctx)),
                 "Mitteilung über die Vertragsversion erfasst (keine Zustimmung).")
            return None

        if action == "consent":
            consent_at = form_date(ctx, "consent_at")
            if consent_at is None:
                raise FormError("Das Datum der Zustimmung ist erforderlich.")
            evidence = (ctx.form.get("consent_evidence") or "").strip()[:500]
            paperless_id, paperless_asn = _paperless(ctx, "consent_")
            _run(lambda: mark_consent(ctx.db_path, assignment_id, consent_at, evidence=evidence,
                                      paperless_id=paperless_id, paperless_asn=paperless_asn,
                                      recorded_by=_recorded_by(ctx)),
                 "Zustimmung zur Vertragsversion erfasst.")
            return None

        if action == "vnb-notified":
            notified_at = form_date(ctx, "vnb_notified_at") or date.today()
            paperless_id, paperless_asn = _paperless(ctx, "")
            _run(lambda: mark_vnb_notified(ctx.db_path, assignment_id, notified_at,
                                           paperless_id=paperless_id, paperless_asn=paperless_asn),
                 "Meldung an den Netzbetreiber erfasst.")
            return None

        if action == "vnb-confirmed":
            confirmed_at = form_date(ctx, "vnb_confirmed_at") or date.today()
            effective_start = form_date(ctx, "effective_start_at")
            if effective_start is None:
                raise FormError("Der vom Netzbetreiber bestätigte Beginn ist erforderlich.")
            paperless_id, paperless_asn = _paperless(ctx, "")
            _run(lambda: mark_vnb_confirmed(ctx.db_path, assignment_id, confirmed_at, effective_start,
                                            paperless_id=paperless_id, paperless_asn=paperless_asn),
                 "Bestätigung des Netzbetreibers erfasst.")
            return None

        if action == "depart":
            end_date = form_date(ctx, "end_date")
            if end_date is None:
                raise FormError("Austrittsdatum ist erforderlich.")
            _require_month_end(end_date, label="Austritt per")
            reason = form_required(ctx, "exit_reason", label="Grund")
            _run(lambda: record_departure(ctx.db_path, assignment_id, end_date, reason=reason),
                 "Austritt erfasst. Er gilt für alle Vertragsversionen dieser Mitgliedschaft. Meldung an den "
                 "Netzbetreiber mindestens 1 Monat im Voraus (Art. 19g Abs. 1 StromVV); danach gegebenenfalls "
                 "eine Schlussabrechnung erstellen.")
            return None

        if action == "correct":
            section = ctx.form.get("section") or ""
            values = _correction_values(ctx, section)
            reason = (ctx.form.get("correction_reason") or "").strip()[:500]
            try:
                result = correct_assignment(ctx.db_path, assignment_id, section, values, reason=reason,
                                            recorded_by=_recorded_by(ctx))
            except ParticipantContractError as exc:
                raise FormError(str(exc))
            _flash_correction(ctx, result)
            return None

        if action == "remove-signature":
            reason = (ctx.form.get("correction_reason") or "").strip()[:500]
            try:
                result = remove_signature(ctx.db_path, assignment_id, reason=reason)
            except ParticipantContractError as exc:
                raise FormError(str(exc))
            _flash_correction(ctx, result)
            return None

    raise FormError("Unbekannte Aktion.")


# ── Corrections (form parsing) ──────────────────────────────────────────────


def _paperless(ctx: RequestContext, prefix: str) -> tuple[int | None, int | None]:
    try:
        return (parse_number(ctx.form.get(f"{prefix}paperless_id"), label="Paperless-Nr."),
                parse_number(ctx.form.get(f"{prefix}paperless_asn"), label="ASN"))
    except PaperlessValueError as exc:
        raise FormError(str(exc))


def _correction_values(ctx: RequestContext, section: str) -> dict:
    """The submitted fields of one correction section, typed (empty = clear)."""
    if section not in CORRECTION_FIELDS:
        raise FormError("Unbekannter Bereich für eine Korrektur.")
    values: dict = {}
    for name in CORRECTION_FIELDS[section]:
        if name not in ctx.form:
            continue
        if name.endswith("_at"):
            values[name] = form_date(ctx, name)
        elif name.endswith("_paperless_id") or name.endswith("_paperless_asn"):
            try:
                values[name] = parse_number(ctx.form.get(name), label="Paperless-Nr./ASN")
            except PaperlessValueError as exc:
                raise FormError(str(exc))
        else:
            values[name] = (ctx.form.get(name) or "").strip()[:500]
    return values


def _flash_correction(ctx: RequestContext, result) -> None:
    changed = "; ".join(f"{label}: {old} → {new}" for label, old, new in result.changes)
    message = f"Korrigiert ({changed})."
    if result.affected_run_ids and ctx.runtime is not None:
        from shareomat.database.billing import released_runs_differing
        differing = released_runs_differing(ctx.db_path, ctx.runtime, result.affected_run_ids)
        for run in differing:
            label = run.period_label or f"{run.period_start} – {run.period_end}"
            get_state().add_warning(
                f"Freigegebene Abrechnung {label} würde nach einer Korrektur bei den Teilnehmerdaten anders "
                "ausfallen. Sie bleibt unverändert – bitte prüfen, ob eine Korrekturabrechnung nötig ist."
            )
        if differing:
            message += " Korrekturabrechnung prüfen: siehe Hinweis auf der Übersicht."
    get_state().set_flash(message, ok=True)
