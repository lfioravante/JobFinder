import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

KEEP_QUERY_PARAMS = {"jk", "vjk", "currentJobId", "gh_jid"}


def open_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def immediate_tx(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield conn
        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def clean_url(url: str) -> str:
    parsed = urlparse(url)
    kept = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k in KEEP_QUERY_PARAMS
    ]
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", urlencode(kept), ""))


def compute_dedup_hash(company: str, title: str, location: str) -> str:
    loc_bucket = normalize_text(location).split(",")[0]
    raw = f"{normalize_text(company)}|{normalize_text(title)}|{loc_bucket}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get_existing_external_ids(db_path: str, source: str) -> set[str]:
    conn = open_db(db_path)
    try:
        rows = conn.execute(
            "SELECT external_job_id FROM jobs WHERE source = ?",
            (source,),
        ).fetchall()
        return {str(r["external_job_id"]) for r in rows}
    finally:
        conn.close()


def upsert_job(db_path: str, job: dict) -> bool:
    dedup = compute_dedup_hash(job["company"], job["title"], job.get("location", ""))
    canonical = clean_url(job["url"])
    conn = open_db(db_path)
    try:
        with immediate_tx(conn):
            exists = conn.execute(
                "SELECT 1 FROM jobs WHERE dedup_hash = ? OR (source = ? AND external_job_id = ?)",
                (dedup, job["source"], str(job["external_job_id"])),
            ).fetchone()
            if exists:
                return False
            conn.execute(
                """
                INSERT INTO jobs (
                    source, external_job_id, dedup_hash, canonical_apply_url,
                    company, title, location, description, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'DISCOVERED')
                """,
                (
                    job["source"],
                    str(job["external_job_id"]),
                    dedup,
                    canonical,
                    job["company"],
                    job["title"],
                    job.get("location", ""),
                    job.get("description", ""),
                ),
            )
            return True
    finally:
        conn.close()


def claim_discovered_batch(db_path: str, limit: int, worker_id: str) -> list[dict]:
    now_utc = datetime.now(timezone.utc)
    lease_until = (now_utc + timedelta(minutes=15)).isoformat()
    conn = open_db(db_path)
    try:
        with immediate_tx(conn):
            rows = conn.execute(
                """
                SELECT id, source, company, title, location, canonical_apply_url, description
                FROM jobs
                WHERE status = 'DISCOVERED'
                   OR (status = 'CLAIMED' AND lease_expires_at < ?)
                ORDER BY discovered_at DESC
                LIMIT ?
                """,
                (now_utc.isoformat(), limit),
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    f"""
                    UPDATE jobs
                    SET status = 'CLAIMED', claimed_by = ?, lease_expires_at = ?
                    WHERE id IN ({placeholders})
                    """,
                    [worker_id, lease_until, *ids],
                )
            return [dict(r) for r in rows]
    finally:
        conn.close()


def save_triage_results(db_path: str, results: list[dict], min_score: int) -> None:
    conn = open_db(db_path)
    try:
        with immediate_tx(conn):
            for item in results:
                score = int(item.get("match_score", 0))
                selected = bool(item.get("selected", False)) and score >= min_score
                new_status = "SELECTED" if selected else "FILTERED_OUT"
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, match_score = ?, match_reason = ?, lease_expires_at = NULL
                    WHERE id = ?
                    """,
                    (new_status, score, item.get("match_reason", ""), int(item["job_id"])),
                )
    finally:
        conn.close()


def fetch_pending_notification(db_path: str, limit: int) -> list[dict]:
    conn = open_db(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, source, company, title, location, canonical_apply_url, match_score, match_reason
            FROM jobs
            WHERE status = 'SELECTED'
            ORDER BY match_score DESC, discovered_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark_notified(db_path: str, job_ids: list[int]) -> None:
    if not job_ids:
        return
    now_utc = datetime.now(timezone.utc).isoformat()
    conn = open_db(db_path)
    try:
        with immediate_tx(conn):
            placeholders = ",".join("?" for _ in job_ids)
            conn.execute(
                f"UPDATE jobs SET status = 'NOTIFIED', notified_at = ? WHERE id IN ({placeholders})",
                [now_utc, *job_ids],
            )
    finally:
        conn.close()


def set_circuit_state(db_path: str, platform: str, state: str, reason: str) -> None:
    now_utc = datetime.now(timezone.utc).isoformat()
    conn = open_db(db_path)
    try:
        with immediate_tx(conn):
            conn.execute(
                """
                UPDATE platform_control
                SET circuit_state = ?, opened_at = ?, reason = ?
                WHERE platform = ?
                """,
                (state, now_utc, reason, platform),
            )
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_claim = sub.add_parser("claim-batch")
    p_claim.add_argument("--db", required=True)
    p_claim.add_argument("--limit", type=int, default=18)
    p_claim.add_argument("--worker", default="orchestrator")

    p_save = sub.add_parser("save-triage")
    p_save.add_argument("--db", required=True)
    p_save.add_argument("--min-score", type=int, default=75)
    p_save.add_argument("--json-file", required=True)

    p_pending = sub.add_parser("get-selected")
    p_pending.add_argument("--db", required=True)
    p_pending.add_argument("--limit", type=int, default=15)

    p_notify = sub.add_parser("mark-notified")
    p_notify.add_argument("--db", required=True)
    p_notify.add_argument("--ids", required=True, help="IDs separados por vírgula")

    args = parser.parse_args()
    if args.cmd == "claim-batch":
        print(json.dumps(claim_discovered_batch(args.db, args.limit, args.worker), ensure_ascii=False))
    elif args.cmd == "save-triage":
        with open(args.json_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        save_triage_results(args.db, data, args.min_score)
        print(json.dumps({"updated": len(data)}))
    elif args.cmd == "get-selected":
        print(json.dumps(fetch_pending_notification(args.db, args.limit), ensure_ascii=False))
    elif args.cmd == "mark-notified":
        ids = [int(x) for x in args.ids.split(",") if x.strip()]
        mark_notified(args.db, ids)
        print(json.dumps({"notified": len(ids)}))


if __name__ == "__main__":
    main()
