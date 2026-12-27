from __future__ import annotations

from typing import Any, Dict, List, Optional, AsyncIterator

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from freellm.client import FreeLLMClient
from freellm.config import FreeLLMSettings
from freellm.errors import FreeLLMError, FreeLLMServerError, FreeLLMUnavailableError, FreeLLMRateLimitError
from freellm.models import ChatCompletionRequest, ChatMessage
from freellm.gateway_fallback import should_retry_gateway_failure, is_gateway_exhausted
from freellm.recovery import classify_failure, RetryPolicy, RetryPolicySettings

from .finance_api_client import FinanceService, FinancialStatement, FinanceAPIClient
from .prompt_construction import FinancialAnalysisPrompt, FinancialAnalysisPurpose, PromptConstructionService


class FinancialAnalysisFreeLLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    free_base_url: str = Field(alias="FREELLM_BASE_URL")
    free_api_key: str = Field(alias="FREELLM_API_KEY")
    timeout_seconds: float = Field(default=60.0, ge=1)
    max_retries: int = Field(default=3, ge=1)
    max_total_seconds: float = Field(default=120.0, gt=0)


class FinancialAnalysisResult(BaseModel):
    organization_name: str
    success: bool
    analysis_text: Optional[str] = None
    raw_response: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    execution_id: Optional[str] = None
    model_used: Optional[str] = None
    processing_metadata: Dict[str, Any] = Field(default_factory=dict)


class FinancialAnalysisFreeLLMIntegration:
    """Integração do FreeLLM API para análise financeira."""

    def __init__(
        self,
        settings: FinancialAnalysisFreeLLMSettings | None = None,
        client: FreeLLMClient | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        self._settings = settings or FinancialAnalysisFreeLLMSettings()
        self._client = client or FreeLLMClient(settings=FreeLLMSettings(
            base_url=self._settings.free_base_url,
            api_key=self._settings.free_api_key,
        ))
        self._retry_policy = retry_policy or RetryPolicy.from_settings(
            RetryPolicySettings()
        )

    async def submit_analysis(
        self,
        prompt: FinancialAnalysisPrompt,
        organization_name: str,
        *,
        request_id: Optional[str] = None,
    ) -> FinancialAnalysisResult:
        """Submete um prompt de análise financeira ao FreeLLM API."""
        attempt_number = 0
        last_error: Optional[FreeLLMError] = None

        while attempt_number < self._retry_policy.max_attempts:
            attempt_number += 1
            try:
                chat_request = ChatCompletionRequest(
                    model="auto",
                    messages=[
                        ChatMessage(role="system", content=prompt.system_role),
                        ChatMessage(role="user", content=prompt.user_prompt),
                    ],
                )

                response = await self._client.create_chat_completion(
                    chat_request,
                    request_id=request_id or f"finance_{organization_name}_{attempt_number}",
                    internal_retries=False,
                )

                return FinancialAnalysisResult(
                    organization_name=organization_name,
                    success=True,
                    analysis_text=self._extract_analysis_text(response),
                    raw_response=self._sanitize_response(response),
                    execution_id=response.execution_id or "",
                    model_used=response.model or "",
                    processing_metadata=self._build_processing_metadata(
                        attempt_number, None, response
                    ),
                )

            except FreeLLMError as exc:
                last_error = exc
                exhausted = is_gateway_exhausted(exc)

                if not should_retry_gateway_failure(exc) or exhausted:
                    # Gateway exaustão ou falha permanente - não retry
                    return FinancialAnalysisResult(
                        organization_name=organization_name,
                        success=False,
                        error=exc.message,
                        raw_response=self._error_to_dict(exc),
                        execution_id=exc.execution_id,
                        model_used="",
                        processing_metadata=self._build_processing_metadata(
                            attempt_number, exc, None
                        ),
                    )

                # Tentativa retry com backoff
                delay = self._retry_policy.backoff_seconds(
                    attempt_number - 1,
                    rng=__import__("random").Random(),
                )
                await __import__("asyncio").sleep(min(delay, 30.0))

            except Exception as exc:
                last_error = FreeLLMServerError(
                    message=str(exc),
                    status_code=getattr(exc, "status_code", None),
                    error_type=type(exc).__name__,
                    code=None,
                    execution_id=None,
                    retry_after_seconds=None,
                    retry_at_ms=None,
                )
                return FinancialAnalysisResult(
                    organization_name=organization_name,
                    success=False,
                    error=str(exc),
                    raw_response={},
                    execution_id="",
                    model_used="",
                    processing_metadata=self._build_processing_metadata(
                        attempt_number, last_error, None
                    ),
                )

        # Todas as tentativas esgotadas
        return FinancialAnalysisResult(
            organization_name=organization_name,
            success=False,
            error=f"Todas as {self._retry_policy.max_attempts} tentativas falharam. {last_error.message if last_error else 'Erro desconhecido'}",
            raw_response={},
            execution_id="",
            model_used="",
            processing_metadata=self._build_processing_metadata(
                self._retry_policy.max_attempts, last_error, None
            ),
        )

    def _extract_analysis_text(self, response: Any) -> Optional[str]:
        """Extrai o texto da análise da resposta do FreeLLM."""
        if not response or not getattr(response, "choices", None):
            return None
        choice = response.choices[0]
        message = getattr(choice, "message", None)
        if message is None:
            return None
        content = getattr(message, "content", None)
        return str(content) if content else None

    def _sanitize_response(self, response: Any) -> Dict[str, Any]:
        """Sanitiza a resposta bruta para serialização."""
        if response is None:
            return {}
        if hasattr(response, "model_dump"):
            return response.model_dump(by_alias=True, exclude_none=True)
        return {"raw": str(response)}

    def _error_to_dict(self, exc: FreeLLMError) -> Dict[str, Any]:
        """Converte exceção FreeLLM em dicionário."""
        return {
            "message": exc.message,
            "type": exc.error_type or "",
            "code": exc.code or "",
            "execution_id": exc.execution_id or "",
            "retry_after_seconds": exc.retry_after_seconds,
            "retry_at_ms": exc.retry_at_ms,
        }

    def _build_processing_metadata(
        self,
        attempt_number: int,
        error: Optional[FreeLLMError],
        response: Optional[Any],
    ) -> Dict[str, Any]:
        """Constrói metadados de processamento."""
        return {
            "attempt": attempt_number,
            "max_attempts": self._retry_policy.max_attempts,
            "error_type": error.error_type if error else None,
            "error_code": error.code if error else None,
            "retry_after_seconds": error.retry_after_seconds if error else None,
            "gateway_exhausted": is_gateway_exhausted(error) if error else False,
        }
