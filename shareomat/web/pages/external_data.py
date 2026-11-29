# -*- coding: utf-8 -*-
"""
File: shareomat/web/pages/external_data.py

Purpose:
    "Externe Daten" admin page: ENTSO-E API token (status only, kept in the
    secret store), on-demand ElCom tariff
    lookup, on-demand SNB exchange rate lookup, on-demand BFE official
    reference-price fetch, and a log of recent external data fetches.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Every fetch action follows the same redirect-after-POST pattern as
    every other admin page: the result is persisted, logged to
    data_imports, summarized in the flash message, then the page reloads
    showing the updated tables and import history.

    ElCom, SNB, and BFE results are all persisted now (elcom_tariffs,
    exchange_rates, reference_prices respectively) — a fetch is not just
    a log line, it produces a real, browsable table below its form, kept
    up to date via upsert on the next fetch of the same
    municipality/year or currency/period.

    Fetches run synchronously inside the POST request (SPARQL/REST calls
    typically take ~1s); the web server is threaded (ThreadingHTTPServer)
    so this does not block other visitors.

    The Swisseldex card is different: its test and sync run in the
    SwisseldexReceiver's own thread (one login per minute, see
    shareomat.core.collector.swisseldex_receiver). The POST only queues the
    request and waits a bounded time for the result; a request that must wait
    for the login gate returns at once and shows up in the card's log.
    Swisseldex writes nothing to data_imports. The only thing the card stores
    in the database is the automatic-sync schedule (on/off, interval): saved
    first, then handed to the running receiver, audit-logged.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Callable, TypeVar

from shareomat.config import SWISSELDEX_SYNC_INTERVALS_HOURS
from shareomat.core.price_validation import PriceValidationError

from shareomat.database.audit import log_event
from shareomat.database.data_imports import list_recent_imports, record_import
from shareomat.database.elcom_tariffs import list_elcom_tariffs, save_elcom_tariffs
from shareomat.database.exchange_rates import list_exchange_rates, save_exchange_rates
from shareomat.database.external_settings import get_external_data_settings, save_external_data_settings
from shareomat.database.reference_prices import list_reference_prices, save_reference_price
from shareomat.database.settings import (
    get_swisseldex_schedule,
    save_swisseldex_schedule,
    swisseldex_interval_from_text,
)
from shareomat.external_data.bfe import BfeFetchError, download_reference_prices
from shareomat.external_data.elcom import ElcomFetchError, download_elcom_tariffs
from shareomat.external_data.market_forecast import MarketForecastError, download_exchange_rates
from shareomat.models.external_data import DataImportRecord, ExternalDataSettings, ReferencePrice
from shareomat.web.rendering import FormError, RequestContext, form_bool, render_page
from shareomat.web.state import get_state

_T = TypeVar("_T")
_SUMMARY_ITEM_LIMIT = 12
# How long a Swisseldex button waits for its result inside the request.
_SWISSELDEX_WAIT_SECONDS = 20.0
_LOCAL_TZ = ZoneInfo(os.environ.get("SHAREOMAT_TZ", "Europe/Zurich"))


def _summarize(items: list[_T], formatter: Callable[[_T], str], *, limit: int = _SUMMARY_ITEM_LIMIT) -> str:
    """Render up to `limit` items as a compact 'a=1, b=2, …' string for a data_imports detail field."""
    shown = ", ".join(formatter(item) for item in items[:limit])
    if len(items) > limit:
        shown += f", … ({len(items) - limit} weitere)"
    return shown


def _local_time(value: str | None) -> str:
    """ISO timestamp (UTC) of the Swisseldex state as local 'dd.mm.yyyy HH:MM', or '–'."""
    if not value:
        return "–"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(_LOCAL_TZ).strftime("%d.%m.%Y %H:%M")


def _sx_legs(db_path) -> list[dict]:
    """The LEGs to choose the Swisseldex block from (only with more than one LEG)."""
    from shareomat.database.community import list_legs
    legs = list_legs(db_path) if db_path is not None else []
    return legs if len(legs) > 1 else []


def _sx_scope(ctx: RequestContext, key: str):
    """use_leg() for the LEG whose Swisseldex block is shown/used (sx_leg), else the original LEG."""
    from contextlib import nullcontext

    from shareomat.database.community import leg_row_id_by_key, original_leg_row_id
    from shareomat.leg_context import use_leg

    key = (key or "").strip()
    if not key:
        original = original_leg_row_id(ctx.db_path) if ctx.db_path is not None else None
        return use_leg(original) if original is not None else nullcontext()
    row_id = leg_row_id_by_key(ctx.db_path, key)
    if row_id is None:
        raise FormError("Diese LEG gibt es nicht.")
    return use_leg(row_id)


def _swisseldex_action(kind: str, label: str) -> None:
    """Queue a Swisseldex test/sync and flash its result, or that it runs in the background."""
    receiver = get_state().swisseldex
    if receiver is None:
        raise FormError("Swisseldex ist nicht aktiviert (Add-on-Optionen, Abschnitt «Swisseldex»).")
    outcome = receiver.request(kind)
    if not outcome.accepted:
        get_state().set_flash(f"{label}: {outcome.message}", ok=False)
        return
    if outcome.starts_in_seconds <= 0:
        record = receiver.wait_for_run(outcome.run_id, timeout=_SWISSELDEX_WAIT_SECONDS)
        if record is not None:
            get_state().set_flash(f"{label}: {record['message']}", ok=record["result"] != "error")
            return
    get_state().set_flash(
        f"{label}: {outcome.message} Das Ergebnis erscheint im Swisseldex-Protokoll (Seite neu laden).", ok=True,
    )


def _addon_schedule() -> tuple[bool, int]:
    """Automatic sync as set in the add-on options (the fallback until it is saved here)."""
    runtime = get_state().runtime
    if runtime is None:
        return False, 6
    return runtime.swisseldex.auto_sync, runtime.swisseldex.sync_interval_hours


def _schedule_label(auto_sync: bool, interval_hours: int) -> str:
    return f"ein, alle {interval_hours} h" if auto_sync else "aus"


def _save_swisseldex_schedule(ctx: RequestContext) -> None:
    """Store on/off and interval, then apply them to the running receiver at once."""
    receiver = get_state().swisseldex
    if receiver is None:
        raise FormError("Swisseldex ist nicht aktiviert (Add-on-Optionen, Abschnitt «Swisseldex»).")
    interval = swisseldex_interval_from_text(ctx.form.get("interval_hours"))
    if interval is None:
        raise FormError("Ungültiges Intervall. Möglich sind 1, 3, 6, 12 oder 24 Stunden.")
    auto_sync = form_bool(ctx, "auto_sync")
    if auto_sync and not receiver.configured:
        raise FormError("Nicht eingeschaltet: Benutzername oder Passwort fehlt in den Add-on-Optionen "
                        "(Abschnitt «Swisseldex»).")
    before = receiver.schedule()
    save_swisseldex_schedule(ctx.db_path, auto_sync, interval)
    receiver.set_schedule(auto_sync, interval)
    log_event(ctx.db_path, "swisseldex", "schedule", "changed",
              f"vorher: {_schedule_label(*before)}; neu: {_schedule_label(auto_sync, interval)}")
    if auto_sync:
        get_state().set_flash(
            f"Automatische Synchronisation eingeschaltet: alle {interval} Stunden. Gilt sofort, ohne Neustart.",
            ok=True,
        )
    else:
        get_state().set_flash(
            "Automatische Synchronisation ausgeschaltet. Bitte regelmässig von Hand synchronisieren: "
            "Swisseldex hält Nachrichten höchstens 30 Tage bereit.",
            ok=False,
        )


def _swisseldex_view(receiver) -> dict | None:
    """The receiver's snapshot plus the SX-2 import result per received file (from the database)."""
    if receiver is None:
        return None
    from shareomat.database.sdat_store import documents_by_sha, established_community_id

    view = receiver.snapshot()
    view["interval_choices"] = SWISSELDEX_SYNC_INTERVALS_HOURS
    db_path = get_state().db_path
    if db_path is None:
        return view
    addon_auto, addon_interval = _addon_schedule()
    schedule = get_swisseldex_schedule(db_path, addon_auto, addon_interval)
    view["schedule_from_addon"] = schedule.from_addon_options
    view["addon_schedule"] = _schedule_label(addon_auto, addon_interval)
    view["addon_differs"] = (not schedule.from_addon_options
                             and view["addon_schedule"] != _schedule_label(schedule.auto_sync, schedule.interval_hours))
    documents = documents_by_sha(db_path)
    for entry in view["files"]:
        record = documents.get(entry["sha256"])
        entry["import_outcome"] = record.outcome if record else ""
        entry["import_message"] = record.message if record else ""
        entry["import_type"] = record.document_type if record else ""
    view["pending_import"] = sum(1 for f in view["files"] if f["status"] == "received" and f["import_outcome"] != "imported")
    view["community_id"] = established_community_id(db_path)
    return view


