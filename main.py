# -*- coding: utf-8 -*-
"""
File: main.py

Purpose:
    Entry point for the Shareomat settlement engine and admin web
    interface. Loads the technical runtime configuration, opens (and if
    needed initializes/imports) the SQLite administrative database, and
    starts the long-running parts: MQTT, live layer, Sparkplug with the
    coordinator clock, the web UI and the Swisseldex receiver.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Master data (community, participants, meters, tariff, operating
    settings) lives in SQLite, not in the runtime YAML — see
    SHAREOMAT_UMBAU_STRUKTUR.md. A fresh installation with an empty
    database is not an error: the web UI shows a setup wizard.

    Since 0.6.34 there is no settlement run in the background (ADR-0012):
    the meter data is the grid operator's SDAT delivery, imported by the
    Swisseldex receiver, and billing is the interactive workflow in the
    web UI. Everything that needs the configuration builds LegConfig fresh
    from SQLite (shareomat.database.config_builder.build_leg_config), so
    edits made in the admin web UI take effect at once.

    Environment variables:
        SHAREOMAT_RUNTIME_CONFIG_PATH / SHAREOMAT_CONFIG_PATH
            Path to the technical runtime YAML (paths/mqtt/email/web).
            Default: config/leg_config.yaml
        SHAREOMAT_DB_PATH
            Path to the SQLite administrative database.
            Default: data/shareomat.db
        SHAREOMAT_LOG_LEVEL
            Log verbosity: DEBUG / INFO / WARNING / ERROR
"""

from __future__ import annotations

import dataclasses
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from shareomat.config import (
    DEFAULT_WEB_BIND,
    LegConfig,
    RuntimeConfig,
    SparkplugConfig,
    SwisseldexConfig,
    WanConfig,
    load_runtime_config,
    validate_leg_config,
)
from shareomat.core.pipeline.consumption_forecast import LOOKBACK_WEEKS, compute_leg_demand_forecast
from shareomat.core.pipeline.export_price_forecast import fetch_and_persist_day_ahead_prices
from shareomat.core.pipeline.leg_billing import resolve_producer_rate_series
from shareomat.database.config_builder import IncompleteConfigError, build_leg_config
from shareomat.database.consumption_forecasts import latest_computed_at, list_consumption_forecasts, save_consumption_forecast
from shareomat.database.day_ahead_prices import latest_fetched_at, list_day_ahead_prices
from shareomat.database.migration19.report import read_report
from shareomat.database.migration19.runner import MigrationFailed
from shareomat.database.sqlite import SchemaTooNewError, SchemaTooOldError, connect, init_db, resolve_db_path
from shareomat.database.yaml_import import import_legacy_yaml_if_empty
from shareomat.ha.mqtt_runtime import setup_mqtt, shutdown_mqtt
from shareomat.secret_store import ENTSOE_API_TOKEN, entsoe_api_token, move_database_secrets, register_fixed_secrets
from shareomat.sparkplug import coordinator_mapping
from shareomat.sparkplug.bridge import mirror_host_to_uplink
from shareomat.sparkplug.coordinator_store import coordinator_db_path, ensure_separate_from, init_coordinator_db
from shareomat.sparkplug.host import SparkplugHost
from shareomat.sparkplug.participant_relay import ParticipantRelay
from shareomat.sparkplug.wan_downlink import WanDownlink
from shareomat.sparkplug.wan_uplink import build_wan_uplink
from shareomat.web.server import WebServer, get_state as get_web_state

_RUNTIME_CONFIG_PATH = Path(
    os.environ.get("SHAREOMAT_RUNTIME_CONFIG_PATH")
    or os.environ.get("SHAREOMAT_CONFIG_PATH")
    or "config/leg_config.yaml"
)

_TZ = ZoneInfo(os.environ.get("SHAREOMAT_TZ", "Europe/Zurich"))
_MIN_RECOMPUTE_INTERVAL_SECONDS = 1800  # weekday/time-of-day patterns don't change minute to minute
_MIN_EXPORT_PRICE_FETCH_INTERVAL_SECONDS = 3600  # ENTSO-E day-ahead publishes ~once/day around noon CET

# How long the coordinator tasks wait for Emsomat's NBIRTH after the first cycle of a start.
_COORDINATOR_ONLINE_WAIT_SECONDS = 30.0
# Own clock for forecast and prices to Emsomat (ADR-0012 pt. 9, B27): every 15 minutes and at once when
# Emsomat comes online. Live values are not on a clock; they go to Emsomat as they arrive.
_COORDINATOR_INTERVAL_SECONDS = 900.0
_COORDINATOR_POLL_SECONDS = 5.0
# How long a shutdown waits for running coordinator tasks. Home Assistant stops an add-on after 10 s.
_COORDINATOR_STOP_TIMEOUT_SECONDS = 5.0
# Running web requests (a release included). With the coordinator (5 s), Sparkplug and the
# live layer this stays below the 30 s in ha_addon/config.yaml, after which Home Assistant kills the add-on.
_SHUTDOWN_DRAIN_SECONDS = 15.0

logger = logging.getLogger(__name__)
_COORDINATOR_LOCK = threading.Lock()
_COORDINATOR_STOP = threading.Event()
_COORDINATOR_THREAD_LOCK = threading.Lock()
_coordinator_thread: threading.Thread | None = None
_SHUTDOWN = threading.Event()
_CLEANUP_STARTED = threading.Event()
_shutdown_deadline = 0.0
_reported_communication_problem = ""


def _first_leg_row_id(db_path: Path) -> int | None:
    """The first LEG ever created: the installation's MQTT/Sparkplug connection belongs to it (P9, ADR-0022).

    None (the default LEG) when it can't be read, e.g. before the database has its tables.
    """
    from shareomat.database.community import original_leg_row_id
    if not Path(db_path).is_file():
        return None
    try:
        return original_leg_row_id(Path(db_path))
    except sqlite3.Error:
        logger.debug("First LEG not readable, the default LEG applies", exc_info=True)
        return None


def _coordinator_store(db_path: Path) -> Path:
    """coordinator.db, created on first use. Forecasts and prices are never written to shareomat.db."""
    store = coordinator_db_path(db_path)
    ensure_separate_from(db_path, store)
    init_coordinator_db(store)
    return store


