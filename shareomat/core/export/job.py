# -*- coding: utf-8 -*-
"""
File: shareomat/core/export/job.py

Purpose:
    The data export as a background job (ADR-0029): one ZIP per export with
    a file per kind and manifest.json, its progress, and its removal.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * The ZIP holds personal data. It lies in a private folder next to the
      database (not below /config or /share), only the user who requested it
      can fetch it, and it is deleted after an hour, on request and at every
      start of Shareomat.
    * Rows are streamed into the ZIP; nothing half-written is ever offered.
    * One export runs at a time per installation.
    * A free period is refused when new metering data arrive while it runs.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import secrets
import threading
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shareomat.core.export.data import (
    KIND_DAYS,
    KIND_QUARTERS,
    ExportRequest,
    batches,
    build_plan,
    quarter_meter_count,
    validate_request,
)
from shareomat.core.export.writers import ExportError, write_table
from shareomat.database.audit import log_event
from shareomat.database.community import get_community, get_community_key
from shareomat.leg_context import use_leg
from shareomat.security.context import Principal, set_principal
from shareomat.version import installed_version

logger = logging.getLogger(__name__)

EXPORT_FORMAT = "shareomat-export"
EXPORT_DIRNAME = "exports"
KEEP = timedelta(hours=1)

STATE_RUNNING = "running"
STATE_DONE = "done"
STATE_FAILED = "failed"

_FILE = re.compile(r"^shareomat-export-[A-Za-z0-9_-]{20,64}\.zip(\.part)?$")
_MARK = {"released": "", "cancelled": "storniert_"}


@dataclass
class ExportJob:
    id: str
    user_id: int
    leg_row_id: int
    description: str
    download_name: str
    path: Path
    created_at: datetime
    state: str = STATE_RUNNING
    message: str = ""
    size: int = 0
    steps_done: int = 0
    steps_total: int = 0

    @property
    def percent(self) -> int:
        return min(99, 100 * self.steps_done // self.steps_total) if self.steps_total else 0


@dataclass
class _Registry:
    jobs: dict[str, ExportJob] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


_registry = _Registry()


# ── Private helpers ──────────────────────────────────────────────────────────


class _Hashing(io.RawIOBase):
    """Counts and hashes what is written through to the ZIP entry."""

    def __init__(self, target) -> None:
        super().__init__()
        self._target = target
        self.digest = hashlib.sha256()
        self.size = 0

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        data = bytes(data)
        self.digest.update(data)
        self.size += len(data)
        self._target.write(data)
        return len(data)


def _folder(db_path: Path) -> Path:
    folder = Path(db_path).parent / EXPORT_DIRNAME
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink():
        raise ExportError("Der Exportordner ist eine Verknüpfung; kein Export.")
    return folder


def _remove(path: Path) -> None:
    for candidate in (path, path.with_name(path.name + ".part")):
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            logger.warning("Export file %s could not be deleted yet", candidate.name)


def _drop_expired(now: datetime) -> None:
    with _registry.lock:
        expired = [j for j in _registry.jobs.values() if j.state != STATE_RUNNING and now - j.created_at >= KEEP]
        for job in expired:
            del _registry.jobs[job.id]
    for job in expired:
        _remove(job.path)


def _revision(db_path: Path) -> tuple[str, int]:
    from shareomat.database.sdat_store import leg_metering_revision
    return leg_metering_revision(db_path)


def _manifest(db_path: Path, request: ExportRequest, plan, revision: tuple[str, int], files: list[dict]) -> str:
    community = get_community(db_path)
    return json.dumps({
        "format": EXPORT_FORMAT, "format_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
        "program_version": installed_version(),
        "leg": {"key": get_community_key(db_path), "name": community.name if community else "",
                "community_id": community.community_id if community else ""},
        "period": {"start": plan.start.isoformat(), "end": plan.end.isoformat(), "time_zone": "Europe/Zurich"},
        "status": plan.status, "source": plan.source,
        "selection": {"kinds": list(request.kinds), "file_format": request.fmt,
                      "participants": sorted(request.participants) if request.participants is not None else "all",
                      "metering_points": sorted(request.meters) if request.meters is not None else "all"},
        "data_state": {"community_id": revision[0], "metering_revision": revision[1]},
        "open_issues": plan.notes, "files": files,
    }, ensure_ascii=False, indent=2)


def _write_zip(db_path: Path, runtime, request: ExportRequest, job: ExportJob) -> None:
    def progress() -> None:
        job.steps_done += 1

    before = _revision(db_path)
    plan = build_plan(db_path, runtime, request, progress)
    part = job.path.with_name(job.path.name + ".part")
    files = []
    descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(descriptor, "wb") as raw, zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED,
                                                             allowZip64=True) as archive:
        mark = _MARK.get(plan.status, "nicht-freigegeben_")
        for table in plan.tables:
            name = f"{mark}{table.name}.{request.fmt}"
            with archive.open(name, "w", force_zip64=True) as entry:
                stream = _Hashing(entry)
                rows = write_table(stream, request.fmt, table.columns, table.rows, table.title)
            files.append({"path": name, "rows": rows, "size": stream.size, "sha256": stream.digest.hexdigest()})
        after = _revision(db_path)
        if request.run_id is None and after != before:
            raise ExportError("Während des Exports kamen neue Messdaten an. Bitte erneut exportieren.")
        archive.writestr("manifest.json", _manifest(db_path, request, plan, after, files))
    os.replace(part, job.path)
    job.size = job.path.stat().st_size


def _run(db_path: Path, runtime, request: ExportRequest, job: ExportJob, principal: Principal | None) -> None:
    set_principal(principal)                 # the audit log names who asked for it
    done = False
    try:
        with use_leg(job.leg_row_id):
            try:
                _write_zip(db_path, runtime, request, job)
                # The audit entry comes first: an export without one is never offered.
                log_event(db_path, "export", job.id[:8], "created", f"{job.description}; {job.size} Bytes")
                done = True
            except ExportError as exc:
                job.message = str(exc)
            except OSError as exc:
                logger.error("Data export failed: %s", exc)
                job.message = f"Die Datei liess sich nicht schreiben ({exc.strerror or 'Speicherproblem'})."
            except Exception:
                logger.exception("Data export failed")
                job.message = "Unerwarteter Fehler; Details stehen im Protokoll."
            if not done:
                _remove(job.path)
                try:
                    log_event(db_path, "export", job.id[:8], "failed", job.message[:300])
                except Exception:
                    logger.exception("The failed export could not be recorded")
    finally:
        set_principal(None)
        job.state = STATE_DONE if done else STATE_FAILED
    if done:
        timer = threading.Timer(KEEP.total_seconds() + 1, lambda: _drop_expired(datetime.now(timezone.utc)))
        timer.daemon = True
        timer.start()


# ── Public functions ─────────────────────────────────────────────────────────


def start_export(db_path: Path, runtime, request: ExportRequest, *, principal: Principal, leg_row_id: int,
                 description: str) -> ExportJob:
    """Start one export of the LEG in its own thread. Raises ExportError if it makes no sense or one is running."""
    validate_request(request)
    now = datetime.now(timezone.utc)
    _drop_expired(now)
    folder = _folder(db_path)
    job_id = secrets.token_urlsafe(24)
    key = get_community_key(db_path) or "leg"
    job = ExportJob(
        id=job_id, user_id=principal.user_id, leg_row_id=leg_row_id, description=description,
        download_name=f"shareomat-export-{key}-{request.start.isoformat()}_{request.end.isoformat()}-"
                      f"{now.strftime('%Y%m%dT%H%M%SZ')}.zip",
        path=folder / f"shareomat-export-{job_id}.zip", created_at=now)
    passes = (KIND_QUARTERS in request.kinds) + (KIND_DAYS in request.kinds and request.run_id is None)
    job.steps_total = passes * batches(quarter_meter_count(db_path, request), request.start, request.end)
    with _registry.lock:
        if any(j.state == STATE_RUNNING for j in _registry.jobs.values()):
            raise ExportError("Es läuft schon ein Export. Bitte warten, bis er fertig ist.")
        # One file per user and LEG: a new export replaces the previous one.
        replaced = [j for j in _registry.jobs.values() if j.user_id == job.user_id and j.leg_row_id == leg_row_id]
        for old in replaced:
            del _registry.jobs[old.id]
        _registry.jobs[job.id] = job
    for old in replaced:
        _remove(old.path)
    threading.Thread(target=_run, args=(db_path, runtime, request, job, principal), name="shareomat-export",
                     daemon=True).start()
    return job


def current_job(user_id: int, leg_row_id: int) -> ExportJob | None:
    """The user's own export of this LEG, if there is one."""
    _drop_expired(datetime.now(timezone.utc))
    with _registry.lock:
        return next((j for j in _registry.jobs.values() if j.user_id == user_id and j.leg_row_id == leg_row_id), None)


def find_job(job_id: str, *, user_id: int, leg_row_id: int) -> ExportJob | None:
    """The job `job_id`, only for the user and LEG it was made for."""
    job = current_job(user_id, leg_row_id)
    return job if job is not None and secrets.compare_digest(job.id.encode(), str(job_id).encode()) else None


def delete_job(job: ExportJob) -> None:
    """Forget a finished job and delete its file."""
    if job.state == STATE_RUNNING:
        raise ExportError("Der Export läuft noch.")
    with _registry.lock:
        _registry.jobs.pop(job.id, None)
    _remove(job.path)


def cleanup_exports(db_path: Path) -> int:
    """At the start: delete export files left over from before; returns how many. Only generated names."""
    folder = Path(db_path).parent / EXPORT_DIRNAME
    if not folder.is_dir() or folder.is_symlink():
        return 0
    removed = 0
    for path in folder.iterdir():
        if _FILE.match(path.name) and path.is_file() and not path.is_symlink():
            path.unlink(missing_ok=True)
            removed += 1
    return removed
