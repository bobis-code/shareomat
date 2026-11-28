"""With the frozen 0.6.35 code (worktree on sys.path): reference results of the synthetic schema-18 fixture.

Eligibility per local day 2026-01-01..2027-12-31 and the billing preview of every month 2026-03..2026-11
plus the two-month period 2026-04..05, as JSON. The schema-19 code must reproduce them after migration.
"""
import gzip
import json
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

WT, REPO, WORK = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, str(WT))

from shareomat.config import PathConfig, RuntimeConfig  # noqa: E402
from shareomat.database import billing  # noqa: E402
from shareomat.database.billing_eligibility import EligibilityResolver  # noqa: E402
from shareomat.database.config_builder import IncompleteConfigError  # noqa: E402
from shareomat.database.sqlite import _SCHEMA_VERSION, init_db  # noqa: E402

assert _SCHEMA_VERSION == 18 and Path(billing.__file__).resolve().is_relative_to(WT.resolve())

shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True)
db = WORK / "shareomat.db"
with gzip.open(REPO / "tests/fixtures/schema18_synthetic/shareomat-schema18.db.gz", "rb") as a, db.open("wb") as b:
    shutil.copyfileobj(a, b)
init_db(db)
import sqlite3  # noqa: E402
conn = sqlite3.connect(db)
conn.execute("UPDATE memberships SET review_note = ''")   # as the released-runs test does (set after the releases)
conn.commit()
conn.close()
for n in ("inbox", "archive", "reports", "state"):
    (WORK / n).mkdir()
runtime = RuntimeConfig(paths=PathConfig(**{n: WORK / n for n in ("inbox", "archive", "reports", "state")}))

resolver = EligibilityResolver(db)
eligibility = {}
day = date(2026, 1, 1)
while day <= date(2027, 12, 31):
    e = resolver.for_day(day)
    eligibility[day.isoformat()] = {"meters": dict(sorted(e.meters.items())),
                                    "unconfirmed": sorted(e.unconfirmed_participants)}
    day += timedelta(days=1)

periods = [(date(2026, m, 1), (date(2026, m + 1, 1) - timedelta(days=1))) for m in range(3, 12)]
periods.append((date(2026, 4, 1), date(2026, 5, 31)))
previews = {}
for start, end in periods:
    key = f"{start.isoformat()}..{end.isoformat()}"
    try:
        p = billing.compute_billing_preview(db, runtime, start, end, persist_readings=False)
    except IncompleteConfigError as exc:
        previews[key] = {"incomplete": str(exc)}
        continue
    previews[key] = {
        "lines": [[i.participant_id, str(i.local_received_kwh), str(i.local_amount_chf), str(i.grid_import_kwh),
                   str(i.local_supplied_kwh), str(i.grid_export_kwh), str(i.producer_credit_chf), str(i.charge_chf),
                   str(i.credit_chf), str(i.net_amount_chf)] for i in p.line_items],
        "money": [str(p.money.consumers), str(p.money.producers), str(p.money.admin_fee), str(p.money.rounding)],
        "hard": p.availability.hard_issues,
        "soft": [i for i in p.availability.blocking_issues if i not in p.availability.hard_issues],
        "sources": sorted(s.sha256 for s in p.availability.sources),
        "tariff_name": p.tariff_name,
    }

out = REPO / "tests/fixtures/schema18_synthetic/reference_0635.json.gz"
payload = json.dumps({"eligibility": eligibility, "previews": previews}, ensure_ascii=False, sort_keys=True, indent=0)
with gzip.GzipFile(out, "wb", mtime=0) as f:
    f.write(payload.encode("utf-8"))
print("written", out.stat().st_size, "previews", {k: ("incomplete" in v) for k, v in previews.items()})
