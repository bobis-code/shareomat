"""How v18_clean.db.gz was made (28.11.2026), kept for the record.

Run with a checkout of 0.6.35 (b600803): it migrates the 0.6.12 reference v17_clean.db.gz (schema 17)
to schema 18 with that code and freezes it. v17_clean.db.gz itself was removed afterwards; it is in
the history before the schema-19 commit.
Usage: python make_v18_with_0635.py <checkout of b600803> <repo> <work folder>
"""
import gzip
import shutil
import sys
from datetime import date
from pathlib import Path

WT = Path(sys.argv[1])
REPO = Path(sys.argv[2])
OUT = Path(sys.argv[3])
sys.path.insert(0, str(WT))

import shareomat.database.membership_migration as migration  # noqa: E402
from shareomat.database.sqlite import init_db  # noqa: E402

assert Path(migration.__file__).resolve().is_relative_to(WT.resolve()), migration.__file__
migration._today = lambda: date(2026, 11, 16)          # as the test fixture did

src = REPO / "tests" / "fixtures" / "membership_migration" / "v17_clean.db.gz"
OUT.mkdir(parents=True, exist_ok=True)
db = OUT / "shareomat.db"
with gzip.open(src, "rb") as a, db.open("wb") as b:
    shutil.copyfileobj(a, b)
init_db(db)
import sqlite3  # noqa: E402
conn = sqlite3.connect(db)
conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
conn.execute("VACUUM")
print(conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone())
conn.close()
target = REPO / "tests" / "fixtures" / "membership_migration" / "v18_clean.db.gz"
with db.open("rb") as a, gzip.GzipFile(target, "wb", mtime=0) as b:
    shutil.copyfileobj(a, b)
print("written", target.name, target.stat().st_size)
