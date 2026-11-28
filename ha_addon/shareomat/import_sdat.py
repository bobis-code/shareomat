# -*- coding: utf-8 -*-
"""
File: shareomat/import_sdat.py

Purpose:
    Command line to import SDAT-CH files from a folder (B22), e.g. the
    originals from the raw backup (ADR-0010) after a restore:
    python -m shareomat.import_sdat <folder> [--db PATH]

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The same checks and the same import as the Swisseldex receiver
    (shareomat.core.collector.sdat_import.import_pending): files of another
    LEG or receiver are recorded as rejected, an imported file is never
    imported twice. The files are only read, never moved or changed.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from shareomat.core.collector.sdat_import import import_pending
from shareomat.database.sqlite import init_db, resolve_db_path

ORIGIN_FOLDER = "folder"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sdat_files(folder: Path) -> list[Path]:
    """Regular *.xml files below `folder` (links are not followed), in name order."""
    return sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink() and p.suffix.lower() == ".xml")


def import_folder(db_path: Path, folder: Path) -> tuple[int, int, int]:
    """(imported, already there, rejected) for the SDAT files below `folder`."""
    files = [(path, _sha256(path), path.name) for path in sdat_files(folder)]
    outcomes = import_pending(db_path, files, origin=ORIGIN_FOLDER)
    imported = sum(1 for o in outcomes if o.imported and not o.skipped)
    rejected = sum(1 for o in outcomes if not o.imported)
    return imported, len(files) - imported - rejected, rejected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m shareomat.import_sdat",
        description="SDAT-Dateien des Netzbetreibers aus einem Ordner einlesen (zum Beispiel aus der "
                    "Rohdatenablage). Die Dateien werden nur gelesen.",
    )
    parser.add_argument("folder", type=Path, help="Ordner mit den SDAT-Dateien (*.xml, auch in Unterordnern)")
    parser.add_argument("--db", type=Path, default=None,
                        help="Pfad der Datenbank (Standard: SHAREOMAT_DB_PATH bzw. data/shareomat.db)")
    args = parser.parse_args(argv)
    if not args.folder.is_dir():
        print(f"Ordner nicht gefunden: {args.folder}", file=sys.stderr)
        return 1
    db_path = args.db or resolve_db_path()
    init_db(db_path)
    imported, present, rejected = import_folder(db_path, args.folder)
    print(f"Eingelesen: {imported}, schon vorhanden: {present}, abgewiesen: {rejected} "
          "(Grund je Datei unter «Externe Daten»).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