def _maybe_recompute_demand_forecast(db_path: Path) -> None:
    """Recompute the LEG demand forecast if the last one is stale, then always publish the latest.

    Throttled: the coordinator clock runs every 15 minutes, but weekday/
    time-of-day consumption patterns don't meaningfully change within half
    an hour, so recomputing every time would be wasted work — publish always
    reflects the most recently stored forecast regardless of whether this
    call recomputed it.
    """
    store = _coordinator_store(db_path)
    now = datetime.now(timezone.utc)
    last = latest_computed_at(store, scope="leg")
    if last is None or (now - last).total_seconds() >= _MIN_RECOMPUTE_INTERVAL_SECONDS:
        # Official SDAT values of the LEG (P9, concept 11.4); the copy in meter_readings is no longer kept.
        from shareomat.database.sdat_store import official_consumption_readings
        readings = official_consumption_readings(db_path, now - timedelta(weeks=LOOKBACK_WEEKS), now)
        points = compute_leg_demand_forecast(readings, now=now, horizon_days=7, tz=_TZ)
        save_consumption_forecast(store, points)


def _maybe_recompute_export_price_forecast(db_path: Path) -> None:
    """Fetch/persist native-resolution ENTSO-E day-ahead prices if stale,
    throttled (same pattern as _maybe_recompute_demand_forecast above). No-op without a configured
    ENTSO-E token - graceful degradation, not an error (see
    fetch_and_persist_day_ahead_prices())."""
    token = entsoe_api_token(db_path)
    if not token:
        return
    store = _coordinator_store(db_path)
    now = datetime.now(timezone.utc)
    last = latest_fetched_at(store)
    if last is None or (now - last).total_seconds() >= _MIN_EXPORT_PRICE_FETCH_INTERVAL_SECONDS:
        fetch_and_persist_day_ahead_prices(store, api_token=token)


def _publish_coordinator_sparkplug(sparkplug_host: SparkplugHost, config: LegConfig, db_path: Path) -> None:
    """Builds and sends the three Coordinator-/Market-Metrics
    (LEG/DemandForecast, LEG/ExportPrice, LEG/FeedInPrice) to the local
    Emsomat via one combined NCMD. Replaces the removed plain-MQTT
    {prefix}/energy_data/* topics (Hard Cut, see
    Emsomat_Shareomat_MQTT_Vertrag.md Abschnitt 1/20/21) - deliberately no
    MQTT fallback if this fails; Emsomat's own local logic covers gaps
    (leg.price_source handling on the Emsomat side)."""
    now = datetime.now(timezone.utc)
    ttl = timedelta(seconds=config.mqtt.energy_data_ttl_seconds)
    created_at_iso = now.isoformat()
    valid_until_iso = (now + ttl).isoformat()
    now_ms = int(now.timestamp() * 1000)

    # start liegt bewusst einen Tag VOR now, nicht bei now selbst - der
    # gerade laufende native Slot (Demand: 15min, Preis: z.B. stuendlich)
    # hat einen slot_start VOR now und muss trotzdem mitkommen, sonst
    # findet Emsomats slot_for(now) ("letzter Slot <= ts") keinen Treffer
    # fuer den aktuellen Zeitpunkt (siehe Testfund beim Bau dieser Abfrage).
    query_start = now - timedelta(days=1)
    store = _coordinator_store(db_path)
    demand_points = list_consumption_forecasts(store, scope="leg", start=query_start)
    near_term = [p for p in demand_points if now <= p.slot_start < now + timedelta(days=2)]
    ok_count = sum(1 for p in near_term if p.quality == "ok")
    demand_quality = "ok" if near_term and ok_count / len(near_term) >= 0.5 else "insufficient_data"
    demand_method = demand_points[0].method if demand_points else ""

    price_points = list_day_ahead_prices(store, start=query_start, end=now + timedelta(days=7))

    feed_in_series = resolve_producer_rate_series(
        config.tariff, config.processing, start=now, horizon_hours=48, tz=_TZ,
    )

    metrics = (
        coordinator_mapping.demand_forecast_to_metrics(
            demand_points, timestamp_ms=now_ms, created_at_iso=created_at_iso,
            valid_until_iso=valid_until_iso, quality=demand_quality, method=demand_method,
        )
        + coordinator_mapping.export_price_to_metrics(
            price_points, timestamp_ms=now_ms, created_at_iso=created_at_iso, valid_until_iso=valid_until_iso,
        )
        + coordinator_mapping.feed_in_price_to_metrics(
            feed_in_series, timestamp_ms=now_ms, created_at_iso=created_at_iso, valid_until_iso=valid_until_iso,
        )
    )
    sparkplug_host.publish_coordinator_ncmd(metrics)
    logger.info(
        "Sparkplug coordinator NCMD published (demand_slots=%d quality=%s, price_points=%d, feed_in_slots=%d)",
        len(demand_points), demand_quality, len(price_points), len(feed_in_series),
    )


def setup_logging() -> None:
    """Configure stdout logging with level from SHAREOMAT_LOG_LEVEL (default: INFO)."""
    log_level = getattr(logging, os.environ.get("SHAREOMAT_LOG_LEVEL", "INFO"), logging.INFO)
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
    )


def _report_communication_problem(message: str) -> None:
    """Log a communication configuration problem once and show it on the dashboard."""
    global _reported_communication_problem
    if message == _reported_communication_problem:
        return
    _reported_communication_problem = message
    logger.error("Sparkplug/WAN configuration is invalid, billing continues without it: %s", message)
    try:
        get_web_state().add_warning(f"Sparkplug-/WAN-Konfiguration ungültig, die Abrechnung läuft weiter: {message}")
    except Exception as exc:
        logger.debug("Could not publish the communication warning to the web UI: %s", exc)


def _validate_for_billing(config: LegConfig) -> None:
    """Validate a configuration; a Sparkplug/WAN problem is only reported.

    The rules stay in validate_leg_config() unchanged. Sparkplug and WAN are not
    needed to settle: an invalid combination is reported, and the affected
    connection is not started (_setup_sparkplug), but billing goes on. Any other
    ValueError is a billing configuration error and is raised.
    """
    try:
        validate_leg_config(config)
    except ValueError as exc:
        validate_leg_config(dataclasses.replace(config, sparkplug=SparkplugConfig(), wan=WanConfig()))
        _report_communication_problem(str(exc))


def _check_configuration(runtime: RuntimeConfig, db_path: Path) -> None:
    """At startup: report an invalid configuration once in the log and on the dashboard.

    Until 0.6.33 this happened in the settlement run at startup (removed with
    the CSV path, ADR-0012). A setup that is not complete yet is no error.
    """
    try:
        _validate_for_billing(build_leg_config(db_path, runtime))
    except IncompleteConfigError as exc:
        logger.info("Configuration not complete yet: %s", exc)
    except ValueError as exc:
        logger.error("Invalid configuration: %s", exc)
        get_web_state().add_warning(f"Konfiguration ungültig: {exc}")
    except Exception:
        logger.exception("Configuration could not be checked")


