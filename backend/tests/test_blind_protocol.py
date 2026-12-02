"""Protocol-rule tests that need no database or network."""
from src.domain import blind as protocol
from src.domain.algorithm import CANDIDATE_SETTINGS, SLOTS_PER_DAY, day_index, trial_holdout_days


def test_day_index_groups_one_period_per_day():
    assert day_index(0) == 0
    assert day_index(SLOTS_PER_DAY - 1) == 0
    assert day_index(SLOTS_PER_DAY) == 1
    assert day_index(3 * SLOTS_PER_DAY + 1) == 3


def test_trial_holdout_days_spans_every_touched_day():
    rows = [{"slot": slot} for slot in range(60)]
    # Holdout is the final PERIOD slots: 48..59 -> days 4 (48..59 crosses day 4 only, 48-59).
    days = trial_holdout_days(rows)
    assert days == [4]


def test_trial_holdout_days_detects_two_partial_days():
    rows = [{"slot": slot} for slot in range(58)]  # last PERIOD slots 46..57 -> days 3 and 4
    assert trial_holdout_days(rows) == [3, 4]


def test_available_and_eligible_days_exclude_burned_and_too_short_history():
    # 72 slots -> six complete days (0..5).
    assert protocol.available_days(72) == [0, 1, 2, 3, 4, 5]
    # Days before MIN_HOLDOUT_DAY (4) cannot be fit; burned day 4 is also dropped.
    clean = protocol.eligible_days(72, burned_days={4})
    assert clean == [5]


def test_select_holdout_returns_earliest_three_fit_able_clean_days():
    # 96 slots -> eight days; only days >=4 have enough pre-day history.
    chosen = protocol.select_holdout_days(96, burned_days={0, 1})
    assert chosen == [4, 5, 6]


def test_select_holdout_none_when_less_than_three_clean():
    # Four complete days, none of which reaches the minimum history length.
    assert protocol.select_holdout_days(48, burned_days=set()) is None
    # Seven days (eligible 4..6); burning two leaves only one clean day.
    assert protocol.select_holdout_days(84, burned_days={4, 5}) is None


def test_contaminated_days_intersects_active_and_burned():
    assert protocol.contaminated_days([4, 5, 6], {0, 5, 9}) == [5]
    assert protocol.contaminated_days([4, 5, 6], {9}) == []


def test_replacement_plan_swaps_only_tainted_and_keeps_survivors():
    # 120 slots -> ten days; eligible days are 4..9; burn active day 5.
    next_days, pairs = protocol.replacement_plan(
        120, burned_days={5}, active_days=[4, 5, 6], tainted_days=[5],
    )
    assert next_days == [4, 6, 7]
    assert pairs == [(5, 7)]


def test_replacement_plan_blocks_when_three_clean_cannot_assemble():
    # Seven days -> exactly three eligible (4,5,6); burning two leaves one survivor.
    next_days, pairs = protocol.replacement_plan(
        84, burned_days={5, 6}, active_days=[4, 5, 6], tainted_days=[5, 6],
    )
    assert next_days is None
    assert (5, None) in pairs and (6, None) in pairs


def test_replacement_plan_replaces_multiple_tainted_in_order():
    next_days, pairs = protocol.replacement_plan(
        120, burned_days={5, 6}, active_days=[4, 5, 6], tainted_days=[5, 6],
    )
    # Survivor [4]; earliest eligible days outside the active set are 7 then 8.
    assert next_days == [4, 7, 8]
    assert sorted(old for old, _ in pairs) == [5, 6]
    assert sorted(new for _, new in pairs) == [7, 8]


def _scores(candidate_mape):
    return {
        candidate: {day: {"mape": mape} for day in (2, 3, 4)}
        for candidate, mape in candidate_mape.items()
    }


def test_aggregate_ranks_candidates_by_mean_mape():
    scores = _scores({"fixed_weights": 0.30, "no_trend": 0.10, "damped_additive": 0.20})
    ranking = protocol.aggregate_scores(scores)
    assert [row["candidate"] for row in ranking] == ["no_trend", "damped_additive", "fixed_weights"]
    assert [row["rank"] for row in ranking] == [1, 2, 3]
    assert ranking[0]["mean_mape"] == 0.10
    assert ranking[0]["label"] == CANDIDATE_SETTINGS["no_trend"]["label"]


def test_public_view_masks_scores_until_issued():
    test = {
        "id": "b1", "dataset_id": "d1", "state": "sealed",
        "holdout_days": [2, 3, 4], "candidate_ids": list(CANDIDATE_SETTINGS)[:2],
        "created_by": "u1", "created_at": "now", "updated_at": "now",
        "sealed_at": "now", "issued_at": None, "failure": None,
        "scores": {"secret": 1}, "ranking": [{"secret": 1}],
    }
    hidden = protocol.public_view(test, include_scores=False)
    assert hidden["scores"] is None and hidden["ranking"] is None
    assert hidden["scores_sealed"] is True
    shown = protocol.public_view(test, include_scores=True)
    assert shown["scores"] == {"secret": 1}
    assert shown["scores_sealed"] is False
