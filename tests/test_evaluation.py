from collections.abc import Iterator
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.redis import get_redis
from app.db.session import get_db
from app.modules.evaluation.router import router
from app.modules.evaluation.schemas import (
    ActorGenerationResponse,
    ActorResponse,
    RiderActorResponse,
)


@pytest.fixture
def evaluation_app() -> Iterator[FastAPI]:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router)

    db = AsyncMock(spec=AsyncSession)
    app.state.db = db
    app.dependency_overrides[get_redis] = lambda: AsyncMock()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_settings] = lambda: Settings(
        enable_eval_hooks=False,
    )

    yield app

    app.dependency_overrides.clear()


def test_actor_generation_is_hidden_when_disabled(
    evaluation_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generate_actors = AsyncMock()
    monkeypatch.setattr(
        "app.modules.evaluation.router.generate_actors",
        generate_actors,
    )

    with TestClient(evaluation_app) as client:
        response = client.post(
            "/api/eval/actors",
            json={
                "riders": 1,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 45.0, "lng": -73.0},
                "rider_capacity": 2,
            },
        )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
    generate_actors.assert_not_awaited()


def test_actor_generation_returns_created_actors_when_enabled(
    evaluation_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evaluation_app.dependency_overrides[get_settings] = lambda: Settings(
        enable_eval_hooks=True,
    )
    result = ActorGenerationResponse(
        riders=[
            RiderActorResponse(
                id=uuid4(),
                token="rider-token",
                capacity=2,
            )
        ],
        restaurants=[ActorResponse(id=uuid4(), token="restaurant-token")],
        customers=[ActorResponse(id=uuid4(), token="customer-token")],
    )
    generate_actors = AsyncMock(return_value=result)
    monkeypatch.setattr(
        "app.modules.evaluation.router.generate_actors",
        generate_actors,
    )

    request_body = {
        "riders": 1,
        "restaurants": 1,
        "customers": 1,
        "near": {"lat": 45.0, "lng": -73.0},
        "rider_capacity": 2,
    }
    with TestClient(evaluation_app) as client:
        response = client.post("/api/eval/actors", json=request_body)

    assert response.status_code == 200
    assert response.json() == result.model_dump(mode="json")
    generate_actors.assert_awaited_once()
    assert generate_actors.await_args is not None
    assert generate_actors.await_args.args[0] is evaluation_app.state.db


@pytest.mark.parametrize(
    "request_body",
    [
        {
            "riders": 1001,
            "restaurants": 0,
            "customers": 0,
            "near": {"lat": 0, "lng": 0},
            "rider_capacity": 1,
        },
        {
            "riders": 0,
            "restaurants": 0,
            "customers": 0,
            "near": {"lat": 91, "lng": 0},
            "rider_capacity": 1,
        },
        {
            "riders": 0,
            "restaurants": 0,
            "customers": 0,
            "near": {"lat": 0, "lng": 0},
            "rider_capacity": 0,
        },
    ],
)
def test_actor_generation_validates_request_limits(
    evaluation_app: FastAPI,
    request_body: dict[str, object],
) -> None:
    evaluation_app.dependency_overrides[get_settings] = lambda: Settings(
        enable_eval_hooks=True,
    )

    with TestClient(evaluation_app) as client:
        response = client.post("/api/eval/actors", json=request_body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