def _coordinator_step(name: str, step: Callable[[], None]) -> None:
    """One coordinator step: its failure is logged and affects no other step."""
    if _COORDINATOR_STOP.is_set():
        logger.info("Sparkplug coordinator step skipped, shutting down: %s", name)
        return
    try:
        step()
    except Exception:
        logger.exception("Sparkplug coordinator step failed: %s", name)


def _publish_coordinator_if_running(sparkplug_host: SparkplugHost, config: LegConfig, db_path: Path) -> None:
    """The check here ends the normal case; SparkplugHost itself closes the race with its stop()."""
    if _COORDINATOR_STOP.is_set():
        logger.info("LEG data for Emsomat not sent, shutting down")
        return
    _publish_coordinator_sparkplug(sparkplug_host, config, db_path)


def _run_coordinator_tasks(sparkplug_host: SparkplugHost, config: LegConfig, db_path: Path) -> None:
    """Forecast, price fetch and LEG data for Emsomat (automatic, only with Emsomat online).

    Runs in its own thread: a slow price server or a failing forecast can neither
    delay nor block billing. Forecast and prices are only ever used for this
    message, so without an Emsomat session there is nothing to do.
    """
    if not _COORDINATOR_LOCK.acquire(blocking=False):
        logger.debug("Sparkplug coordinator tasks already running, skipped")
        return
    from shareomat.leg_context import use_leg

    try:
        deadline = time.monotonic() + _COORDINATOR_ONLINE_WAIT_SECONDS
        while not sparkplug_host.emsomat_online and time.monotonic() < deadline:
            if _COORDINATOR_STOP.wait(0.2):
                return
        if not sparkplug_host.emsomat_online:
            logger.info("Emsomat is not online: no forecast, price fetch or LEG data in this cycle")
            return
        # The installation's Emsomat connection belongs to the first LEG (P9, ADR-0022).
        with use_leg(_first_leg_row_id(db_path)):
            _coordinator_step("demand forecast", lambda: _maybe_recompute_demand_forecast(db_path))
            _coordinator_step("export price forecast", lambda: _maybe_recompute_export_price_forecast(db_path))
            _coordinator_step("LEG data to Emsomat",
                              lambda: _publish_coordinator_if_running(sparkplug_host, config, db_path))
    finally:
        _COORDINATOR_LOCK.release()


def _start_coordinator_tasks(sparkplug_host: SparkplugHost, config: LegConfig, db_path: Path) -> None:
    """At most one worker; none once a shutdown has begun. Daemon, so that a
    request that cannot be aborted can never keep the process alive."""
    global _coordinator_thread
    with _COORDINATOR_THREAD_LOCK:
        if _COORDINATOR_STOP.is_set() or _SHUTDOWN.is_set():
            logger.info("Sparkplug coordinator tasks not started, shutting down")
            return
        if _coordinator_thread is not None and _coordinator_thread.is_alive():
            logger.debug("Sparkplug coordinator tasks still running, not started again")
            return
        try:
            thread = threading.Thread(
                target=_run_coordinator_tasks, args=(sparkplug_host, config, db_path),
                name="shareomat-coordinator", daemon=True,
            )
            thread.start()
        except Exception:
            logger.exception("Sparkplug coordinator tasks could not be started")
            return
        _coordinator_thread = thread


def _coordinator_due(now: float, last: float | None, online: bool, was_online: bool) -> bool:
    """Forecast and prices are due when Emsomat just came online, or 15 minutes after the last time."""
    if not online:
        return False
    return not was_online or last is None or now - last >= _COORDINATOR_INTERVAL_SECONDS


def _coordinator_clock(runtime: RuntimeConfig, db_path: Path, sparkplug_host: SparkplugHost) -> None:
    """Start the coordinator tasks on their own clock, independent of billing (B27).

    Until 0.6.33 forecast, price fetch and LEG data only went to Emsomat at the end of a settlement
    cycle, i.e. the CSV run (removed in 0.6.34). Contents and topics are unchanged; only the trigger is new.
    """
    last: float | None = None
    was_online = False
    while not _COORDINATOR_STOP.wait(_COORDINATOR_POLL_SECONDS) and not _SHUTDOWN.is_set():
        online = bool(sparkplug_host.emsomat_online)
        now = time.monotonic()
        if _coordinator_due(now, last, online, was_online):
            try:
                config = _first_leg_config(db_path, runtime)
            except IncompleteConfigError as exc:
                logger.debug("Coordinator clock: setup incomplete, nothing sent (%s)", exc)
            except Exception:
                logger.exception("Coordinator clock: configuration could not be built")
            else:
                _start_coordinator_tasks(sparkplug_host, config, db_path)
                last = now
        was_online = online


def _first_leg_config(db_path: Path, runtime: RuntimeConfig) -> LegConfig:
    """The configuration of the first LEG, which the installation's Emsomat connection belongs to (ADR-0022)."""
    from shareomat.leg_context import use_leg
    with use_leg(_first_leg_row_id(db_path)):
        return build_leg_config(db_path, runtime)


def _start_coordinator_clock(runtime: RuntimeConfig, db_path: Path, sparkplug_host: SparkplugHost) -> None:
    """Daemon thread; it ends with the coordinator stop of the shutdown."""
    threading.Thread(target=_coordinator_clock, args=(runtime, db_path, sparkplug_host),
                     name="shareomat-coordinator-clock", daemon=True).start()


def _stop_coordinator() -> None:
    """Stop the coordinator before the Sparkplug clients go away.

    A running forecast or HTTP request cannot be interrupted. After the
    timeout it is left behind: it can still finish writing to coordinator.db,
    but SparkplugHost refuses anything it tries to send once it is stopped.
    """
    with _COORDINATOR_THREAD_LOCK:
        _COORDINATOR_STOP.set()
        thread = _coordinator_thread
    if thread is None or not thread.is_alive():
        return
    logger.info("Waiting for the Sparkplug coordinator tasks to finish")
    thread.join(_COORDINATOR_STOP_TIMEOUT_SECONDS)
    if thread.is_alive():
        logger.warning(
            "Sparkplug coordinator task still running after %.0f s (forecast or price request cannot be "
            "aborted); left behind, it sends nothing more", _COORDINATOR_STOP_TIMEOUT_SECONDS,
        )


