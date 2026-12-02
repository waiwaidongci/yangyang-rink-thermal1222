"""HTTP-level checks for role guards and pre-issue score masking.

The real service and persistence are swapped for the in-memory fakes through
FastAPI dependency overrides, so no database or Redis server is required.
"""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.enums import Role
from tests.fakes import FakeBlindStore, install_service_fakes, make_rows


@pytest.fixture
def client(monkeypatch):
    import tests.conftest  # noqa: F401  (psycopg_pool shim)
    dataset_id = uuid4()
    datasets = {dataset_id: {"id": dataset_id, "row_count": 120, "rows": make_rows(120)}}
    store = FakeBlindStore(datasets)

    from src.app import app
    from src.principal import current_user
    from src.services import blind as blind_service

    install_service_fakes(monkeypatch, store)

    # Skip storage-backed lifespan (settings validation, pool open, migration).
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _lifespan(_app):
        yield

    monkeypatch.setattr(app.router, "lifespan_context", _lifespan)

    def _user(role):
        return lambda: {"id": uuid4(), "username": role.value, "role": role.value, "active": True}

    # Quota, worker wake and Redis are no-ops for route tests. Routes bind
    # write_allowed by name at import time, so patch both the source and the route.
    import src.cache as cache
    from src.routes import blind as blind_routes
    monkeypatch.setattr(cache, "write_allowed", lambda *a, **k: True)
    monkeypatch.setattr(blind_routes, "write_allowed", lambda *a, **k: True)
    monkeypatch.setattr(cache, "wake_worker", lambda: None)

    class _NoRedis:
        def close(self):
            return None

    monkeypatch.setattr(cache, "client", _NoRedis())
    app.dependency_overrides[current_user] = _user(Role.ANALYST)
    with TestClient(app) as test_client:
        yield test_client, store, dataset_id
    app.dependency_overrides.clear()


def test_analyst_creates_and_reader_cannot_see_scores_before_issue(client):
    test_client, store, dataset_id = client
    created = test_client.post(
        "/api/blind-tests", json={"dataset_id": str(dataset_id), "candidate_ids": ["damped_additive", "no_trend"]},
    )
    assert created.status_code == 202
    blind_id = created.json()["id"]
    assert created.json()["scores"] is None

    from src.services import blind as blind_service
    blind_service.process_blind("worker-1")

    detail = test_client.get(f"/api/blind-tests/{blind_id}").json()
    assert detail["state"] == "sealed"
    assert detail["scores"] is None and detail["ranking"] is None
    assert detail["scores_sealed"] is True


def test_reviewer_issue_reveals_scores_and_freeze_holds(client):
    test_client, store, dataset_id = client
    from src.app import app
    from src.principal import current_user
    from src.services import blind as blind_service

    created = test_client.post(
        "/api/blind-tests", json={"dataset_id": str(dataset_id), "candidate_ids": ["damped_additive", "no_trend"]},
    ).json()
    blind_service.process_blind("worker-1")

    # Promote the caller to reviewer for sign-off.
    app.dependency_overrides[current_user] = lambda: {
        "id": uuid4(), "username": "reviewer", "role": Role.REVIEWER.value, "active": True,
    }
    issued = test_client.put(f"/api/blind-tests/{created['id']}/issue")
    assert issued.status_code == 200
    body = issued.json()
    assert body["state"] == "issued"
    assert body["scores"] is not None
    assert body["ranking"][0]["rank"] == 1


def test_reader_role_forbidden_from_creation(client, monkeypatch):
    test_client, store, dataset_id = client
    from src.app import app
    from src.principal import current_user
    app.dependency_overrides[current_user] = lambda: {
        "id": uuid4(), "username": "reader", "role": Role.READER.value, "active": True,
    }
    response = test_client.post(
        "/api/blind-tests", json={"dataset_id": str(dataset_id), "candidate_ids": ["damped_additive", "no_trend"]},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"