_TOKEN_SOURCE_TEXT = {
    "store": "hinterlegt (hier eingegeben)",
    "secrets_file": "hinterlegt (aus der Add-on-Option bzw. Geheimnisdatei, hier nicht änderbar)",
    "environment": "hinterlegt (aus der Umgebungsvariable, hier nicht änderbar)",
}


def _token_view(db_path) -> dict:
    """Status of the ENTSO-E token: never the value, only whether and where it is set."""
    from shareomat.secret_store import ENTSOE_API_TOKEN, SOURCE_STORE, resolve
    _, source = resolve(db_path, ENTSOE_API_TOKEN)
    return {"set": bool(source), "status": _TOKEN_SOURCE_TEXT.get(source, "nicht hinterlegt"),
            "changeable": source in ("", SOURCE_STORE)}


def _save_entsoe_token(ctx: RequestContext) -> None:
    """Replace or delete the token in the secret store (the password check runs in the server first)."""
    from shareomat.database.audit import log_event
    from shareomat.secret_store import ENTSOE_API_TOKEN, SecretStore, SecretStoreError, store_path

    if not _token_view(ctx.db_path)["changeable"]:
        raise FormError("Der Token kommt aus der Add-on-Option bzw. Umgebung und lässt sich hier nicht ändern.")
    store = SecretStore(store_path(ctx.db_path))
    try:
        if ctx.form.get("delete") == "1":
            if store.delete(ENTSOE_API_TOKEN):
                log_event(ctx.db_path, "secrets", ENTSOE_API_TOKEN, "deleted", "ENTSO-E-Token gelöscht")
            get_state().set_flash("ENTSO-E-Token gelöscht.", ok=True)
            return
        token = (ctx.form.get("entsoe_api_token") or "").strip()
        if not token:
            raise FormError("Bitte den neuen Token eingeben.")
        store.set(ENTSOE_API_TOKEN, token)
    except SecretStoreError as exc:
        raise FormError(f"Token nicht gespeichert: {exc}")
    log_event(ctx.db_path, "secrets", ENTSOE_API_TOKEN, "changed", "ENTSO-E-Token neu hinterlegt")
    get_state().set_flash("ENTSO-E-Token hinterlegt.", ok=True)