def _setup_live(db_path: Path, runtime: RuntimeConfig, mqtt_client: object | None) -> object | None:
    """Start the live layer (ADR-0007). Any failure, including a defect in the
    package itself, leaves Live-Energie unavailable and everything else running."""
    try:
        from shareomat.ha.live_sensors import LiveHaPublisher, publish_live_discovery
        from shareomat.live.service import LiveStatusService

        # The MQTT/Sparkplug connection of the installation belongs to the first LEG (P9, ADR-0022).
        service = LiveStatusService(db_path, leg_row_id=_first_leg_row_id(db_path))
        if mqtt_client is not None:
            publish_live_discovery(mqtt_client, runtime.mqtt)
            service.add_listener(LiveHaPublisher(mqtt_client, runtime.mqtt))
        service.start()
    except Exception:
        logger.exception("Live-Energie is not available; administration and billing continue without it")
        return None
    return service


def _live_adapters() -> tuple[type, type, str] | None:
    """(local adapter, WAN adapter, local adapter name), or None if they cannot be loaded."""
    try:
        from shareomat.live.adapters.sparkplug import EmsomatLocalAdapter, WanSparkplugAdapter
        from shareomat.models.live_source import ADAPTER_EMSOMAT_LOCAL
    except Exception:
        logger.exception("Live adapters could not be loaded; Sparkplug runs without Live-Energie")
        return None
    return EmsomatLocalAdapter, WanSparkplugAdapter, ADAPTER_EMSOMAT_LOCAL


def _wan_config_gaps(wan: WanConfig) -> list[str]:
    fields = {"wan.broker": wan.broker, "wan.group_id": wan.group_id,
              "wan.edge_node_id": wan.edge_node_id, "wan.own_participant_id": wan.own_participant_id}
    return [name for name, value in fields.items() if not value.strip()]


def _log_automatic_functions(runtime: RuntimeConfig, db_path: Path, sparkplug_host: object | None) -> None:
    """State plainly what runs by itself, so that nothing is switched on unnoticed."""
    if sparkplug_host is None:
        logger.info("Automatic functions: Sparkplug is not active, no LEG data to Emsomat, no forecast, no price fetch")
        return
    try:
        price_fetch = "active (ENTSO-E/SNB)" if entsoe_api_token(db_path) else "off (no ENTSO-E token)"
    except Exception:
        price_fetch = "unknown"
    logger.info(
        "Automatic functions: Sparkplug receives Emsomat node %s; while Emsomat is online the demand forecast "
        "and LEG data go to Emsomat every 15 minutes and when it comes online; price fetch: %s",
        runtime.sparkplug.emsomat_edge_node_id, price_fetch,
    )


def _notice_released_corrections(db_path: Path, runtime: RuntimeConfig, outcomes: list) -> None:
    """New official data for an already released period: a notice, never a change (ADR-0001/0008)."""
    from shareomat.database.billing import released_runs_needing_review
    from shareomat.database.sdat_store import imported_period

    periods = [imported_period(db_path, o.sha256) for o in outcomes if o.imported and not o.skipped]
    periods = [p for p in periods if p is not None]
    if not periods:
        return
    start, end = min(p[0] for p in periods), max(p[1] for p in periods)
    for run in released_runs_needing_review(db_path, runtime, start, end):
        label = run.period_label or f"{run.period_start} – {run.period_end}"
        get_web_state().add_warning(
            f"Freigegebene Abrechnung {label} weicht von neu importierten offiziellen SDAT-Daten ab. "
            "Sie bleibt unverändert – bitte prüfen, ob eine Korrekturabrechnung nötig ist."
        )
        logger.warning("Released billing run %s differs from newly imported SDAT data", run.id)


def _swisseldex_importer(db_path: Path, runtime: RuntimeConfig,
                         leg_row_id: int | None = None) -> Callable[[list, bool], list | None]:
    """SX-2 import of received files, then the correction notice for released periods.

    Automatic after every sync: the official data is the only meter data
    source (ADR-0012). An import during a release makes that release refuse
    (PRAGMA data_version) - nothing is released on data that just changed.
    Each receiver imports into its own LEG (P8d); without `leg_row_id`, the
    original LEG.
    """
    def run_import(files: list, automatic: bool) -> list | None:
        from shareomat.core.collector.sdat_import import import_pending
        from shareomat.database.community import original_leg_row_id
        from shareomat.leg_context import use_leg

        with use_leg(leg_row_id if leg_row_id is not None else original_leg_row_id(db_path)):
            outcomes = import_pending(db_path, files, origin="swisseldex")
            try:
                _notice_released_corrections(db_path, runtime, outcomes)
            except Exception:
                logger.exception("Check of released billing runs against new SDAT data failed")
        return outcomes
    return run_import


def _raw_backup_guard(db_path: Path, leg_folder: str = "") -> object:
    """Write-once backup of the Swisseldex originals (ADR-0010); settings read anew for every file.

    One network storage per installation; a further LEG writes into <subfolder>/<its key> (P8d).
    """
    from shareomat.core.collector.raw_backup import RawBackupGuard
    from shareomat.database.settings import get_operation_settings

    def current() -> tuple[str, str, str]:
        settings = get_operation_settings(db_path)
        return settings.raw_backup_mode, settings.raw_backup_mount, settings.raw_backup_subdir

    return RawBackupGuard(current, leg_folder=leg_folder)


def _swisseldex_config(runtime: RuntimeConfig, db_path: Path,
                       account: SwisseldexConfig | None = None) -> SwisseldexConfig:
    """The add-on's Swisseldex config (or `account`, of a further LEG) with the automatic-sync schedule saved
    on "Externe Daten" for the current LEG.

    Until it is saved there, the add-on options stay in effect unchanged.
    """
    from shareomat.database.settings import get_swisseldex_schedule

    addon = account or runtime.swisseldex
    schedule = get_swisseldex_schedule(db_path, addon.auto_sync, addon.sync_interval_hours)
    return dataclasses.replace(addon, auto_sync=schedule.auto_sync, sync_interval_hours=schedule.interval_hours)


