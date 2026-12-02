"""SQL access for sealed blind tests, trial burns, scores and contamination."""
from uuid import uuid4

from psycopg.types.json import Jsonb


BLIND_SUMMARY = (
    "id, dataset_id, created_by, state, holdout_days, candidate_ids, scores, ranking, "
    "failure, sealed_at, issued_by, issued_at, attempts, created_at, updated_at"
)
LEASE_SECONDS = 180


def create_blind(conn, blind_id, dataset_id, actor_id, holdout_days, candidate_ids):
    conn.execute(
        """INSERT INTO blind_tests(id, dataset_id, created_by, state, holdout_days, candidate_ids)
        VALUES (%s,%s,%s,'pending',%s,%s)""",
        (blind_id, dataset_id, actor_id, holdout_days, candidate_ids),
    )


def get_blind(conn, blind_id, lock=False):
    clause = " FOR UPDATE" if lock else ""
    return conn.execute(f"SELECT {BLIND_SUMMARY} FROM blind_tests WHERE id=%s{clause}", (blind_id,)).fetchone()


def list_blind(conn, limit, offset):
    return conn.execute(
        f"SELECT {BLIND_SUMMARY} FROM blind_tests ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def open_blind_exists(conn):
    """At most one unsealed comparison may be in flight at a time."""
    return conn.execute(
        "SELECT 1 FROM blind_tests WHERE state IN ('pending','running','sealed','recalculating','blocked') LIMIT 1"
    ).fetchone() is not None


def open_blind_id(conn):
    """The unsealed test, if any, that a trial burn could contaminate."""
    row = conn.execute(
        "SELECT id FROM blind_tests WHERE state IN ('pending','running','sealed','recalculating') "
        "ORDER BY created_at LIMIT 1"
    ).fetchone()
    return None if row is None else row["id"]


def claim_blind(conn, worker_id):
    job = conn.execute(
        """WITH candidate AS (
            SELECT id FROM blind_tests
            WHERE state IN ('pending','recalculating')
            ORDER BY created_at, id FOR UPDATE SKIP LOCKED LIMIT 1
        ) UPDATE blind_tests b SET state='running', attempts=b.attempts+1,
            lease_owner=%s, lease_until=now()+interval '180 seconds'
        FROM candidate c WHERE b.id=c.id RETURNING b.*""",
        (worker_id,),
    ).fetchone()
    if job is None:
        conn.execute(
            """UPDATE blind_tests SET state='failed',
            failure='Blind worker lease expired three times.',
            lease_owner=NULL, lease_until=NULL, updated_at=now()
            WHERE state='running' AND lease_until<now() AND attempts>=3"""
        )
    return job


def mark_sealed(conn, blind_id, scores, ranking):
    conn.execute(
        """UPDATE blind_tests SET state='sealed', scores=%s, ranking=%s, failure=NULL,
        sealed_at=COALESCE(sealed_at, now()), lease_owner=NULL, lease_until=NULL, updated_at=now()
        WHERE id=%s""",
        (Jsonb(scores), Jsonb(ranking), blind_id),
    )


def mark_recalculating(conn, blind_id):
    conn.execute(
        """UPDATE blind_tests SET state='recalculating', scores=NULL, ranking=NULL,
        lease_owner=NULL, lease_until=NULL, updated_at=now() WHERE id=%s""",
        (blind_id,),
    )


def mark_blocked(conn, blind_id, reason):
    conn.execute(
        """UPDATE blind_tests SET state='blocked', scores=NULL, ranking=NULL, failure=%s,
        lease_owner=NULL, lease_until=NULL, updated_at=now() WHERE id=%s""",
        (reason, blind_id),
    )


def mark_failed(conn, blind_id, reason):
    conn.execute(
        """UPDATE blind_tests SET state='failed', failure=%s,
        lease_owner=NULL, lease_until=NULL, updated_at=now() WHERE id=%s""",
        (reason[:300], blind_id),
    )


def replace_holdout_days(conn, blind_id, next_days):
    conn.execute(
        "UPDATE blind_tests SET holdout_days=%s, updated_at=now() WHERE id=%s",
        (next_days, blind_id),
    )


def issue(conn, blind_id, reviewer_id):
    conn.execute(
        """UPDATE blind_tests SET state='issued', issued_by=%s, issued_at=now(), updated_at=now()
        WHERE id=%s AND state='sealed' RETURNING id""",
        (reviewer_id, blind_id),
    ).fetchone()


def requeue(conn, blind_id):
    """Move a blocked test back into recomputation when new clean days exist."""
    return conn.execute(
        """UPDATE blind_tests SET state='recalculating', failure=NULL, updated_at=now()
        WHERE id=%s AND state='blocked' RETURNING id""",
        (blind_id,),
    ).fetchone()


def replace_scores(conn, blind_id, rows):
    conn.execute("DELETE FROM blind_scores WHERE blind_id=%s", (blind_id,))
    conn.executemany(
        """INSERT INTO blind_scores(blind_id, candidate_id, holdout_day, mape,
        actual_kwh, forecast_kwh, history_slots)
        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        [
            (blind_id, candidate, day, payload["mape"], Jsonb(payload["actual_kwh"]),
             Jsonb(payload["forecast_kwh"]), payload["history_slots"])
            for candidate, days in rows.items() for day, payload in days.items()
        ],
    )


def load_scores(conn, blind_id):
    grouped = {}
    for row in conn.execute(
        "SELECT candidate_id, holdout_day, mape, actual_kwh, forecast_kwh, history_slots "
        "FROM blind_scores WHERE blind_id=%s ORDER BY candidate_id, holdout_day",
        (blind_id,),
    ).fetchall():
        grouped.setdefault(row["candidate_id"], {})[row["holdout_day"]] = {
            "mape": row["mape"], "actual_kwh": row["actual_kwh"],
            "forecast_kwh": row["forecast_kwh"], "history_slots": row["history_slots"],
        }
    return grouped


def burned_days(conn):
    return {row["day_index"] for row in conn.execute("SELECT day_index FROM trial_burns")}


def record_burns(conn, days, run_id, dataset_id, actor_id):
    """Idempotent append: re-scoring an already burned day keeps the original entry."""
    conn.executemany(
        """INSERT INTO trial_burns(day_index, run_id, dataset_id, created_by)
        VALUES (%s,%s,%s,%s) ON CONFLICT(day_index) DO NOTHING""",
        [(day, run_id, dataset_id, actor_id) for day in sorted(days)],
    )


def add_contamination(conn, blind_id, day, kind, details, run_id=None, replacement_day=None):
    conn.execute(
        """INSERT INTO blind_contaminations(blind_id, holdout_day, kind, run_id, replacement_day, details)
        VALUES (%s,%s,%s,%s,%s,%s)""",
        (blind_id, day, kind, run_id, replacement_day, Jsonb(details)),
    )


def list_contamination(conn, blind_id):
    return conn.execute(
        """SELECT id, holdout_day, kind, run_id, replacement_day, details, created_at
        FROM blind_contaminations WHERE blind_id=%s ORDER BY id""",
        (blind_id,),
    ).fetchall()


def new_id():
    return uuid4()
