from typing import Annotated

from fastapi import APIRouter, Depends, Query

from src.cache import client
from src.database import pool
from src.domain import blind as blind_protocol, contract, decision
from src.domain.algorithm import CANDIDATE_SETTINGS, SLOTS_PER_DAY
from src.enums import Role
from src.models import audit
from src.principal import require


router = APIRouter(tags=["Operations"])


@router.get("/healthz")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1").fetchone()
    client.ping()
    return {"status": "healthy", "project": contract.SLUG, "postgres": "ready", "redis": "ready"}


@router.get("/api/workflow")
def workflow():
    return {
        "project": contract.SLUG, "title": contract.TITLE, "method": contract.METHOD,
        "team": contract.TEAM, "workflow": contract.WORKFLOW, "downstream": contract.DOWNSTREAM,
        "resource": f"/api/{contract.RESOURCE}", "sample_file": contract.SAMPLE_FILE,
        "observation": contract.Observation.model_json_schema(),
        "parameters": contract.Parameters.model_json_schema(),
        "handoff_rule": decision.RULE,
        "blind_protocol": {
            "holdout_day_count": blind_protocol.HOLDOUT_DAY_COUNT,
            "slots_per_day": SLOTS_PER_DAY,
            "candidates": CANDIDATE_SETTINGS,
            "states": ["pending", "running", "sealed", "recalculating", "blocked", "issued", "failed"],
            "rules": [
                "三个完整留出日对所有候选共用；拟合只用留出日之前的观测。",
                "已被试算出过分的日子永久烧录，重传批次也不能再当盲测留出日。",
                "签发前并发试算若覆盖封存日，受影响日整组替换并对全部候选重算；凑不齐三个干净日则暂停签发。",
                "签发前盲测分数对所有角色保密；签发后冻结样本，后续试算不再改换留出日。",
            ],
        },
    }


@router.get("/api/audit")
def recent_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    _user=Depends(require(Role.REVIEWER)),
):
    with pool.connection() as conn:
        return audit.recent(conn, limit)
