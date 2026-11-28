# -*- coding: utf-8 -*-
"""
File: shareomat/web/maintenance.py

Purpose:
    The page Shareomat shows in maintenance mode: the database could not be
    migrated (or comes from another version), so nothing else runs and every
    address answers with this page and the check report.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    Rendered without templates and without the database (it is exactly the
    database that is not usable). The report holds no personal data
    (shareomat.database.migration19.report), so it can be shown without a
    login; the page offers no action.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field

_SEVERITY = {"hard": "Abbruch", "soft": "Hinweis", "info": "Info"}


@dataclass(frozen=True)
class MaintenanceInfo:
    title: str
    message: str
    findings: list = field(default_factory=list)   # dicts of a migration report
    report_location: str = ""


def maintenance_info_from_report(report: dict, report_location: str) -> MaintenanceInfo:
    """What the page shows for a failed migration (report = report.json as dict)."""
    return MaintenanceInfo(
        title=f"Wartungsmodus: Umstellung auf Schema {report.get('to_version', '')} nicht abgeschlossen",
        message=("Shareomat hat die Datenbank geprüft und eine Abweichung gefunden. Es wurde nichts umgestellt, "
                 "die bisherigen Daten sind unverändert. Rückweg: die vorherige Shareomat-Version installieren "
                 "oder die Sicherung zurückspielen (python -m shareomat.restore)."),
        findings=[f for f in report.get("findings", []) if f.get("severity") in ("hard", "soft")],
        report_location=report_location,
    )


def render_maintenance(info: MaintenanceInfo) -> str:
    rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(_SEVERITY.get(f.get("severity", ""), "")), html.escape(str(f.get("code", ""))),
            html.escape(str(f.get("table", ""))), html.escape(str(f.get("count", ""))),
            html.escape(str(f.get("message", ""))))
        for f in info.findings)
    table = (f"<table><tr><th>Art</th><th>Code</th><th>Tabelle</th><th>Anzahl</th><th>Beschreibung</th></tr>{rows}"
             "</table>") if rows else ""
    location = (f"<p>Vollständiger Prüfbericht (ohne Personendaten): <code>{html.escape(info.report_location)}"
                "</code></p>") if info.report_location else ""
    return f"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8"><title>Shareomat – Wartungsmodus</title>
<style>body{{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}}
table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:.3rem .5rem;text-align:left}}</style></head>
<body><h1>{html.escape(info.title)}</h1><p>{html.escape(info.message)}</p>{table}{location}</body></html>
"""