def _setup_swisseldex(runtime: RuntimeConfig, db_path: Path) -> object | None:
    """Start the Swisseldex mailbox receiver if it is enabled in the add-on options.

    Receives into the archive (SX-1) and imports the official series (SX-2).
    Billing stays a separate, manual step. A failure here is logged and never
    stops the rest.
    """
    if not runtime.swisseldex.enabled:
        return None
    from shareomat.database.community import original_leg_row_id
    from shareomat.leg_context import use_leg
    original = original_leg_row_id(db_path)
    with connect(db_path) as conn:
        archived = original is not None and conn.execute(
            "SELECT archived_at IS NOT NULL FROM communities WHERE id = ?", (original,)).fetchone()[0]
    if archived:
        logger.warning("Swisseldex of the add-on options belongs to the first LEG, which is archived - not started")
        return None
    try:
        from shareomat.core.collector.swisseldex_receiver import SwisseldexReceiver
        web_state = get_web_state()
        with use_leg(original):
            config = _swisseldex_config(runtime, db_path)
        receiver = SwisseldexReceiver(
            config, runtime.paths.state / "swisseldex",
            warn=web_state.add_warning, unwarn=web_state.discard_warning,
            importer=_swisseldex_importer(db_path, runtime, original),
            raw_backup=_raw_backup_guard(db_path),
        )
        receiver.start()
    except Exception:
        logger.exception("Swisseldex receiver could not be started; everything else keeps running")
        return None
    return receiver


def _setup_further_swisseldex(runtime: RuntimeConfig, db_path: Path) -> dict[int, object]:
    """One Swisseldex receiver per further active LEG with an account switched on in the web UI (E4, P8d).

    Each has its own receive folder (state/swisseldex-<key>), its own raw backup subfolder and imports into
    its own LEG. A failure of one is logged and never stops the others.
    """
    from shareomat.core.collector.swisseldex_receiver import SwisseldexReceiver
    from shareomat.database.community import list_legs, original_leg_row_id
    from shareomat.database.connection_settings import swisseldex_of_current_leg
    from shareomat.leg_context import use_leg

    web_state = get_web_state()
    original = original_leg_row_id(db_path)
    receivers: dict[int, object] = {}
    for leg in list_legs(db_path):
        if leg["id"] == original:
            continue
        key = leg["key"]
        try:
            with use_leg(leg["id"]):
                account = swisseldex_of_current_leg(db_path, runtime)
                if not account.enabled:
                    continue
                config = _swisseldex_config(runtime, db_path, account)
            receiver = SwisseldexReceiver(
                config, runtime.paths.state / f"swisseldex-{key}",
                warn=lambda message, key=key: web_state.add_warning(f"LEG {key}: {message}"),
                unwarn=lambda message, key=key: web_state.discard_warning(f"LEG {key}: {message}"),
                importer=_swisseldex_importer(db_path, runtime, leg["id"]),
                raw_backup=_raw_backup_guard(db_path, key),
            )
            receiver.start()
        except Exception:
            logger.exception("Swisseldex receiver of %s could not be started; everything else keeps running", key)
            continue
        receivers[leg["id"]] = receiver
    return receivers


def _setup_sparkplug(
    runtime: RuntimeConfig, live_service: object | None = None,
) -> tuple[object | None, object | None, object | None, object | None]:
    """Start the Sparkplug B local channel (Emsomat<->Shareomat) and, if configured, the
    Cross-House WAN channel (Shareomat<->Shareomat). Returns
    (sparkplug_host, sparkplug_relay, wan_uplink, wan_downlink) - any of which is None
    if disabled or its connection failed (failure here never blocks the settlement engine
    or the plain MQTT/HA-discovery channel, see docs/Architektur/Emsomat_Shareomat_MQTT_Vertrag.md).

    Started once at process startup (like the plain mqtt_client), not per settlement cycle -
    these are long-lived Sparkplug sessions, not settlement-run outputs.
    """
    if not runtime.sparkplug.enabled:
        return None, None, None, None
    if not runtime.sparkplug.emsomat_edge_node_id.strip():
        _report_communication_problem("sparkplug.emsomat_edge_node_id is empty - Sparkplug is not started")
        return None, None, None, None

    adapters = _live_adapters() if live_service is not None else None
    if adapters is None:
        live_service = None
    local_adapter, wan_adapter, local_adapter_name = adapters or (None, None, "")

    sparkplug_relay = ParticipantRelay(runtime.sparkplug, runtime.mqtt)
    if not sparkplug_relay.start():
        logger.warning("Sparkplug ParticipantRelay could not connect — local Sparkplug channel disabled")
        sparkplug_relay = None

    wan_uplink = None
    wan_downlink = None
    wan_gaps = _wan_config_gaps(runtime.wan) if runtime.wan.enabled else []
    if wan_gaps:
        _report_communication_problem(f"missing {', '.join(wan_gaps)} - the WAN connection is not started")
    if runtime.wan.enabled and not wan_gaps and sparkplug_relay is not None:
        wan_uplink = build_wan_uplink(runtime.wan, client_id=f"{runtime.mqtt.client_id}-wan-uplink")
        if not wan_uplink.start():
            logger.warning("WAN Uplink could not connect — Cross-House uplink disabled")
            wan_uplink = None

        # Only sources registered in "Live-Energie" are accepted. Without the live layer: none.
        wan_downlink = WanDownlink(
            runtime.wan, sparkplug_relay, client_id=f"{runtime.mqtt.client_id}-wan-downlink",
            allowed_source=live_service.is_registered_wan if live_service is not None else (lambda edge, device: False),
            live_sink=wan_adapter(live_service) if live_service is not None else None,
        )
        if live_service is not None:
            live_service.register_unknown_pairs_getter(lambda: wan_downlink.unknown_pairs if wan_downlink else ())
        if not wan_downlink.start():
            logger.warning("WAN Downlink could not connect — Cross-House downlink disabled")
            wan_downlink = None

    def _on_emsomat_metrics_changed() -> None:
        if wan_uplink is None:
            return
        mirror_host_to_uplink(sparkplug_host, wan_uplink, runtime.wan.own_participant_id)

    sparkplug_host = SparkplugHost(
        runtime.sparkplug, runtime.mqtt,
        on_metrics_changed=_on_emsomat_metrics_changed if wan_uplink is not None else None,
        live_sink=local_adapter(live_service, runtime.sparkplug.emsomat_edge_node_id) if live_service is not None else None,
    )
    if live_service is not None:
        live_service.register_rebirth_handler(local_adapter_name, sparkplug_host.request_rebirth)
    if not sparkplug_host.start():
        logger.warning("Sparkplug Host could not connect — cannot read Emsomat's local Sparkplug data")
        sparkplug_host = None

    return sparkplug_host, sparkplug_relay, wan_uplink, wan_downlink


def _stop_sparkplug(components: tuple[object | None, ...]) -> None:
    """Stop the coordinator, then the Sparkplug components (host, then WAN, then relay)."""
    _stop_coordinator()
    for component in components:
        if component is None:
            continue
        try:
            component.stop()
        except Exception as exc:
            logger.warning("Sparkplug component stop failed: %s", exc)


