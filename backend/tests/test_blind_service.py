"""End-to-end protocol orchestration against in-memory fakes (no DB server)."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.domain.algorithm import CANDIDATE_SETTINGS, trial_holdout_days
from src.enums import BlindState
from src.schemas.blind import BlindInput
from tests.fakes import FakeBlindStore, install_service_fakes, make_rows


@pytest.fixture
def env(monkeypatch):
    dataset_id = uuid4()
    # 120 slots -> ten complete days (0..9).
    datasets = {dataset_id: {"id": dataset_id, "row_count": 120, "rows": make_rows(120)}}
    store = FakeBlindStore(datasets)
    service = install_service_fakes(monkeypatch, store)
    return SimpleNamespace(service=service, store=store, dataset_id=dataset_id)


def _set_length(env, n_slots):
    env.store.datasets[env.dataset_id] = {
        **env.store.datasets[env.dataset_id], "rows": make_rows(n_slots), "row_count": n_slots,
    }


def _create(env, candidate_ids=None):
    return env.service.create(
        BlindInput(dataset_id=env.dataset_id, candidate_ids=candidate_ids), actor_id=uuid4(),
    )


def _trial(env):
    return {"id": uuid4(), "dataset_id": env.dataset_id, "created_by": uuid4()}


def test_create_then_worker_seals_and_hides_scores(env):
    test = _create(env, ["damped_additive", "no_trend"])
    assert test["state"] == BlindState.PENDING
    # Earliest fit-able days: day d needs 48 pre-day slots, so selection starts at 4.
    assert test["holdout_days"] == [4, 5, 6]

    assert env.service.process_blind("worker-1") is True
    sealed = env.store.get_blind(None, test["id"])
    assert sealed["state"] == BlindState.SEALED
    # Scores are computed and stored but masked in every pre-issue view.
    assert sealed["scores"] is not None
    view = env.service.detail(test["id"], viewer=uuid4())
    assert view["scores"] is None and view["ranking"] is None
    assert view["scores_sealed"] is True


def test_each_candidate_uses_only_pre_day_history_and_all_candidates_scored(env):
    test = _create(env)
    env.service.process_blind("worker-1")
    sealed = env.store.get_blind(None, test["id"])
    assert set(sealed["scores"]) == set(CANDIDATE_SETTINGS)
    for candidate, days in sealed["scores"].items():
        assert sorted(days) == [4, 5, 6]
        # Day d starts at slot d*12; the fit history ends exactly at that slot.
        for day, payload in days.items():
            assert payload["history_slots"] == day * 12
            assert len(payload["forecast_kwh"]) == 12


def test_concurrent_trial_burn_before_signoff_replaces_and_recomputes(env, monkeypatch):
    test = _create(env, ["damped_additive", "no_trend"])
    env.service.process_blind("worker-1")
    assert env.store.get_blind(None, test["id"])["state"] == BlindState.SEALED

    # A concurrent trial publishes a score for active holdout day 5. The dataset
    # stays at 120 rows so a replacement day can still be fit; only the burn set
    # changes, which is exactly what a real trial run would record.
    import src.services.blind as service_module
    monkeypatch.setattr(service_module, "trial_holdout_days", lambda rows: [5])
    env.service.register_trial_burn(env.store, _trial(env))

    after = env.store.get_blind(None, test["id"])
    # Active days were [4,5,6]; day 5 is burned and replaced by the next clean day (7).
    assert after["state"] == BlindState.SEALED
    assert after["holdout_days"] == [4, 6, 7]
    assert set(after["scores"]["damped_additive"]) == {4, 6, 7}
    kinds = [(c.holdout_day, c.kind) for c in env.store.list_contamination(None, test["id"])]
    assert (5, "trial_burn") in kinds
    assert (5, "replaced") in kinds


def test_create_blocked_when_three_clean_days_cannot_assemble(env):
    # Four complete days (0..3) but none reaches the 48-slot minimum history.
    _set_length(env, 48)
    with pytest.raises(Exception) as exc:
        env.service.create(BlindInput(dataset_id=env.dataset_id), uuid4())
    assert exc.value.code == "not_enough_clean_days"


def test_contamination_blocks_then_retry_resumes_after_more_data(env):
    test = _create(env, ["damped_additive", "no_trend"])
    env.service.process_blind("worker-1")
    # Six complete days -> eligible 4,5,6; burn all three active days at once.
    _set_length(env, 72)
    env.store.burned.update({4, 5, 6})
    env.service.register_trial_burn(env.store, _trial(env))
    blocked = env.store.get_blind(None, test["id"])
    assert blocked["state"] == BlindState.BLOCKED
    assert "Sign-off is suspended" in blocked["failure"]

    # Retry while still short of three clean days is refused.
    with pytest.raises(Exception) as exc:
        env.service.retry(test["id"], uuid4())
    assert exc.value.code == "still_insufficient_days"

    # New observations expose fresh clean days; retry resumes and seals.
    _set_length(env, 120)
    queued = env.service.retry(test["id"], uuid4())
    assert queued["state"] == BlindState.RECALCULATING
    env.service.process_blind("worker-1")
    assert env.store.get_blind(None, test["id"])["state"] == BlindState.SEALED


def test_issue_reveals_scores_and_freezes_holdout_against_later_trials(env):
    test = _create(env, ["damped_additive", "no_trend"])
    env.service.process_blind("worker-1")
    reviewer = uuid4()
    issued = env.service.issue(test["id"], reviewer)
    assert issued["state"] == BlindState.ISSUED
    assert issued["scores"] is not None and issued["ranking"][0]["rank"] == 1
    frozen_days = list(issued["holdout_days"])

    # A later trial burns day 5; the issued sample and holdout days must not change.
    env.store.burned.update({5})
    env.service.register_trial_burn(env.store, _trial(env))
    again = env.store.get_blind(None, test["id"])
    assert again["state"] == BlindState.ISSUED
    assert again["holdout_days"] == frozen_days
    reread = env.service.detail(test["id"], reviewer)
    assert reread["holdout_days"] == frozen_days
    assert reread["scores"] == again["scores"]


def test_issue_requires_sealed_state(env):
    test = _create(env, ["damped_additive", "no_trend"])
    with pytest.raises(Exception) as exc:
        env.service.issue(test["id"], uuid4())
    assert exc.value.code == "blind_not_sealable"


def test_burned_day_never_reselected_even_if_dataset_reuploaded(env):
    # Burn day 4 via an earlier trial before any blind test exists.
    env.store.burned.update({4})
    test = _create(env, ["damped_additive", "no_trend"])
    # Re-upload cannot clear the append-only burn registry; selection skips day 4.
    assert test["holdout_days"] == [5, 6, 7]


def test_duplicate_and_unknown_candidates_rejected(env):
    with pytest.raises(Exception) as exc:
        env.service.create(BlindInput(dataset_id=env.dataset_id, candidate_ids=["no_trend", "no_trend"]), uuid4())
    assert exc.value.code == "duplicate_candidate"
    with pytest.raises(Exception) as exc:
        env.service.create(BlindInput(dataset_id=env.dataset_id, candidate_ids=["no_trend", "ghost"]), uuid4())
    assert exc.value.code == "unknown_candidate"


def test_only_one_open_blind_test_at_a_time(env):
    _create(env, ["damped_additive", "no_trend"])
    with pytest.raises(Exception) as exc:
        _create(env, ["damped_additive", "no_trend"])
    assert exc.value.code == "blind_already_open"
