from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AIOperationsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    max_concurrent: int = Field(default=0, alias="AI_OPERATIONS_MAX_CONCURRENT", ge=0)
