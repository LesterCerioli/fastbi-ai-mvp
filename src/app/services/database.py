from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import asyncpg
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseNotConfiguredError(RuntimeError):
    pass


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    host: str = Field(alias="DB_HOST")
    port: int = Field(alias="DB_PORT", ge=1, le=65535)
    user: str = Field(alias="DB_USER")
    password: SecretStr = Field(alias="DB_PASSWORD")
    database: str = Field(alias="DB_NAME")
    timezone: str = Field(default="UTC", alias="DB_TIMEZONE")
    pool_min_size: int = Field(default=5, alias="DB_POOL_MIN_SIZE", ge=1)
    pool_max_size: int = Field(default=20, alias="DB_POOL_MAX_SIZE", ge=1)
    command_timeout_seconds: float = Field(default=60.0, alias="DB_COMMAND_TIMEOUT_SECONDS", gt=0)
    statement_cache_size: int = Field(default=0, alias="DB_STATEMENT_CACHE_SIZE", ge=0)


class Database:
    """Async PostgreSQL pool (asyncpg) with transactions and reusable connections."""

    def __init__(self, settings: DatabaseSettings, *, pool_factory: Any = None) -> None:
        self._settings = settings
        self._pool_factory = pool_factory or asyncpg.create_pool
        self._pool: Any = None

    @property
    def settings(self) -> DatabaseSettings:
        return self._settings

    @property
    def is_connected(self) -> bool:
        return self._pool is not None

    async def connect(self) -> None:
        if self._pool is not None:
            return
        settings = self._settings
        self._pool = await self._pool_factory(
            host=settings.host,
            port=settings.port,
            user=settings.user,
            password=settings.password.get_secret_value(),
            database=settings.database,
            min_size=settings.pool_min_size,
            max_size=max(settings.pool_max_size, settings.pool_min_size),
            command_timeout=settings.command_timeout_seconds,
            statement_cache_size=settings.statement_cache_size,
            server_settings={"timezone": settings.timezone},
        )

    async def close(self) -> None:
        pool = self._pool
        self._pool = None
        if pool is not None:
            await pool.close()

    def _require_pool(self) -> Any:
        if self._pool is None:
            raise DatabaseNotConfiguredError("PostgreSQL connection pool is not initialized.")
        return self._pool

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            yield connection

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        pool = self._require_pool()
        async with pool.acquire() as connection:
            async with connection.transaction():
                yield connection
