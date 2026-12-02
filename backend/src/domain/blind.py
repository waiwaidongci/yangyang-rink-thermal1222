"""Pure protocol rules for the sealed blind comparison.

The protocol enforced here mirrors the ice-making team's handoff rules:

* every candidate is scored on the same three complete holdout days;
* a holdout day is eligible only when no trial run has ever scored it
  (``burned_days`` is append-only and survives re-uploads);
* a candidate fit uses strictly the observations before a holdout day;
* if a concurrent trial scores an active holdout day before sign-off, every
  affected day is replaced and all candidates are recomputed; when three clean
  days cannot be assembled the test is blocked and sign-off is suspended;
* scores are hidden until sign-off, after which the holdout days are frozen and
  later trial scoring never changes or re-reads the sample.

Nothing in this module touches a database; the service layer passes plain state.
"""
from src.domain.algorithm import CANDIDATE_SETTINGS, MIN_HISTORY_SLOTS, SLOTS_PER_DAY


HOLDOUT_DAY_COUNT = 3
# A holdout day starts at slot ``day * SLOTS_PER_DAY``; the fit needs at least
# MIN_HISTORY_SLOTS observations before it, so earlier days are never selectable.
MIN_HOLDOUT_DAY = MIN_HISTORY_SLOTS // SLOTS_PER_DAY


def available_days(row_count):
    """Complete day blocks that exist in a gap-free batch starting at slot 0."""
    full_days = int(row_count) // SLOTS_PER_DAY
    return list(range(full_days))


def eligible_days(row_count, burned_days, *, exclude=()):
    """Days that are complete, fit-able, never trial-scored, and not excluded."""
    burned = {int(day) for day in burned_days}
    excluded = {int(day) for day in exclude}
    return [
        day for day in available_days(row_count)
        if day >= MIN_HOLDOUT_DAY and day not in burned and day not in excluded
    ]


def select_holdout_days(row_count, burned_days, *, exclude=(), count=HOLDOUT_DAY_COUNT):
    """Pick the earliest ``count`` clean days; deterministic and auditable."""
    clean = eligible_days(row_count, burned_days, exclude=exclude)
    if len(clean) < count:
        return None
    return clean[:count]


def contaminated_days(active_days, burned_days):
    """Active holdout days that a concurrent trial has since scored."""
    burned = {int(day) for day in burned_days}
    return sorted(day for day in active_days if day in burned)


def replacement_plan(row_count, burned_days, active_days, tainted_days):
    """Build the next holdout set after dropping tainted days.

    Returns ``(next_days, replaced_pairs)`` or ``(None, pairs)`` when three clean
    days cannot be assembled. Surviving days keep their position; replacements
    are the earliest still-eligible days in slot order.
    """
    tainted = {int(day) for day in tainted_days}
    survivors = [day for day in active_days if day not in tainted]
    pairs = [(day, None) for day in tainted]
    clean = eligible_days(row_count, burned_days, exclude=active_days)
    needed = HOLDOUT_DAY_COUNT - len(survivors)
    if needed < 0:
        needed = 0
    replacements = clean[:needed]
    if len(replacements) < needed or len(survivors) + len(replacements) < HOLDOUT_DAY_COUNT:
        return None, pairs
    next_days = sorted(survivors + replacements)
    for old_day, new_day in zip(sorted(tainted), replacements):
        pairs[pairs.index((old_day, None))] = (old_day, new_day)
    return next_days, pairs


def aggregate_scores(per_candidate):
    """Mean MAPE across the holdout days per candidate, ordered best first."""
    ranking = []
    for candidate, days in per_candidate.items():
        values = [payload["mape"] for payload in days.values()]
        mean_mape = round(sum(values) / len(values), 6) if values else None
        ranking.append({
            "candidate": candidate,
            "label": CANDIDATE_SETTINGS[candidate]["label"],
            "mean_mape": mean_mape,
            "day_count": len(values),
        })
    ranking.sort(key=lambda item: (item["mean_mape"] is None, item["mean_mape"], item["candidate"]))
    for position, item in enumerate(ranking, 1):
        item["rank"] = position
    return ranking


def public_view(test, *, include_scores):
    """Mask every score-bearing field before sign-off, regardless of role."""
    view = {
        "id": test["id"],
        "dataset_id": test["dataset_id"],
        "state": test["state"],
        "holdout_days": list(test["holdout_days"]),
        "candidate_ids": list(test["candidate_ids"]),
        "created_by": test["created_by"],
        "created_at": test["created_at"],
        "updated_at": test.get("updated_at"),
        "sealed_at": test.get("sealed_at"),
        "issued_at": test.get("issued_at"),
        "failure": test.get("failure"),
        "scores_sealed": not include_scores,
    }
    if include_scores:
        view["scores"] = test.get("scores")
        view["ranking"] = test.get("ranking")
    else:
        view["scores"] = None
        view["ranking"] = None
    return view
