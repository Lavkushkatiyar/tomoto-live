from collections import Counter
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.enums import UserRole
from app.modules.evaluation.schemas import ActorGenerationRequest, Coordinates
from app.modules.evaluation.service import generate_actors
from app.modules.restaurants.models import Restaurant
from app.modules.riders.models import Rider
from app.modules.riders.schemas import GEO_MAX_LATITUDE


@pytest.mark.asyncio
async def test_generate_actors_persists_users_and_profiles_and_returns_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    transaction = AsyncMock()
    db.begin = MagicMock(return_value=transaction)
    db.add_all = MagicMock()

    async def assign_user_ids() -> None:
        users = db.add_all.call_args_list[0].args[0]
        for user in users:
            user.id = uuid4()

    async def flush() -> None:
        if db.flush.await_count == 1:
            await assign_user_ids()

    db.flush.side_effect = flush
    redis = AsyncMock()
    store = AsyncMock()
    monkeypatch.setattr("app.modules.evaluation.service.store_rider_locations", store)
    monkeypatch.setattr(
        "app.modules.evaluation.service.token_urlsafe",
        lambda _: "generated-password",
    )
    monkeypatch.setattr(
        "app.modules.evaluation.service.hash_password",
        lambda password: f"hash:{password}",
    )
    monkeypatch.setattr(
        "app.modules.evaluation.service.create_access_token",
        lambda user_id, role: f"{role.value}:{user_id}",
    )

    request = ActorGenerationRequest(
        riders=2,
        restaurants=1,
        customers=2,
        near=Coordinates(lat=90, lng=180),
        rider_capacity=3,
    )

    response = await generate_actors(db, request, redis)

    user_rows = db.add_all.call_args_list[0].args[0]
    profile_rows = db.add_all.call_args_list[1].args[0]
    assert Counter(user.role for user in user_rows) == Counter(
        {
            UserRole.RIDER: 2,
            UserRole.RESTAURANT: 1,
            UserRole.CUSTOMER: 2,
        }
    )
    assert all(user.password_hash == "hash:generated-password" for user in user_rows)
    assert all(isinstance(user.id, UUID) for user in user_rows)
    assert sum(isinstance(profile, Rider) for profile in profile_rows) == 2
    assert sum(isinstance(profile, Restaurant) for profile in profile_rows) == 1
    assert all(
        -90 <= restaurant.latitude <= 90 and -180 <= restaurant.longitude <= 180
        for restaurant in profile_rows
        if isinstance(restaurant, Restaurant)
    )
    assert [rider.capacity for rider in response.riders] == [3, 3]
    assert len(response.restaurants) == 1
    assert len(response.customers) == 2
    assert all(actor.token.startswith("rider:") for actor in response.riders)
    assert all(actor.token.startswith("restaurant:") for actor in response.restaurants)
    assert all(actor.token.startswith("customer:") for actor in response.customers)
    assert db.flush.await_count == 2
    store.assert_awaited_once()
    assert store.await_args is not None
    redis_arg, locations = store.await_args.args
    assert redis_arg is redis
    assert [rider_id for rider_id, _ in locations] == [
        rider.id for rider in response.riders
    ]
    for _, coordinates in locations:
        assert GEO_MAX_LATITUDE - 0.005 <= coordinates.lat <= GEO_MAX_LATITUDE
        assert 179.995 <= coordinates.lng <= 180
    db.begin.assert_called_once_with()
    transaction.__aenter__.assert_awaited_once()
    transaction.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
async def test_generate_actors_returns_empty_lists_for_zero_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    transaction = AsyncMock()
    db.begin = MagicMock(return_value=transaction)
    db.add_all = MagicMock()
    db.flush = AsyncMock()
    monkeypatch.setattr(
        "app.modules.evaluation.service.token_urlsafe",
        lambda _: "generated-password",
    )
    monkeypatch.setattr(
        "app.modules.evaluation.service.hash_password",
        lambda password: f"hash:{password}",
    )

    redis = AsyncMock()
    response = await generate_actors(
        db,
        ActorGenerationRequest(
            riders=0,
            restaurants=0,
            customers=0,
            near=Coordinates(lat=0, lng=0),
            rider_capacity=1,
        ),
        redis,
    )

    assert response.riders == []
    assert response.restaurants == []
    assert response.customers == []
    assert db.add_all.call_count == 2
    assert redis.mock_calls == []
