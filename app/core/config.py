from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Tomato Live"
    app_env: Literal["development", "testing", "production"] = "development"
    database_url: str = (
        "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/tomato_live"
    )
    redis_url: str = "redis://127.0.0.1:6379/0"
    rider_search_radius_km: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    rider_search_batch_size: int = Field(default=20, gt=0)
    jwt_secret: SecretStr = Field(
        default=SecretStr("development-only-change-me"), min_length=3
    )
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_expiration_minutes: int = Field(default=60, gt=0)
    enable_eval_hooks: bool = False
    payment_webhook_secret: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    openrouter_model: str | None = None
    openrouter_timeout_seconds: float = Field(
        default=10,
        gt=0,
        allow_inf_nan=False,
    )
    dispatch_retry_interval_seconds: int = Field(default=5, gt=0)
    dispatch_cycle_cooldown_seconds: int = Field(default=30, gt=0)
    eta_average_speed_kmh: float = Field(default=20.0, gt=0)
    eta_road_factor: float = Field(default=1.3, ge=1)
    eta_pickup_buffer_seconds: int = Field(default=120, ge=0)
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