class _ShutdownSequence:
    """Stops what was actually started, exactly once and newest first.

    Start order gives the right stop order: Swisseldex receiver, web server,
    coordinator and Sparkplug, live layer, MQTT. A failing step does
    not keep the others from running. Whatever is still alive at the end is
    logged; the process then exits, and SQLite rolls back unfinished transactions.
    """

    def __init__(self) -> None:
        self._steps: list[tuple[str, Callable[[], None]]] = []
        self._lock = threading.Lock()
        self._ran = False

    def add(self, name: str, stop: Callable[[], None]) -> None:
        self._steps.append((name, stop))

    def run(self) -> None:
        global _shutdown_deadline
        with self._lock:
            if self._ran:
                return
            self._ran = True
        _shutdown_deadline = time.monotonic() + _SHUTDOWN_DRAIN_SECONDS
        _SHUTDOWN.set()
        _CLEANUP_STARTED.set()
        _COORDINATOR_STOP.set()
        for name, stop in reversed(self._steps):
            try:
                stop()
            except Exception:
                logger.exception("Shutdown step failed: %s", name)
        others = [t.name for t in threading.enumerate() if t is not threading.current_thread() and t.is_alive()]
        logger.info("shareomat stopped; threads still alive at exit: %s", ", ".join(others) or "none")


def _drain_seconds_left() -> float:
    return max(0.0, _shutdown_deadline - time.monotonic())


def _request_shutdown(signum, frame) -> None:
    """SIGTERM and Ctrl+C ask for the shutdown; running work is not torn apart.

    A second signal ends a start that is stuck. During the cleanup itself it is ignored.
    """
    if not _SHUTDOWN.is_set():
        logger.info("Signal %s received, shutting down", signum)
        _SHUTDOWN.set()
    elif not _CLEANUP_STARTED.is_set():
        raise KeyboardInterrupt


def _install_signal_handlers() -> None:
    signal.signal(signal.SIGTERM, _request_shutdown)
    signal.signal(signal.SIGINT, _request_shutdown)


def _wait_for_shutdown() -> None:
    while not _SHUTDOWN.wait(1):
        pass


def _publish_ha_discovery(mqtt_client: object, runtime: RuntimeConfig, db_path: Path) -> None:
    """Engine status sensor at startup (B26), and the entities of the former CSV run removed (P2d)."""
    from shareomat.database.participants import list_participants
    from shareomat.ha.mqtt_discovery import publish_engine_discovery, retire_entities
    from shareomat.leg_context import use_leg
    try:
        publish_engine_discovery(mqtt_client, runtime.mqtt)
        with use_leg(_first_leg_row_id(db_path)):
            participant_ids = [p.participant_id for p in list_participants(db_path)]
        retire_entities(mqtt_client, runtime.mqtt, participant_ids)
    except Exception:
        logger.exception("HA Discovery could not be published; everything else keeps running")


_LOGIN_PRUNE_INTERVAL_SECONDS = 24 * 3600


def _prune_login_data_daily(db_path: Path) -> None:
    """Delete old sessions and login attempts at start and then once a day (ADR-0023). Never the audit log."""
    from shareomat.database.auth import prune_login_data

    while not _SHUTDOWN.is_set():
        try:
            sessions, attempts = prune_login_data(db_path)
            if sessions or attempts:
                logger.info("Login data cleaned up: %d old session(s), %d old login attempt(s)", sessions, attempts)
        except Exception:
            logger.exception("Login data cleanup failed; it runs again tomorrow")
        if _SHUTDOWN.wait(_LOGIN_PRUNE_INTERVAL_SECONDS):
            return


def _start_login_cleanup(db_path: Path) -> None:
    threading.Thread(target=_prune_login_data_daily, args=(db_path,), name="shareomat-login-cleanup",
                     daemon=True).start()


_AUTO_BACKUP_CHECK_SECONDS = 60
AUTO_BACKUP_FAILED_WARNING = ("Die automatische Sicherung ist fehlgeschlagen. Der Grund steht unter Einstellungen → "
                              "Sicherung; sie versucht es in einer Stunde wieder.")


def _auto_backup_once(db_path: Path, runtime, *, now: datetime | None = None) -> bool:
    """Make the automatic backup if it is due (ADR-0026); True if one was attempted.

    Old automatic backups are deleted only after the new one is written and checked, never one made by hand.
    """
    from shareomat.backup_job import make_backup
    from shareomat.database.audit import log_event
    from shareomat.database.auto_backup import get_auto_backup, is_due, last_run, record_run
    from shareomat.database.backup import BackupError, backup_dir, prune_automatic_backups

    settings = get_auto_backup(db_path)
    if not is_due(settings, last_run(db_path), now or datetime.now(timezone.utc)):
        return False
    try:
        info = make_backup(db_path, runtime, automatic=True, now=now)
    except (BackupError, OSError) as exc:
        message = str(exc) or exc.__class__.__name__
        logger.error("Automatic backup failed: %s", message)
        record_run(db_path, False, message, at=now)
        log_event(db_path, "backup", "auto", "failed", message)
        get_web_state().add_warning(AUTO_BACKUP_FAILED_WARNING)
        return True
    deleted = prune_automatic_backups(backup_dir(runtime), settings.keep)
    log_event(db_path, "backup", info.name, "created", f"automatisch, {info.size} Bytes")
    for name in deleted:
        log_event(db_path, "backup", name, "deleted", f"automatische Sicherung über der Anzahl {settings.keep}")
    record_run(db_path, True, f"{info.name}" + (f", {len(deleted)} ältere gelöscht" if deleted else ""), at=now)
    get_web_state().discard_warning(AUTO_BACKUP_FAILED_WARNING)
    logger.info("Automatic backup written: %s (%d older deleted)", info.name, len(deleted))
    return True


def _auto_backup_daily(db_path: Path, runtime) -> None:
    """Check once a minute whether the automatic backup is due; switching it on or off works without restart."""
    while not _SHUTDOWN.wait(_AUTO_BACKUP_CHECK_SECONDS):
        try:
            _auto_backup_once(db_path, runtime)
        except Exception:
            logger.exception("Automatic backup check failed; it runs again in a minute")


def _start_auto_backup(db_path: Path, runtime, shutdown: _ShutdownSequence) -> None:
    thread = threading.Thread(target=_auto_backup_daily, args=(db_path, runtime), name="shareomat-auto-backup",
                              daemon=True)
    thread.start()
    # A backup that is running gets the rest of the drain time to finish (it never leaves a half file).
    shutdown.add("automatic backup", lambda: thread.join(timeout=_drain_seconds_left()))


_AUTOMATION_CHECK_SECONDS = 60


