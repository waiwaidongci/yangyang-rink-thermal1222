from enum import StrEnum


class Role(StrEnum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    READER = "reader"


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Verdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class BlindState(StrEnum):
    """Lifecycle of a sealed blind comparison of seasonal smoothing settings."""
    PENDING = "pending"        # created, no valid evaluation yet
    RUNNING = "running"        # a comparison job is leased by a worker
    SEALED = "sealed"          # scores computed and hidden; eligible for sign-off
    RECALCULATING = "recalculating"
    BLOCKED = "blocked"        # fewer than three clean holdout days remain; sign-off suspended
    ISSUED = "issued"          # reviewer sign-off; scores are now public and frozen
    FAILED = "failed"


# States in which scores exist but must remain hidden from every reader.
BLIND_HIDDEN_STATES = frozenset(
    {BlindState.PENDING, BlindState.RUNNING, BlindState.SEALED,
     BlindState.RECALCULATING, BlindState.BLOCKED, BlindState.FAILED},
)
# States in which a queued blind job may be claimed by the worker.
BLIND_CLAIMABLE_STATES = frozenset(
    {BlindState.PENDING, BlindState.RECALCULATING},
)


class BlindContamination(StrEnum):
    TRIAL_BURN = "trial_burn"          # a concurrent trial scored a sealed holdout day
    REPLACED = "replaced"              # the day was swapped out during a recompute
    UNSEALED = "unsealed"              # the day left the active holdout set
