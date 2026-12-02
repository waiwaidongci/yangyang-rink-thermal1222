"""Orchestration for sealed blind tests and trial-run burn registration."""
import logging

from src.database import pool
from src.domain import blind as protocol
from src.domain.algorithm import CANDIDATE_SETTINGS, blind_evaluate, trial_holdout_days
from src.enums import BlindState
from src.errors import Problem
from src.models import audit, blind as store, datasets


logger = logging.getLogger(__name__)


def _candidate_keys(candidate_ids):
    keys = list(candidate_ids or list(CANDIDATE_SETTINGS))
    invalid = [key for key in keys if key not in CANDIDATE_SETTINGS]
    if invalid:
        raise Problem(422, "unknown_candidate", f"Unknown smoothing candidate: {invalid[0]}.")
    if len(set(keys)) != len(keys):
        raise Problem(422, "duplicate_candidate", "Candidates must be unique.")
    if len(keys) < 2:
        raise Problem(422, "insufficient_candidates", "A blind comparison needs at least two candidates.")
    return keys


def create(data, actor_id):
    candidate_ids = _candidate_keys(getattr(data, "candidate_ids", None))
    with pool.connection() as conn:
        dataset = datasets.retrieve(conn, data.dataset_id)
        if dataset is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        if store.open_blind_exists(conn):
            raise Problem(409, "blind_already_open",
                          "Seal or finish the current blind test before opening another.")
        burned = store.burned_days(conn)
        holdout = protocol.select_holdout_days(dataset["row_count"], burned)
        if holdout is None:
            raise Problem(422, "not_enough_clean_days",
                          f"Three complete days without prior trial scores are required; "
                          f"{len(protocol.eligible_days(dataset['row_count'], burned))} available.")
        blind_id = store.new_id()
        store.create_blind(conn, blind_id, data.dataset_id, actor_id, holdout, candidate_ids)
        audit.record(conn, actor_id, "blind.created", blind_id,
                     {"dataset_id": str(data.dataset_id), "holdout_days": holdout,
                      "candidate_ids": candidate_ids})
        test = store.get_blind(conn, blind_id)
        view = protocol.public_view(dict(test), include_scores=False)
    from src.cache import wake_worker
    wake_worker()
    return view


def _run_evaluation(conn, job):
    dataset = datasets.retrieve(conn, job["dataset_id"])
    settings = {key: CANDIDATE_SETTINGS[key] for key in job["candidate_ids"]}
    return dataset, blind_evaluate(dataset["rows"], job["holdout_days"], settings)


def _seal(conn, job, scores):
    ranking = protocol.aggregate_scores(scores)
    store.replace_scores(conn, job["id"], scores)
    store.mark_sealed(conn, job["id"], scores, ranking)
    audit.record(conn, job["created_by"], "blind.sealed", job["id"],
                 {"holdout_days": job["holdout_days"], "candidate_ids": job["candidate_ids"]})


def process_blind(worker_id):
    """Lease one blind job, score it, and handle contamination-aware recomputation."""
    with pool.connection() as conn:
        job = store.claim_blind(conn, worker_id)
        if job is None:
            return False
    try:
        with pool.connection() as conn:
            # A trial may have burned holdout days while the job sat queued.
            current = store.get_blind(conn, job["id"], lock=True)
            if current is None:
                return True
            burned = store.burned_days(conn)
            tainted = protocol.contaminated_days(current["holdout_days"], burned)
            if tainted:
                _handle_contamination(conn, current, burned, tainted, run_id=None)
                return True
            dataset, scores = _run_evaluation(conn, job)
            # Re-check after the (possibly long) fit; new trial burns win.
            burned_after = store.burned_days(conn)
            tainted_after = protocol.contaminated_days(job["holdout_days"], burned_after)
            if tainted_after:
                _handle_contamination(
                    conn, current, burned_after, tainted_after, run_id=None,
                )
                return True
            _seal(conn, job, scores)
    except ValueError as error:
        with pool.connection() as conn:
            store.mark_failed(conn, job["id"], str(error))
            audit.record(conn, job["created_by"], "blind.failed", job["id"], {"reason": str(error)[:200]})
    except Exception:
        logger.exception("Blind test %s failed", job["id"])
        with pool.connection() as conn:
            store.mark_failed(conn, job["id"], "Blind evaluation failed. Review the runtime log.")
    return True


