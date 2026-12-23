#!/usr/bin/env python3
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = REPO_ROOT / "data" / "jobs_pipeline.db"
now_utc = datetime.now(timezone.utc).isoformat()

conn = sqlite3.connect(str(DB_PATH), timeout=5.0)
discovered = conn.execute(
    "SELECT COUNT(*) FROM jobs WHERE status = 'DISCOVERED' OR (status = 'CLAIMED' AND lease_expires_at < ?)",
    (now_utc,),
).fetchone()[0]
selected = conn.execute("SELECT COUNT(*) FROM jobs WHERE status = 'SELECTED'").fetchone()[0]
conn.close()

if discovered == 0 and selected == 0:
    print("NO_WORK")
else:
    print(json.dumps({"status": "HAS_WORK", "discovered": discovered, "selected": selected}))
