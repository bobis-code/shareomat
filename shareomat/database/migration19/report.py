# -*- coding: utf-8 -*-
"""
File: shareomat/database/migration19/report.py

Purpose:
    Findings and the check report of the schema-19 migration, written as
    JSON and HTML next to the database (migration/).

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    The report holds no personal data (concept 15.4): counts, table and
    column names, internal row ids and finding codes only, never a value
    from a row. Messages are German because the operator reads them in the
    web UI (maintenance mode).
"""

from __future__ import annotations

import html
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

HARD = "hard"   # migration stops, nothing is switched
SOFT = "soft"   # migrated; the operator should know
INFO = "info"   # expected, documented change

_MAX_IDS = 50

_SEVERITY_TEXT = {HARD: "Abbruch", SOFT: "Hinweis", INFO: "Info"}


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    message: str
    table: str = ""
    ids: tuple = ()
    count: int = 0


def finding(code: str, severity: str, message: str, *, table: str = "", ids=(), count: int | None = None) -> Finding:
    """A finding with at most 50 internal ids; count defaults to the number of ids."""
    ids = tuple(ids)
    return Finding(code=code, severity=severity, message=message, table=table,
                   ids=ids[:_MAX_IDS], count=len(ids) if count is None else count)


@dataclass
class MigrationReport:
    started_at: str
    from_version: int
    to_version: int
    result: str = "running"            # ok | failed
    finished_at: str = ""
    backup_file: str = ""              # file name only
    counts: dict = field(default_factory=dict)   # table -> {"old": n, "new": n}
    findings: list = field(default_factory=list)

    @property
    def hard(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == HARD]

    def as_dict(self) -> dict:
        data = asdict(self)
        data["findings"] = [asdict(f) for f in self.findings]
        return data


def _html(report: MigrationReport) -> str:
    rows = []
    for f in report.findings:
        ids = ", ".join(str(i) for i in f.ids)
        rows.append(
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                html.escape(_SEVERITY_TEXT.get(f.severity, f.severity)), html.escape(f.code), html.escape(f.table),
                f.count, html.escape(f.message), html.escape(ids)))
    counts = "".join(
        f"<tr><td>{html.escape(t)}</td><td>{c.get('old', '')}</td><td>{c.get('new', '')}</td></tr>"
        for t, c in sorted(report.counts.items()))
    result = "erfolgreich" if report.result == "ok" else "abgebrochen, nichts umgestellt"
    return f"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8"><title>Prüfbericht Migration Schema {report.to_version}</title></head>
<body>
<h1>Prüfbericht Migration Schema {report.from_version} → {report.to_version}</h1>
<p>Ergebnis: <strong>{result}</strong>. Beginn {html.escape(report.started_at)}, Ende {html.escape(report.finished_at)}.
Sicherung vor der Migration: {html.escape(report.backup_file or '–')}.</p>
<p>Der Bericht enthält keine Personendaten: nur Anzahlen, Tabellen, interne Nummern und Befundcodes.</p>
<h2>Befunde</h2>
<table border="1" cellpadding="4"><tr><th>Art</th><th>Code</th><th>Tabelle</th><th>Anzahl</th><th>Beschreibung</th><th>Interne Nummern</th></tr>
{''.join(rows) or '<tr><td colspan="6">keine</td></tr>'}
</table>
<h2>Zeilen je Tabelle</h2>
<table border="1" cellpadding="4"><tr><th>Tabelle</th><th>alt</th><th>neu</th></tr>{counts}</table>
</body></html>
"""


def write_report(report: MigrationReport, directory: Path) -> Path:
    """Write report.json and report.html into `directory`; returns the JSON path."""
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "report.json"
    json_path.write_text(json.dumps(report.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / "report.html").write_text(_html(report), encoding="utf-8")
    return json_path


def read_report(json_path: Path) -> dict:
    return json.loads(json_path.read_text(encoding="utf-8"))