def _handle_contamination(conn, test, burned, tainted, run_id):
    """Swap tainted days for clean ones, recompute all candidates, else block.

    Bounded loop: a recompute may itself find that a replacement day was burned
    while fitting, so the swap repeats until three clean days seal or the test
    blocks. Everything runs inside the caller's transaction.
    """
    current = test
    current_tainted = tainted
    for _ in range(16):
        dataset = datasets.retrieve(conn, current["dataset_id"])
        for day in current_tainted:
            store.add_contamination(
                conn, current["id"], day, "trial_burn",
                {"holdout_days": list(current["holdout_days"])}, run_id=run_id,
            )
        next_days, pairs = protocol.replacement_plan(
            dataset["row_count"], burned, current["holdout_days"], current_tainted,
        )
        if next_days is None:
            available = protocol.eligible_days(dataset["row_count"], burned)
            store.mark_blocked(
                conn, current["id"],
                f"Only {len(available)} clean days remain; three are required. Sign-off is suspended.",
            )
            audit.record(conn, current["created_by"], "blind.blocked", current["id"],
                         {"tainted_days": current_tainted, "burned_days": sorted(burned)})
            return
        for old_day, new_day in pairs:
            store.add_contamination(
                conn, current["id"], old_day, "replaced",
                {"from_day": old_day, "to_day": new_day}, run_id=run_id, replacement_day=new_day,
            )
        store.replace_holdout_days(conn, current["id"], next_days)
        settings = {key: CANDIDATE_SETTINGS[key] for key in current["candidate_ids"]}
        scores = blind_evaluate(dataset["rows"], next_days, settings)
        late_burned = store.burned_days(conn)
        late_tainted = protocol.contaminated_days(next_days, late_burned)
        if not late_tainted:
            _seal(conn, current, scores)
            audit.record(conn, current["created_by"], "blind.recomputed", current["id"],
                         {"replaced": pairs, "holdout_days": next_days})
            return
        burned = late_burned
        current = store.get_blind(conn, current["id"], lock=True)
        current_tainted = late_tainted
    store.mark_blocked(conn, test["id"], "Contamination replacement exceeded the retry bound.")


def register_trial_burn(conn, run):
    """Append the days a finished trial run scored; trigger blind recomputation."""
    dataset = datasets.retrieve(conn, run["dataset_id"])
    days = trial_holdout_days(dataset["rows"])
    if not days:
        return
    store.record_burns(conn, days, run["id"], run["dataset_id"], run["created_by"])
    open_id = store.open_blind_id(conn)
    if open_id is None:
        return
    test = store.get_blind(conn, open_id, lock=True)
    burned = store.burned_days(conn)
    tainted = protocol.contaminated_days(test["holdout_days"], burned)
    if not tainted:
        return
    _handle_contamination(conn, test, burned, tainted, run_id=run["id"])


def detail(blind_id, viewer):
    with pool.connection() as conn:
        test = store.get_blind(conn, blind_id)
        if test is None:
            raise Problem(404, "blind_missing", "Blind test was not found.")
        include_scores = test["state"] == BlindState.ISSUED
        view = protocol.public_view(dict(test), include_scores=include_scores)
        view["contamination"] = store.list_contamination(conn, blind_id)
    return view


def list_tests(limit, offset):
    with pool.connection() as conn:
        tests = store.list_blind(conn, limit, offset)
    return [
        protocol.public_view(dict(test), include_scores=test["state"] == BlindState.ISSUED)
        for test in tests
    ]


def issue(blind_id, reviewer_id):
    with pool.connection() as conn:
        test = store.get_blind(conn, blind_id, lock=True)
        if test is None:
            raise Problem(404, "blind_missing", "Blind test was not found.")
        if test["state"] == BlindState.ISSUED:
            return protocol.public_view(dict(test), include_scores=True)
        if test["state"] != BlindState.SEALED:
            raise Problem(409, "blind_not_sealable",
                          f"Sign-off requires a sealed test; current state is {test['state']}.")
        store.issue(conn, blind_id, reviewer_id)
        audit.record(conn, reviewer_id, "blind.issued", blind_id,
                     {"holdout_days": test["holdout_days"]})
        finalized = store.get_blind(conn, blind_id)
        view = protocol.public_view(dict(finalized), include_scores=True)
        view["contamination"] = store.list_contamination(conn, blind_id)
    return view


def retry(blind_id, actor_id):
    """Resume a blocked test when newly eligible days are available."""
    with pool.connection() as conn:
        test = store.get_blind(conn, blind_id, lock=True)
        if test is None:
            raise Problem(404, "blind_missing", "Blind test was not found.")
        if test["state"] != BlindState.BLOCKED:
            raise Problem(409, "blind_not_blocked", "Only a blocked test can be retried.")
        dataset = datasets.retrieve(conn, test["dataset_id"])
        burned = store.burned_days(conn)
        clean = protocol.eligible_days(dataset["row_count"], burned)
        if len(clean) < protocol.HOLDOUT_DAY_COUNT:
            raise Problem(409, "still_insufficient_days",
                          f"Still only {len(clean)} clean days; three are required.")
        store.requeue(conn, blind_id)
        audit.record(conn, actor_id, "blind.retry", blind_id, {"clean_days": len(clean)})
        queued = store.get_blind(conn, blind_id)
    from src.cache import wake_worker
    wake_worker()
    return protocol.public_view(dict(queued), include_scores=False)
