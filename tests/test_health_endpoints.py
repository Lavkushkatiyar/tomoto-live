from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import SQLAlchemyError

from app.main import app


@pytest.fixture
def redis_client(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    client = AsyncMock()
    client.ping.return_value = True
    factory = MagicMock(return_value=client)
    monkeypatch.setattr("app.core.redis.Redis.from_url", factory)
    return client


@pytest.fixture
def db_session(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    session = AsyncMock()
    session_context = AsyncMock()
    session_context.__aenter__.return_value = session
    monkeypatch.setattr(
        "app.main.SessionLocal", MagicMock(return_value=session_context)
    )
    return session


def test_health_endpoint_returns_ok(redis_client: AsyncMock) -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    redis_client.ping.assert_not_awaited()


def test_readiness_returns_ready_and_reuses_the_redis_client_until_shutdown(
    redis_client: AsyncMock, db_session: AsyncMock
) -> None:
    with TestClient(app) as client:
        assert app.state.redis is redis_client
        for _ in range(2):
            response = client.get("/health/ready")
            assert response.status_code == 200
            assert response.json() == {"status": "ready"}
        redis_client.aclose.assert_not_awaited()

    assert db_session.execute.await_count == 2
    assert redis_client.ping.await_count == 2
    redis_client.aclose.assert_awaited_once()
    assert not hasattr(app.state, "redis")


def test_readiness_returns_503_when_postgres_is_unavailable(
    redis_client: AsyncMock, db_session: AsyncMock
) -> None:
    db_session.execute.side_effect = SQLAlchemyError("database unavailable")

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    redis_client.ping.assert_not_awaited()


def test_readiness_returns_503_when_redis_is_unavailable(
    redis_client: AsyncMock, db_session: AsyncMock
) -> None:
    redis_client.ping.side_effect = RedisConnectionError("redis unavailable")

    with TestClient(app) as client:
        response = client.get("/health/ready")
        assert client.get("/health").status_code == 200

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    db_session.execute.assert_awaited_once()
    redis_client.ping.assert_awaited_once()