def _coordinator_prices_store(db_path) -> Path:
    """coordinator.db next to the database, where the day-ahead prices for Emsomat are kept."""
    from shareomat.sparkplug.coordinator_store import coordinator_db_path, ensure_separate_from, init_coordinator_db
    store = coordinator_db_path(db_path)
    ensure_separate_from(db_path, store)
    init_coordinator_db(store)
    return store


def _day_ahead_view(db_path) -> dict:
    """Today's and tomorrow's day-ahead prices (local time), per hour, with min/mean/max per day.

    Shown at the hour; where ENTSO-E publishes finer slots (15 min), the row is their mean and says so.
    Nothing is created on a GET: without coordinator.db there is simply no list yet.
    """
    from shareomat.database.day_ahead_prices import latest_fetched_at, list_day_ahead_prices
    from shareomat.sparkplug.coordinator_store import coordinator_db_path, init_coordinator_db

    store = coordinator_db_path(db_path)
    if not store.is_file():
        return {"days": [], "fetched_at": None}
    init_coordinator_db(store)
    today = datetime.now(_LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    points = list_day_ahead_prices(store, start=today.astimezone(timezone.utc),
                                   end=(today + timedelta(days=2)).astimezone(timezone.utc))
    by_hour: dict = {}
    for point in points:
        local = point.slot_start.astimezone(_LOCAL_TZ)
        by_hour.setdefault((local.date(), local.hour), []).append(point.price_chf_kwh)
    days: dict = {}
    for (day, hour), prices in sorted(by_hour.items()):
        mean = (sum(prices) / len(prices)).quantize(Decimal("0.0001"))
        days.setdefault(day, []).append({"hour": f"{hour:02d}:00", "price": mean, "points": len(prices)})
    view_days = []
    for day, rows in days.items():
        values = [row["price"] for row in rows]
        view_days.append({"date": day.strftime("%d.%m.%Y"), "label": "heute" if day == today.date() else "morgen",
                          "rows": rows, "min": min(values), "max": max(values),
                          "mean": (sum(values) / len(values)).quantize(Decimal("0.0001"))})
    fetched = latest_fetched_at(store)
    return {"days": view_days, "fetched_at": _local_time(fetched.isoformat()) if fetched else None}


def _fetch_day_ahead(ctx: RequestContext) -> None:
    from shareomat.core.pipeline.export_price_forecast import fetch_day_ahead_prices
    from shareomat.secret_store import entsoe_api_token

    token = entsoe_api_token(ctx.db_path)
    if not token:
        raise FormError("Zuerst oben den ENTSO-E-Token hinterlegen.")
    result = fetch_day_ahead_prices(_coordinator_prices_store(ctx.db_path), api_token=token)
    now = datetime.now(timezone.utc)
    if not result.written:
        record_import(ctx.db_path, DataImportRecord(source="ENTSO-E", data_type="day_ahead_prices", status="error",
                                                    fetched_at=now, detail=result.error))
        get_state().set_flash(f"Day-Ahead-Preise nicht abgerufen (die bisherigen bleiben): {result.error}", ok=False)
        return
    rate = (f"EUR/CHF {result.eur_chf_rate.quantize(Decimal('0.0001'))} (SNB-Monatsmittel)" if result.rate_from_snb
            else "SNB nicht erreichbar, Ersatzkurs 1.0: CHF-Werte nur ungefähr")
    record_import(ctx.db_path, DataImportRecord(source="ENTSO-E", data_type="day_ahead_prices", status="ok",
                                                fetched_at=now, detail=f"{result.written} Preis(e), {rate}"))
    get_state().set_flash(f"Day-Ahead-Preise abgerufen: {result.written} Wert(e), umgerechnet mit {rate}.",
                          ok=result.rate_from_snb)


def handle_get(ctx: RequestContext) -> str:
    """Render settings, fetched-data tables, and the recent-imports log."""
    settings = get_external_data_settings(ctx.db_path)
    imports = list_recent_imports(ctx.db_path)
    pv_reference_prices = list_reference_prices(ctx.db_path, technology="pv")
    exchange_rates = list_exchange_rates(ctx.db_path, currency="EUR")
    elcom_tariffs = list_elcom_tariffs(
        ctx.db_path,
        municipality_bfs_number=settings.municipality_bfs_number or None,
    )
    sx_leg_key = (ctx.query.get("sx_leg") or "").strip()
    try:
        with _sx_scope(ctx, sx_leg_key):
            sx_view = _swisseldex_view(get_state().swisseldex)
    except FormError:
        sx_leg_key, sx_view = "", _swisseldex_view(get_state().swisseldex)
    return render_page(
        "external_data/edit.html", ctx, "external_data",
        settings=settings, imports=imports, now_year=date.today().year, entsoe_token=_token_view(ctx.db_path),
        pv_reference_prices=pv_reference_prices, day_ahead=_day_ahead_view(ctx.db_path),
        exchange_rates=exchange_rates,
        elcom_tariffs=elcom_tariffs,
        swisseldex=sx_view, sx_legs=_sx_legs(ctx.db_path), sx_leg_key=sx_leg_key,
        sx_time=_local_time,
        sx_errors_only=ctx.query.get("swisseldex") == "fehler",
    )


def handle_post(ctx: RequestContext) -> str | None:
    """Save settings or run the requested on-demand external-data fetch."""
    try:
        return _handle_post(ctx)
    except PriceValidationError as exc:
        raise FormError(str(exc)) from exc


def _handle_post(ctx: RequestContext) -> str | None:
    action = ctx.segments[0] if ctx.segments else ""
    if action.startswith("swisseldex_"):
        with _sx_scope(ctx, ctx.form.get("sx_leg") or ""):
            return _handle_swisseldex_post(ctx, action)
    return _handle_other_post(ctx, action)


def _handle_swisseldex_post(ctx: RequestContext, action: str) -> str | None:

    if action == "swisseldex_test":
        _swisseldex_action("test", "Verbindungstest")
        return None

    if action == "swisseldex_sync":
        _swisseldex_action("sync", "Synchronisation")
        return None

    if action == "swisseldex_schedule":
        _save_swisseldex_schedule(ctx)
        return None

    if action == "swisseldex_import":
        receiver = get_state().swisseldex
        if receiver is None:
            raise FormError("Swisseldex ist nicht aktiviert (Add-on-Optionen, Abschnitt «Swisseldex»).")
        outcomes = [o for o in receiver.import_now() if not o.skipped]
        imported = sum(1 for o in outcomes if o.imported)
        refused = len(outcomes) - imported
        if not outcomes:
            get_state().set_flash("Import: keine neuen Dateien zu importieren.", ok=True)
        else:
            get_state().set_flash(
                f"Import: {imported} Datei(en) importiert, {refused} nicht importiert (Grund in der Tabelle).",
                ok=refused == 0,
            )
        return None
    raise FormError("Unbekannte Aktion.")


def _handle_other_post(ctx: RequestContext, action: str) -> str | None:
    if action == "entsoe_token":
        _save_entsoe_token(ctx)
        return None

    if action == "settings":
        save_external_data_settings(ctx.db_path, ExternalDataSettings(
            municipality_bfs_number=(ctx.form.get("municipality_bfs_number") or "").strip(),
        ))
        get_state().set_flash("Grundeinstellungen gespeichert.", ok=True)
        return None

    if action == "elcom":
        try:
            municipality = int(ctx.form.get("municipality_bfs_number", ""))
            year = int(ctx.form.get("year", ""))
        except ValueError:
            raise FormError("Gemeindenummer und Jahr müssen Zahlen sein.")

        # Using this municipality for a lookup also makes it the new remembered default —
        # that's the "feste Ortschaft hinterlegen" behaviour: use once, stays pre-filled next time.
        current_settings = get_external_data_settings(ctx.db_path)
        if current_settings.municipality_bfs_number != str(municipality):
            save_external_data_settings(ctx.db_path, ExternalDataSettings(municipality_bfs_number=str(municipality)))

        try:
            tariffs = download_elcom_tariffs(municipality, year)
        except ElcomFetchError as exc:
            record_import(ctx.db_path, DataImportRecord(
                source="ElCom", data_type="tariffs", status="error",
                fetched_at=datetime.now(timezone.utc), detail=str(exc),
            ))
            get_state().set_flash(f"ElCom-Abruf fehlgeschlagen: {exc}", ok=False)
            return None

        save_elcom_tariffs(ctx.db_path, str(municipality), year, tariffs)
        values = _summarize(tariffs, lambda t: f"{t.category}={t.energy_chf_kwh} CHF/kWh")
        record_import(ctx.db_path, DataImportRecord(
            source="ElCom", data_type="tariffs", status="ok",
            fetched_at=datetime.now(timezone.utc),
            detail=f"Gemeinde {municipality}/{year} gespeichert: {values}" if values
            else f"Gemeinde {municipality}/{year}: keine Kategorien gefunden",
        ))
        get_state().set_flash(
            f"ElCom-Tarife für Gemeinde {municipality} ({year}) abgerufen und gespeichert: "
            f"{len(tariffs)} Kategorie(n) — siehe Tabelle unten.",
            ok=True,
        )
        return None

    if action == "snb":
        from_period = (ctx.form.get("from_period") or "").strip()
        to_period = (ctx.form.get("to_period") or "").strip()

        try:
            rates = download_exchange_rates(from_period, to_period)
        except MarketForecastError as exc:
            record_import(ctx.db_path, DataImportRecord(
                source="SNB", data_type="exchange_rates", status="error",
                fetched_at=datetime.now(timezone.utc), detail=str(exc),
            ))
            get_state().set_flash(f"SNB-Abruf fehlgeschlagen: {exc}", ok=False)
            return None

        save_exchange_rates(ctx.db_path, "EUR", rates)
        values = _summarize(rates, lambda r: f"{r.period}={r.rate_chf_per_eur}")
        record_import(ctx.db_path, DataImportRecord(
            source="SNB", data_type="exchange_rates", status="ok",
            fetched_at=datetime.now(timezone.utc),
            detail=f"EUR/CHF {from_period}..{to_period} gespeichert: {values}" if values
            else f"EUR/CHF {from_period}..{to_period}: keine Werte gefunden",
        ))
        get_state().set_flash(
            f"SNB-Wechselkurse abgerufen und gespeichert: {len(rates)} Monatswert(e) — siehe Tabelle unten.",
            ok=True,
        )
        return None

    if action == "day_ahead":
        _fetch_day_ahead(ctx)
        return None

    if action == "bfe":
        period_type = ctx.form.get("period_type", "quarterly")
        if period_type not in ("monthly", "quarterly"):
            raise FormError("Ungültiger Zeitraum-Typ.")

        try:
            rows = download_reference_prices(period_type=period_type)
        except BfeFetchError as exc:
            # Deliberately does NOT touch shareomat.database.reference_prices — a failed
            # fetch must never overwrite the last successfully stored (and displayed) values.
            record_import(ctx.db_path, DataImportRecord(
                source="BFE", data_type=f"reference_prices_{period_type}", status="error",
                fetched_at=datetime.now(timezone.utc), detail=str(exc),
            ))
            get_state().set_flash(f"BFE-Abruf fehlgeschlagen (letzter bekannter Stand bleibt gültig): {exc}", ok=False)
            return None

        for row in rows:
            if row.technology != "pv":
                continue  # only PV reference prices are stored today; other technologies are fetched but not persisted yet
            save_reference_price(ctx.db_path, ReferencePrice(
                technology=row.technology, period_start=row.period_start, period_end=row.period_end,
                price_chf_kwh=row.price_chf_kwh, source="BFE", is_official=True,
                published_at=date.today(),
            ))
        record_import(ctx.db_path, DataImportRecord(
            source="BFE", data_type=f"reference_prices_{period_type}", status="ok",
            fetched_at=datetime.now(timezone.utc),
            detail=f"{len(rows)} Zeile(n) ({period_type}), PV-Werte gespeichert",
        ))
        get_state().set_flash(f"BFE-Referenzpreise abgerufen: {len(rows)} Zeile(n).", ok=True)
        return None

    raise FormError("Unbekannte Aktion.")
