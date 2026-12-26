from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class FreeLLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    base_url: str = Field(alias="FREELLM_BASE_URL")
    api_key: SecretStr = Field(alias="FREELLM_API_KEY")
    timeout_seconds: float = Field(default=60.0, alias="FREELLM_TIMEOUT_SECONDS", gt=0)
    max_retries: int = Field(default=3, alias="FREELLM_MAX_RETRIES", ge=0)
    max_retry_after_seconds: float = Field(
        default=30.0, alias="FREELLM_MAX_RETRY_AFTER_SECONDS", gt=0
    )
    max_connections: int = Field(default=100, alias="FREELLM_MAX_CONNECTIONS", ge=1)
    max_keepalive_connections: int = Field(default=20, alias="FREELLM_MAX_KEEPALIVE_CONNECTIONS", ge=0)


class FastBIPlatformSettings(BaseSettings):
    """Credenciais/config da API Go do FastBI (endpoints exigem JWT por chamada)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    oauth_api_base_url: str = Field(alias="OAUTH_API_BASE_URL")
    client_id: str = Field(alias="CLIENT_ID_1")
    client_secret: SecretStr = Field(alias="SECRET_1")
