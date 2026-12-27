from random import uniform
from secrets import token_urlsafe
from uuid import uuid4

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.auth.security import create_access_token, hash_password
from app.modules.evaluation.schemas import (
    ActorGenerationRequest,
    ActorGenerationResponse,
    ActorResponse,
    Coordinates,
    RiderActorResponse,
)
from app.modules.restaurants.models import Restaurant
from app.modules.riders.models import Rider
from app.modules.riders.schemas import GEO_MAX_LATITUDE, RiderCoordinates
from app.modules.riders.service import store_rider_locations


def create_eval_user(role: UserRole, password_hash: str) -> User:
    user_id = uuid4()

    return User(
        email=f"{role.value}-{user_id}@example.com",
        password_hash=password_hash,
        role=role,
        is_active=True,
    )


def random_rider_coordinates(near: Coordinates) -> RiderCoordinates:
    latitude = min(GEO_MAX_LATITUDE, max(-GEO_MAX_LATITUDE, near.lat))
    return RiderCoordinates(
        lat=uniform(
            max(-GEO_MAX_LATITUDE, latitude - 0.005),
            min(GEO_MAX_LATITUDE, latitude + 0.005),
        ),
        lng=uniform(max(-180, near.lng - 0.005), min(180, near.lng + 0.005)),
    )


async def generate_actors(
    db: AsyncSession,
    request: ActorGenerationRequest,
    redis: Redis,
) -> ActorGenerationResponse:
    password_hash = await run_in_threadpool(
        hash_password,
        token_urlsafe(32),
    )

    rider_users = [
        create_eval_user(UserRole.RIDER, password_hash) for _ in range(request.riders)
    ]

    restaurant_users = [
        create_eval_user(UserRole.RESTAURANT, password_hash)
        for _ in range(request.restaurants)
    ]

    customers = [
        create_eval_user(UserRole.CUSTOMER, password_hash)
        for _ in range(request.customers)
    ]

    async with db.begin():
        db.add_all(
            [
                *rider_users,
                *restaurant_users,
                *customers,
            ]
        )

        await db.flush()

        riders = [
            Rider(
                id=uuid4(),
                user_id=user.id,
                capacity=request.rider_capacity,
            )
            for user in rider_users
        ]

        restaurants = [
            Restaurant(
                id=uuid4(),
                user_id=user.id,
                name=f"Restaurant {user.id}",
                latitude=uniform(
                    max(-90.0, request.near.lat - 0.005),
                    min(90.0, request.near.lat + 0.005),
                ),
                longitude=uniform(
                    max(-180.0, request.near.lng - 0.005),
                    min(180.0, request.near.lng + 0.005),
                ),
            )
            for user in restaurant_users
        ]

        db.add_all([*riders, *restaurants])

        response = ActorGenerationResponse(
            riders=[
                RiderActorResponse(
                    id=rider.id,
                    token=create_access_token(user.id, user.role),
                    capacity=rider.capacity,
                )
                for rider, user in zip(riders, rider_users, strict=True)
            ],
            restaurants=[
                ActorResponse(
                    id=restaurant.id,
                    token=create_access_token(user.id, user.role),
                )
                for restaurant, user in zip(restaurants, restaurant_users, strict=True)
            ],
            customers=[
                ActorResponse(
                    id=user.id,
                    token=create_access_token(user.id, user.role),
                )
                for user in customers
            ],
        )

        if riders:
            # Flush first so database constraint failures cannot leave location keys.
            await db.flush()
            await store_rider_locations(
                redis,
                [
                    (rider.id, random_rider_coordinates(request.near))
                    for rider in riders
                ],
            )

    return response
