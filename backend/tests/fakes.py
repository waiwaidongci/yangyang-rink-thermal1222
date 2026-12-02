"""Deterministic observations and an in-memory stand-in for the blind SQL store.

The real persistence lives in :mod:`src.models.blind` (PostgreSQL). These fakes
implement the same method surface used by :mod:`src.services.blind`, letting the
full protocol run in environments without a database server.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np

from src.domain.algorithm import SLOTS_PER_DAY
from src.enums import BlindState


def _now():
    return datetime.now(timezone.utc)


def make_rows(n_slots, seed=2026):
    rng = np.random.default_rng(seed)
    rows = []
    for slot in range(n_slots):
        angle = 2 * np.pi * slot / SLOTS_PER_DAY
        load = 60 + 0.2 * slot + 12 * np.sin(angle) + 4 * np.cos(2 * angle) + rng.normal(0, 0.7)
        rows.append({"id": f"obs-{slot:04d}", "slot": slot, "load_kwh": float(max(load, 1.0))})
    return rows


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakePool:
    def __init__(self, store):
        self.store = store

    def connection(self):
        return self.store


class FakeBlindStore:
    """In-memory mirror of the functions in src.models.blind."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __init__(self, datasets_table):
        self.datasets = datasets_table
        self.tests = {}
        self.burned = set()
        self.contamination = []
        self.score_rows = {}
        self.audit = []
        self._seq = 0

    # -- datasets -----------------------------------------------------------
    def retrieve_dataset(self, dataset_id):
        return self.datasets.get(dataset_id)

    # -- blind tests --------------------------------------------------------
    def new_id(self):
        from uuid import uuid4
        return uuid4()

    def create_blind(self, conn, blind_id, dataset_id, actor_id, holdout_days, candidate_ids):
        self.tests[blind_id] = {
            "id": blind_id, "dataset_id": dataset_id, "created_by": actor_id,
            "state": BlindState.PENDING, "holdout_days": list(holdout_days),
            "candidate_ids": list(candidate_ids), "scores": None, "ranking": None,
            "failure": None, "sealed_at": None, "issued_by": None, "issued_at": None,
            "attempts": 0, "created_at": _now(), "updated_at": _now(),
        }

    def get_blind(self, conn, blind_id, lock=False):
        return self.tests.get(blind_id)

    def list_blind(self, conn, limit, offset):
        return list(self.tests.values())[offset:offset + limit]

    def open_blind_exists(self, conn):
        return any(
            t["state"] in (BlindState.PENDING, BlindState.RUNNING, BlindState.SEALED,
                           BlindState.RECALCULATING, BlindState.BLOCKED)
            for t in self.tests.values()
        )

    def open_blind_id(self, conn):
        for test in self.tests.values():
            if test["state"] in (BlindState.PENDING, BlindState.RUNNING,
                                 BlindState.SEALED, BlindState.RECALCULATING):
                return test["id"]
        return None

    def claim_blind(self, conn, worker_id):
        for test in self.tests.values():
            if test["state"] in (BlindState.PENDING, BlindState.RECALCULATING):
                test["state"] = BlindState.RUNNING
                test["attempts"] += 1
                return test
        return None

    def mark_sealed(self, conn, blind_id, scores, ranking):
        test = self.tests[blind_id]
        test.update(state=BlindState.SEALED, scores=scores, ranking=ranking, failure=None)
        test["sealed_at"] = test.get("sealed_at") or _now()

    def mark_recalculating(self, conn, blind_id):
        self.tests[blind_id].update(state=BlindState.RECALCULATING, scores=None, ranking=None)

    def mark_blocked(self, conn, blind_id, reason):
        self.tests[blind_id].update(state=BlindState.BLOCKED, scores=None, ranking=None, failure=reason)

    def mark_failed(self, conn, blind_id, reason):
        self.tests[blind_id].update(state=BlindState.FAILED, failure=reason)

    def replace_holdout_days(self, conn, blind_id, next_days):
        self.tests[blind_id]["holdout_days"] = list(next_days)

    def issue(self, conn, blind_id, reviewer_id):
        test = self.tests[blind_id]
        if test["state"] == BlindState.SEALED:
            test.update(state=BlindState.ISSUED, issued_by=reviewer_id, issued_at=_now())

    def requeue(self, conn, blind_id):
        test = self.tests[blind_id]
        if test["state"] == BlindState.BLOCKED:
            test.update(state=BlindState.RECALCULATING, failure=None)
            return SimpleNamespace(id=blind_id)
        return None

    def replace_scores(self, conn, blind_id, rows):
        self.score_rows[blind_id] = rows

    def load_scores(self, conn, blind_id):
        return self.score_rows.get(blind_id, {})

    # -- burns / contamination ---------------------------------------------
    def burned_days(self, conn):
        return set(self.burned)

    def record_burns(self, conn, days, run_id, dataset_id, actor_id):
        self.burned.update(days)

    def add_contamination(self, conn, blind_id, day, kind, details, run_id=None, replacement_day=None):
        self._seq += 1
        self.contamination.append(SimpleNamespace(
            id=self._seq, holdout_day=day, kind=kind, run_id=run_id,
            replacement_day=replacement_day, details=details,
        ))

    def list_contamination(self, conn, blind_id):
        return [c for c in self.contamination if True]

    def record_audit(self, conn, actor, action, resource, details):
        self.audit.append((action, str(resource), details))


def install_service_fakes(monkeypatch, store):
    """Redirect the service module's persistence and wake call to the fakes."""
    from src.services import blind as service

    monkeypatch.setattr(service.pool, "connection", lambda: store)
    monkeypatch.setattr(service.datasets, "retrieve", lambda conn, dataset_id: store.retrieve_dataset(dataset_id))
    monkeypatch.setattr(service.store, "new_id", store.new_id)
    for name in (
        "create_blind", "get_blind", "list_blind", "open_blind_exists", "open_blind_id",
        "claim_blind", "mark_sealed", "mark_recalculating", "mark_blocked", "mark_failed",
        "replace_holdout_days", "issue", "requeue", "replace_scores", "load_scores",
        "burned_days", "record_burns", "add_contamination", "list_contamination",
    ):
        monkeypatch.setattr(service.store, name, getattr(store, name))
    monkeypatch.setattr(service.audit, "record", store.record_audit)

    class _Cache:
        @staticmethod
        def wake_worker():
            return None

    import src.cache as cache
    monkeypatch.setattr(cache, "wake_worker", _Cache.wake_worker)
    return service
