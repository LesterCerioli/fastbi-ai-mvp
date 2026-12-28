from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.services.database import Database

logger = logging.getLogger("fastbi.finance_migration")

SOURCE_TABLE = "fastbi_ai.ai_finance_narratives"
TARGET_TABLE = "fastbi_ai.ai_finance_narratives"
DEFAULT_INTERVAL_SECONDS = 300.0
DEFAULT_BATCH_SIZE = 500

NARRATIVE_COLUMNS = (
    "id",
    "organization_name",
    "period_label",
    "purpose",
    "status",
    "overall_assessment",
    "analysis_text",
    "sections",
    "financial_data",
    "prompt_context",
    "raw_response",
    "model_name",
    "source",
    "error_message",
    "created_at",
    "updated_at",
)

_COLUMNS_SQL = ",\n    ".join(NARRATIVE_COLUMNS)

_SELECT_FIRST_BATCH_SQL = f"""
    SELECT {_COLUMNS_SQL}
    FROM {SOURCE_TABLE}
    ORDER BY created_at ASC, id ASC
    LIMIT $1
"""

_SELECT_NEXT_BATCH_SQL = f"""
    SELECT {_COLUMNS_SQL}
    FROM {SOURCE_TABLE}
    WHERE (created_at, id) > ($1, $2)
    ORDER BY created_at ASC, id ASC
    LIMIT $3
"""

_INSERT_SQL = f"""
    INSERT INTO {TARGET_TABLE} (
        {_COLUMNS_SQL}
    )
    VALUES (
        $1, $2, $3, $4, $5, $6,
        $7, $8::jsonb, $9::jsonb, $10::jsonb, $11::jsonb,
        $12, $13, $14, $15, $16
    )
    ON CONFLICT (id) DO NOTHING
    RETURNING id
"""


class GoDatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    host: str = Field(alias="DB_HOST_Go")
    port: int = Field(alias="DB_PORT_Go", ge=1, le=65535)
    user: str = Field(alias="DB_USER_Go")
    password: SecretStr = Field(alias="DB_PASSWORD_Go")
    database: str = Field(alias="DB_NAME_Go")
    timezone: str = Field(default="UTC", alias="DB_TIMEZONE_Go")
    pool_min_size: int = Field(default=1, alias="DB_POOL_MIN_SIZE_Go", ge=1)
    pool_max_size: int = Field(default=5, alias="DB_POOL_MAX_SIZE_Go", ge=1)
    command_timeout_seconds: float = Field(
        default=60.0, alias="DB_COMMAND_TIMEOUT_SECONDS_Go", gt=0
    )
    statement_cache_size: int = Field(
        default=0, alias="DB_STATEMENT_CACHE_SIZE_Go", ge=0
    )


def _json_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _row_values(row: Any) -> tuple[Any, ...]:
    return (
        row["id"],
        row["organization_name"],
        row["period_label"],
        row["purpose"],
        row["status"],
        row["overall_assessment"],
        row["analysis_text"],
        _json_text(row["sections"]),
        _json_text(row["financial_data"]),
        _json_text(row["prompt_context"]),
        _json_text(row["raw_response"]),
        row["model_name"],
        row["source"],
        row["error_message"],
        row["created_at"],
        row["updated_at"],
    )


class AIFinanceNarrativesMigrationWorker:
    def __init__(
        self,
        source_database: Database,
        target_database: Database,
        *,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        self._source_database = source_database
        self._target_database = target_database
        self._interval_seconds = interval_seconds
        self._batch_size = batch_size
        self._running = False

    async def run_once(self) -> int:
        migrated = 0
        last_created_at: Any = None
        last_id: Any = None
        while True:
            rows = await self._fetch_batch(last_created_at, last_id)
            if not rows:
                break
            migrated += await self._insert_rows(rows)
            if len(rows) < self._batch_size:
                break
            last_created_at = rows[-1]["created_at"]
            last_id = rows[-1]["id"]
        logger.info("finance_narratives_migration_completed migrated=%s", migrated)
        return migrated

    async def _fetch_batch(self, last_created_at: Any, last_id: Any) -> list[Any]:
        async with self._source_database.connection() as connection:
            if last_created_at is None:
                rows = await connection.fetch(_SELECT_FIRST_BATCH_SQL, self._batch_size)
            else:
                rows = await connection.fetch(
                    _SELECT_NEXT_BATCH_SQL,
                    last_created_at,
                    last_id,
                    self._batch_size,
                )
        return list(rows)

    async def _insert_rows(self, rows: list[Any]) -> int:
        inserted = 0
        async with self._target_database.transaction() as connection:
            for row in rows:
                result = await connection.fetchrow(_INSERT_SQL, *_row_values(row))
                if result is not None:
                    inserted += 1
        return inserted

    async def run_forever(self) -> None:
        self._running = True
        logger.info(
            "finance_narratives_migration_worker_started interval_seconds=%s",
            self._interval_seconds,
        )
        while self._running:
            try:
                await self.run_once()
            except Exception as exc:
                logger.error(
                    "finance_narratives_migration_cycle_failed error=%s",
                    exc,
                    exc_info=True,
                )
            await asyncio.sleep(self._interval_seconds)

    def stop(self) -> None:
        self._running = False


async def main() -> None:
    from app.services.database import DatabaseSettings

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    source_database = Database(DatabaseSettings())
    target_database = Database(GoDatabaseSettings())
    await source_database.connect()
    await target_database.connect()
    worker = AIFinanceNarrativesMigrationWorker(source_database, target_database)
    try:
        await worker.run_forever()
    finally:
        worker.stop()
        await target_database.close()
        await source_database.close()


if __name__ == "__main__":
    asyncio.run(main())