def _automation_loop(db_path: Path, runtime) -> None:
    """Look once a minute whether a switched-on step of the automation has something to do (ADR-0031)."""
    from shareomat.automation_job import run_all

    while not _SHUTDOWN.wait(_AUTOMATION_CHECK_SECONDS):
        try:
            run_all(db_path, runtime)
        except Exception:
            logger.exception("Automation check failed; it runs again in a minute")


def _start_automation(db_path: Path, runtime, shutdown: _ShutdownSequence) -> None:
    thread = threading.Thread(target=_automation_loop, args=(db_path, runtime), name="shareomat-automation", daemon=True)
    thread.start()
    # A step that is running gets the rest of the drain time (an e-mail is logged before and after).
    shutdown.add("automation", lambda: thread.join(timeout=_drain_seconds_left()))


def _start_day_table(db_path: Path) -> None:
    """Build the day table of the meter data in the background (ADR-0033): after every import and once a
    minute. Not joined at shutdown: an unfinished block is simply not written and is built again."""
    from shareomat.database.sdat_day_values import run_forever

    threading.Thread(target=run_forever, args=(db_path,), kwargs={"stop": _SHUTDOWN},
                     name="shareomat-day-table", daemon=True).start()


def _remove_old_exports(db_path: Path) -> None:
    """Data exports hold personal data and never outlive the program (ADR-0029)."""
    from shareomat.core.export.job import cleanup_exports
    try:
        removed = cleanup_exports(db_path)
        if removed:
            logger.info("Removed %d data export file(s) left over from before", removed)
    except OSError as exc:
        logger.error("Old data export files could not be removed: %s", exc)


def _prepare_login(db_path, runtime) -> None:
    """No account yet (or a reset was requested): write a fresh one-time setup code to the log."""
    from shareomat.database.auth import issue_setup_code, request_login_reset
    if runtime.web.reset_login:
        request_login_reset(db_path)
    issue_setup_code(db_path)


def _serve_degraded(message: str, *, port: int = 8099, shutdown: _ShutdownSequence) -> None:
    """Start the admin web server without a working runtime config, showing the fatal error.

    Even a broken technical configuration should not leave the operator
    staring at a crashed container with no way to see why — the web UI
    still starts and surfaces the error as a persistent warning banner.
    """
    logger.error("Startup failed; serving degraded web UI: %s", message)
    web_server = WebServer(port=port, bind=os.environ.get("SHAREOMAT_WEB_BIND", "").strip() or DEFAULT_WEB_BIND)
    web_server.start()
    shutdown.add("web server", lambda: web_server.stop(timeout=_drain_seconds_left()))

    state = get_web_state()
    state.update(status="error")
    state.add_warning(
        "Shareomat konnte nicht vollständig starten, weil die technische Konfiguration "
        "fehlerhaft oder unvollständig ist. Bitte die Add-on-Konfiguration bzw. "
        "leg_config.yaml prüfen und Shareomat neu starten."
    )
    _wait_for_shutdown()


def _serve_maintenance(runtime: RuntimeConfig, info, shutdown: _ShutdownSequence) -> None:
    """Maintenance mode (concept 15.4 step 7): only the web UI with the report; nothing else starts.

    The database is not touched: no Swisseldex import, no Emsomat clock, no MQTT, no billing.
    """
    logger.error("Maintenance mode: %s", info.title)
    if not runtime.web.enabled:
        logger.error("The web UI is off; see the report: %s", info.report_location or "-")
        return
    get_web_state().enter_maintenance(info)
    web_server = WebServer(port=runtime.web.port, bind=runtime.web.bind)
    web_server.start()
    shutdown.add("web server", lambda: web_server.stop(timeout=_drain_seconds_left()))
    get_web_state().update(status="error")
    _wait_for_shutdown()


def _run_requested_restore(db_path: Path) -> str | None:
    """A restore requested in the web UI (ADR-0025). Returns the warning for the web UI if it was refused."""
    from shareomat.database.backup import run_requested_restore

    try:
        result = run_requested_restore(db_path)
    except Exception:
        logger.exception("The requested restore failed unexpectedly")
        return ("Die angeforderte Wiederherstellung ist unerwartet fehlgeschlagen. Details stehen im Protokoll; "
                "Daten, die zur Seite gelegt wurden, liegen im Ordner vor-wiederherstellung-<Zeit>.")
    if result is None:
        return None
    if result["ok"]:
        logger.info("Restored backup %s (requested by %s): %s", result["backup"], result["requested_by"],
                    result["message"])
        return None
    logger.error("Requested restore of %s refused, nothing changed: %s", result["backup"], result["message"])
    return (f"Die angeforderte Wiederherstellung von {result['backup']} wurde abgebrochen, nichts geändert: "
            f"{result['message']}")


def _reference_warning(db_path: Path) -> str:
    """Cross-file reference check at startup (concept 12.4): every source of a released run in metering.db."""
    from shareomat.database.metering import missing_released_sources

    try:
        missing = missing_released_sources(db_path)
    except Exception:
        logger.exception("Reference check of metering.db failed")
        return "Die Prüfung der Messdaten (metering.db) ist fehlgeschlagen. Details stehen im Add-on-Log."
    if not missing:
        return ""
    logger.error("%d source file(s) of released billing runs are missing in metering.db", len(missing))
    return (f"{len(missing)} Quelldatei(en) freigegebener Abrechnungen fehlen in den Messdaten (metering.db). "
            "Die Sicherung zurückspielen oder die Originale aus der Rohdatenablage einlesen "
            "(python -m shareomat.import_sdat).")


def _open_database(db_path: Path):
    """init_db; on a failed migration or a foreign schema the maintenance info, else None."""
    from shareomat.web.maintenance import MaintenanceInfo, maintenance_info_from_report

    try:
        init_db(db_path)
    except MigrationFailed as exc:
        return maintenance_info_from_report(read_report(exc.report_path), str(exc.report_path))
    except (SchemaTooOldError, SchemaTooNewError) as exc:
        logger.error("%s", exc)
        return MaintenanceInfo(
            title="Wartungsmodus: Datenbank passt nicht zu dieser Version",
            message=("Diese Datenbank stammt von einer zu alten Shareomat-Version (zuerst 0.6.35 installieren und "
                     "einmal starten) oder von einer neueren Version (diese wieder installieren). Die Daten sind "
                     "unverändert." if isinstance(exc, SchemaTooOldError) else
                     "Diese Datenbank stammt von einer neueren Shareomat-Version; diese wieder installieren. "
                     "Die Daten sind unverändert."))
    return None


def _start_and_serve(shutdown: _ShutdownSequence) -> None:
    """Start the components one by one. Each is registered for the shutdown as soon as it runs."""
    if not _RUNTIME_CONFIG_PATH.exists():
        _serve_degraded(f"Config file not found: {_RUNTIME_CONFIG_PATH}", shutdown=shutdown)
        return

    try:
        runtime = load_runtime_config(_RUNTIME_CONFIG_PATH)
    except Exception as exc:
        _serve_degraded(str(exc), shutdown=shutdown)
        return

    runtime.paths.state.mkdir(parents=True, exist_ok=True)
    # Secrets from the secrets file or the environment win over the web UI store (ADR-0012 pt. 10).
    register_fixed_secrets({
        ENTSOE_API_TOKEN: (runtime.entsoe.api_token, runtime.secret_sources.get(ENTSOE_API_TOKEN, "")),
        # Passwords of the connections the options/configuration file set; the web UI shows their origin.
        **{f"{section}.password": (getattr(runtime, section).password, runtime.secret_sources.get(f"{section}.password", ""))
           for section in ("smtp", "swisseldex", "mqtt") if section in runtime.provided_sections},
    })

    db_path = resolve_db_path()
    restore_warning = _run_requested_restore(db_path)       # before anything opens the database (15.3)
    maintenance = _open_database(db_path)
    if maintenance is not None:
        _serve_maintenance(runtime, maintenance, shutdown)
        return
    try:
        moved = move_database_secrets(db_path)
        if moved:
            logger.info("Secrets moved out of the database into the secret store: %s", ", ".join(moved))
    except Exception:
        logger.exception("Secrets in the database could not be moved; they stay where they are")
    try:
        if import_legacy_yaml_if_empty(db_path, _RUNTIME_CONFIG_PATH):
            logger.info("Legacy configuration imported into %s", db_path)
    except Exception as exc:
        logger.error("Legacy YAML import failed (continuing with an empty database): %s", exc)
    if _SHUTDOWN.is_set():
        return

    reference_warning = _reference_warning(db_path)
    # Connections set up in the web UI, where the add-on options / configuration file leave them open (P7).
    from shareomat.database.connection_settings import effective_runtime
    runtime = effective_runtime(db_path, runtime)

    mqtt_client = setup_mqtt(runtime.mqtt)
    if mqtt_client is not None:
        shutdown.add("MQTT", lambda: shutdown_mqtt(mqtt_client))
    startup_warnings: list[str] = [w for w in (restore_warning, reference_warning) if w]
    if runtime.mqtt.enabled and mqtt_client is None:
        startup_warnings.append(
            "MQTT is enabled but Shareomat could not connect to the broker. "
            f"Check mqtt_host '{runtime.mqtt.broker}', port {runtime.mqtt.port}, "
            "credentials, and whether the broker is running."
        )
    if _SHUTDOWN.is_set():
        return

    live_service = _setup_live(db_path, runtime, mqtt_client)
    if live_service is None:
        startup_warnings.append("Live-Energie ist nicht verfügbar. Details stehen im Add-on-Log. Verwaltung und Abrechnung laufen weiter.")
    else:
        shutdown.add("live layer", live_service.stop)
    if _SHUTDOWN.is_set():
        return

    sparkplug_host, sparkplug_relay, wan_uplink, wan_downlink = _setup_sparkplug(runtime, live_service)
    sparkplug_components = tuple(c for c in (sparkplug_host, wan_uplink, wan_downlink, sparkplug_relay) if c is not None)
    if sparkplug_components:
        shutdown.add("coordinator and Sparkplug", lambda: _stop_sparkplug(sparkplug_components))
    _log_automatic_functions(runtime, db_path, sparkplug_host)
    if sparkplug_host is not None:
        _start_coordinator_clock(runtime, db_path, sparkplug_host)
    if _SHUTDOWN.is_set():
        return

    web_server = None
    if runtime.web.enabled:
        web_server = WebServer(port=runtime.web.port, bind=runtime.web.bind)
        web_server.start()
        shutdown.add("web server", lambda: web_server.stop(timeout=_drain_seconds_left()))
        state = get_web_state()
        state.register_db(db_path)
        state.register_runtime(runtime)
        state.register_live_service(live_service)
        _prepare_login(db_path, runtime)
        _start_login_cleanup(db_path)
        _remove_old_exports(db_path)
        if sparkplug_host is not None:
            state.register_emsomat_online(lambda: sparkplug_host.emsomat_online)
        for warning in startup_warnings:
            state.add_warning(warning)
    if _SHUTDOWN.is_set():
        return

    swisseldex = _setup_swisseldex(runtime, db_path)
    if swisseldex is not None:
        get_web_state().register_swisseldex(swisseldex)
        shutdown.add("Swisseldex receiver", lambda: swisseldex.stop(timeout=min(5.0, _drain_seconds_left())))
    for leg_row_id, receiver in _setup_further_swisseldex(runtime, db_path).items():
        get_web_state().register_swisseldex(receiver, leg_row_id)
        shutdown.add(f"Swisseldex receiver of LEG {leg_row_id}",
                     lambda receiver=receiver: receiver.stop(timeout=min(5.0, _drain_seconds_left())))
    if _SHUTDOWN.is_set():
        return

    _start_day_table(db_path)
    _start_auto_backup(db_path, runtime, shutdown)
    _start_automation(db_path, runtime, shutdown)
    _check_configuration(runtime, db_path)
    get_web_state().update(status="ok")
    if mqtt_client is not None:
        # "ok" as soon as Shareomat runs, also after a reconnect (P2a).
        from shareomat.ha.mqtt_runtime import mark_running
        mark_running(mqtt_client, runtime.mqtt)
        _publish_ha_discovery(mqtt_client, runtime, db_path)

    parts = (("web UI", web_server), ("Swisseldex receiver", get_web_state().swisseldex_receivers() or None),
             ("Sparkplug", sparkplug_host),
             ("live layer", live_service), ("MQTT", mqtt_client))
    running = [name for name, part in parts if part is not None]
    if not running:
        logger.warning("Nothing to run: web UI, Swisseldex, Sparkplug, live layer and MQTT are all off - exiting")
        return
    logger.info("Shareomat running: %s", ", ".join(running))
    _wait_for_shutdown()


def main() -> None:
    """Start the Shareomat application and always leave through the same shutdown."""
    setup_logging()
    logger.info("shareomat starting up")
    _install_signal_handlers()
    shutdown = _ShutdownSequence()
    try:
        _start_and_serve(shutdown)
    except KeyboardInterrupt:
        logger.info("Start interrupted")
    finally:
        shutdown.run()


if __name__ == "__main__":
    main()
