from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from app.schemas import (
    ChatCompletionResponse,
    FreeLLMErrorResponse,
    HealthResponse,
    HTTPErrorResponse,
    InvalidOperationTransitionErrorResponse,
    ModelsListResponse,
    NarrativeListResponse,
    NarrativeResponse,
    OperationAlreadyExistsErrorResponse,
    OperationAttemptListResponse,
    OperationConcurrencyLimitErrorResponse,
    OperationListResponse,
    OperationNotFoundErrorResponse,
    OperationValidationErrorResponse,
    OperationalProfileResponse,
    ReadyResponse,
    ReadyUnavailableResponse,
    RequestValidationErrorResponse,
)
from app.services import (
    AIFinanceNarrativesService,
    AIGatewayFallbackRecoveryService,
    AIOperationAttemptsService,
    AIOperationRecoveryService,
    AIOperationsService,
    Database,
    DatabaseSettings,
)
from freellm.analysis import OPERATIONAL_PROFILE
from freellm.client import FreeLLMClient
from freellm.config import FreeLLMSettings
from freellm.errors import (
    FreeLLMError,
    FreeLLMServerError,
)
from freellm.models import ChatCompletionRequest
from freellm.operations import (
    AIOperation,
    InvalidOperationTransitionError,
    OperationActionRequest,
    OperationAlreadyExistsError,
    OperationCompleteRequest,
    OperationConcurrencyLimitError,
    OperationCreateRequest,
    OperationFailRequest,
    OperationManager,
    OperationNotFoundError,
    OperationState,
    OperationTransitionRequest,
    OperationValidationError,
)
from freellm.operations_config import AIOperationsSettings
from freellm.recovery import RetryPolicy, RetryPolicySettings

logger = logging.getLogger("fastbi.freellm")


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def load_settings() -> FreeLLMSettings | None:
    try:
        return FreeLLMSettings()  # type: ignore[call-arg]
    except Exception as exc:
        logger.warning("freellm_settings_not_loaded error=%s", exc)
        return None


def load_operations_settings() -> AIOperationsSettings:
    try:
        return AIOperationsSettings()  
    except Exception as exc:
        logger.warning("ai_operations_settings_not_loaded error=%s", exc)
        return AIOperationsSettings(max_concurrent=0)


def load_database_settings() -> DatabaseSettings | None:
    try:
        return DatabaseSettings()  
    except Exception as exc:
        logger.warning("database_settings_not_loaded error=%s", exc)
        return None


def load_recovery_policy() -> RetryPolicy:
    try:
        return RetryPolicy.from_settings(RetryPolicySettings())  # type: ignore[call-arg]
    except Exception as exc:
        logger.warning("recovery_settings_not_loaded error=%s", exc)
        return RetryPolicy()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = load_settings()
    app.state.settings = settings
    app.state.freellm_client = FreeLLMClient(settings=settings) if settings else None
    operations_settings = load_operations_settings()
    max_concurrent = operations_settings.max_concurrent or None
    recovery_policy = load_recovery_policy()
    app.state.recovery_policy = recovery_policy
    database_settings = load_database_settings()
    database: Database | None = None
    operations: OperationManager | AIOperationsService | None = None
    attempts_service = AIOperationAttemptsService()
    if database_settings is not None:
        database = Database(database_settings)
        try:
            await database.connect()
            operations = AIOperationsService(database, max_concurrent=max_concurrent)
            attempts_service = AIOperationAttemptsService(database)
            logger.info(
                "ai_operation_service_initialized storage=postgres max_concurrent=%s",
                max_concurrent or "unlimited",
            )
        except Exception as exc:
            logger.warning(
                "ai_operation_service_db_unavailable fallback=memory error=%s", exc
            )
            try:
                await database.close()
            except Exception:
                pass
            database = None
            operations = None
    if operations is None:
        operations = OperationManager(max_concurrent=max_concurrent)
        logger.info(
            "ai_operation_manager_initialized storage=memory max_concurrent=%s",
            max_concurrent or "unlimited",
        )
    app.state.operations = operations
    app.state.attempts_service = attempts_service
    app.state.memory_attempts_service = AIOperationAttemptsService()
    app.state.database = database
    if settings:
        logger.info("freellm_client_initialized base_url=%s", settings.base_url)
    else:
        logger.warning("freellm_client_not_initialized_missing_settings")
    finance_pipeline_task: asyncio.Task[Any] | None = None
    finance_pipeline_runner: Any | None = None
    if "PYTEST_CURRENT_TEST" not in os.environ:
        try:
            from app.services.analysis.finance.pipeline_runner import FinancialAnalysisPipelineRunner
            from app.services.ai_finance_narratives_service import AIFinanceNarrativesService

            narratives_service = None
            if database is not None:
                narratives_service = AIFinanceNarrativesService(database)
                app.state.finance_narratives_service = narratives_service
            finance_pipeline_runner = FinancialAnalysisPipelineRunner(narratives_service=narratives_service)
            finance_pipeline_task = asyncio.create_task(finance_pipeline_runner.run_forever())
            app.state.finance_pipeline_runner = finance_pipeline_runner
            app.state.finance_pipeline_task = finance_pipeline_task
            logger.info("finance_pipeline_started persistence=%s", "postgres" if narratives_service is not None else "disabled")
        except Exception as exc:
            logger.warning("finance_pipeline_not_started error=%s", exc)
    finance_migration_task: asyncio.Task[Any] | None = None
    if "PYTEST_CURRENT_TEST" not in os.environ:
        try:
            from app.workers.ai_finance_analysis_mig import (
                AIFinanceNarrativesMigrationWorker,
                GoDatabaseSettings,
            )

            go_database = Database(GoDatabaseSettings())
            await go_database.connect()
            app.state.go_database = go_database
            if database is not None:
                migration_worker = AIFinanceNarrativesMigrationWorker(database, go_database)
                finance_migration_task = asyncio.create_task(migration_worker.run_forever())
                app.state.finance_migration_worker = migration_worker
                app.state.finance_migration_task = finance_migration_task
                logger.info("finance_narratives_migration_worker_started")
            else:
                logger.warning(
                    "finance_narratives_migration_worker_not_started error=source_database_unavailable"
                )
        except Exception as exc:
            logger.warning(
                "finance_narratives_migration_worker_not_started error=%s", exc
            )
    try:
        yield
    finally:
        active_migration_worker = getattr(app.state, "finance_migration_worker", None)
        if active_migration_worker is not None:
            try:
                active_migration_worker.stop()
            except Exception:
                pass
        active_migration_task = getattr(app.state, "finance_migration_task", None)
        if active_migration_task is not None:
            active_migration_task.cancel()
            try:
                await active_migration_task
            except (asyncio.CancelledError, Exception):
                pass
        active_go_database: Database | None = getattr(app.state, "go_database", None)
        if active_go_database is not None:
            await active_go_database.close()
            logger.info("go_database_pool_closed")
        active_pipeline_runner = getattr(app.state, "finance_pipeline_runner", None)
        if active_pipeline_runner is not None:
            try:
                active_pipeline_runner.stop()
            except Exception:
                pass
        active_pipeline_task = getattr(app.state, "finance_pipeline_task", None)
        if active_pipeline_task is not None:
            active_pipeline_task.cancel()
            try:
                await active_pipeline_task
            except Exception:
                pass
        client: FreeLLMClient | None = getattr(app.state, "freellm_client", None)
        if client is not None:
            await client.close()
            logger.info("freellm_client_closed")
        active_database: Database | None = getattr(app.state, "database", None)
        if active_database is not None:
            await active_database.close()
            logger.info("database_pool_closed")


app = FastAPI(
    title="FastBI AI Operational Layer - FreeLLM Integration",
    version="0.1.0",
    description="Camada de integração/análise operacional do FreeLLM API para o FastBI.",
    lifespan=lifespan,
)

FREELM_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": FreeLLMErrorResponse, "description": "Invalid request"},
    401: {"model": FreeLLMErrorResponse, "description": "Authentication failed"},
    403: {"model": FreeLLMErrorResponse, "description": "Forbidden"},
    404: {"model": FreeLLMErrorResponse, "description": "Model not found"},
    409: {"model": FreeLLMErrorResponse, "description": "Idempotency key conflict"},
    413: {"model": FreeLLMErrorResponse, "description": "Context length exceeded"},
    429: {"model": FreeLLMErrorResponse, "description": "Rate limited or quota exhausted"},
    500: {"model": FreeLLMErrorResponse, "description": "FreeLLM internal error"},
    502: {"model": FreeLLMErrorResponse, "description": "Upstream provider error"},
    503: {
        "model": FreeLLMErrorResponse | HTTPErrorResponse,
        "description": "FreeLLM unavailable or client not configured",
    },
    504: {"model": FreeLLMErrorResponse, "description": "FreeLLM gateway timeout"},
}

MODELS_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: FREELM_ERROR_RESPONSES[401],
    429: FREELM_ERROR_RESPONSES[429],
    500: FREELM_ERROR_RESPONSES[500],
    502: FREELM_ERROR_RESPONSES[502],
    503: FREELM_ERROR_RESPONSES[503],
    504: FREELM_ERROR_RESPONSES[504],
}

CHAT_COMPLETION_RESPONSES: dict[int | str, dict[str, Any]] = {
    **FREELM_ERROR_RESPONSES,
    429: {
        "model": FreeLLMErrorResponse | OperationConcurrencyLimitErrorResponse,
        "description": "Rate limited or operation concurrency limit exceeded",
    },
}

OPERATION_NOT_FOUND_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {
        "model": OperationNotFoundErrorResponse,
        "description": "Operation not found",
    }
}

OPERATION_CREATE_RESPONSES: dict[int | str, dict[str, Any]] = {
    409: {
        "model": OperationAlreadyExistsErrorResponse,
        "description": "Operation already exists",
    },
    429: {
        "model": OperationConcurrencyLimitErrorResponse,
        "description": "Concurrent operation limit exceeded",
    },
}

OPERATION_ACTION_RESPONSES: dict[int | str, dict[str, Any]] = {
    **OPERATION_NOT_FOUND_RESPONSES,
    409: {
        "model": InvalidOperationTransitionErrorResponse,
        "description": "Invalid operation state transition",
    },
}

OPERATION_TRANSITION_RESPONSES: dict[int | str, dict[str, Any]] = {
    **OPERATION_ACTION_RESPONSES,
    422: {
        "model": OperationValidationErrorResponse | RequestValidationErrorResponse,
        "description": "Invalid request or result validation failed",
    },
}


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = request_id
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("unhandled_error request_id=%s path=%s", request_id, request.url.path)
        raise
    duration_ms = (time.perf_counter() - started) * 1000
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Response-Time-Ms"] = f"{duration_ms:.2f}"
    logger.info(
        "request_completed method=%s path=%s status=%s duration_ms=%.2f request_id=%s",
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
        request_id,
    )
    return response


@app.exception_handler(FreeLLMError)
async def freellm_error_handler(request: Request, exc: FreeLLMError) -> JSONResponse:
    status = exc.status_code or 502
    request_id = getattr(request.state, "request_id", None)
    payload = {
        "error": {
            "message": exc.message,
            "type": exc.error_type or "freellm_error",
            "code": exc.code,
            "execution_id": exc.execution_id,
            "retry_after_seconds": exc.retry_after_seconds,
            "retry_at_ms": exc.retry_at_ms,
            "request_id": request_id,
        }
    }
    headers: dict[str, str] = {}
    if exc.retry_after_seconds is not None:
        headers["Retry-After"] = str(max(0, int(exc.retry_after_seconds)))
    if request_id:
        headers["X-Request-ID"] = request_id
    operation_id = getattr(request.state, "operation_id", None)
    if operation_id:
        headers["X-Operation-ID"] = operation_id
    return JSONResponse(status_code=status, content=payload, headers=headers or None)


def get_client(request: Request) -> FreeLLMClient:
    client = getattr(request.app.state, "freellm_client", None)
    if client is None:
        raise HTTPException(status_code=503, detail="FreeLLM client não configurado (verifique FREELLM_BASE_URL/FREELLM_API_KEY)")
    return client


def get_operation_manager(request: Request) -> OperationManager | AIOperationsService:
    manager = getattr(request.app.state, "operations", None)
    if manager is None:
        manager = OperationManager()
        request.app.state.operations = manager
    return manager


def get_finance_narratives_service(request: Request) -> AIFinanceNarrativesService:
    service = getattr(request.app.state, "finance_narratives_service", None)
    if service is not None:
        return service
    database = getattr(request.app.state, "database", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail="Banco de dados não configurado para consulta de narrativas",
        )
    service = AIFinanceNarrativesService(database)
    request.app.state.finance_narratives_service = service
    return service


def get_attempts_service(
    request: Request,
    operations: OperationManager | AIOperationsService = Depends(get_operation_manager),
) -> AIOperationAttemptsService:
    if isinstance(operations, AIOperationsService):
        service = getattr(request.app.state, "attempts_service", None)
        if service is not None:
            return service
    service = getattr(request.app.state, "memory_attempts_service", None)
    if service is None:
        service = AIOperationAttemptsService()
        request.app.state.memory_attempts_service = service
    return service


def get_recovery_service(
    request: Request,
    operations: OperationManager | AIOperationsService = Depends(get_operation_manager),
    attempts: AIOperationAttemptsService = Depends(get_attempts_service),
) -> AIGatewayFallbackRecoveryService:
    policy = getattr(request.app.state, "recovery_policy", None) or RetryPolicy()
    return AIGatewayFallbackRecoveryService(
        operations,
        policy=policy,
        attempts=attempts,
    )


def validate_chat_completion_result(result: dict) -> bool:
    if not isinstance(result, dict):
        raise OperationValidationError("Resposta do FreeLLM inválida: esperado objeto JSON.")
    choices = result.get("choices")
    if not isinstance(choices, list) or not choices:
        raise OperationValidationError("Resposta do FreeLLM inválida: sem choices.")
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if isinstance(message, dict) and (
            message.get("content") is not None or message.get("reasoning") is not None
        ):
            return True
    raise OperationValidationError("Resposta do FreeLLM inválida: sem conteúdo na mensagem.")


@app.exception_handler(OperationNotFoundError)
async def operation_not_found_handler(request: Request, exc: OperationNotFoundError) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={
            "error": {
                "message": exc.message,
                "type": "operation_not_found",
                "operation_id": exc.context.get("operation_id"),
            }
        },
    )


@app.exception_handler(OperationAlreadyExistsError)
async def operation_already_exists_handler(
    request: Request, exc: OperationAlreadyExistsError
) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "error": {
                "message": exc.message,
                "type": "operation_already_exists",
                "operation_id": exc.context.get("operation_id"),
            }
        },
    )


@app.exception_handler(InvalidOperationTransitionError)
async def invalid_operation_transition_handler(
    request: Request, exc: InvalidOperationTransitionError
) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "error": {
                "message": exc.message,
                "type": "invalid_operation_transition",
                "operation_id": exc.operation_id,
                "from_state": exc.from_state.value,
                "to_state": exc.to_state.value,
                "allowed_states": exc.allowed_states,
            }
        },
    )


@app.exception_handler(OperationValidationError)
async def operation_validation_error_handler(
    request: Request, exc: OperationValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "message": exc.message,
                "type": "operation_result_validation_failed",
                "operation_id": exc.operation_id,
                "reason": exc.reason,
            }
        },
    )


@app.exception_handler(OperationConcurrencyLimitError)
async def operation_concurrency_limit_handler(
    request: Request, exc: OperationConcurrencyLimitError
) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "error": {
                "message": exc.message,
                "type": "operation_concurrency_limit_exceeded",
                "limit": exc.limit,
                "active": exc.active,
            }
        },
    )


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse()


@app.get(
    "/ready",
    response_model=ReadyResponse,
    responses={503: {"model": ReadyUnavailableResponse, "description": "Service not ready"}},
)
async def ready(request: Request) -> JSONResponse:
    client = getattr(request.app.state, "freellm_client", None)
    if client is None:
        return JSONResponse(status_code=503, content={"status": "not_configured"})
    try:
        await client.list_models()
        return JSONResponse(status_code=200, content={"status": "ready"})
    except FreeLLMError as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "reason": exc.message, "type": exc.error_type, "code": exc.code},
        )


@app.get("/freellm/operational-profile", response_model=OperationalProfileResponse)
async def operational_profile() -> OperationalProfileResponse:
    return OperationalProfileResponse.model_validate(OPERATIONAL_PROFILE)


@app.get(
    "/freellm/models",
    response_model=ModelsListResponse,
    responses=MODELS_ERROR_RESPONSES,
)
async def list_models(client: FreeLLMClient = Depends(get_client)) -> ModelsListResponse:
    return ModelsListResponse.model_validate(await client.list_models())


@app.post(
    "/ai/operations",
    status_code=201,
    response_model=AIOperation,
    responses=OPERATION_CREATE_RESPONSES,
)
async def create_ai_operation(
    payload: OperationCreateRequest,
    manager: OperationManager = Depends(get_operation_manager),
) -> AIOperation:
    return await manager.create(
        request_id=payload.request_id,
        metadata=payload.metadata,
        initial_state=payload.initial_state,
    )


@app.get("/ai/operations", response_model=OperationListResponse)
async def list_ai_operations(
    state: OperationState | None = Query(default=None),
    active_only: bool = Query(default=False),
    manager: OperationManager = Depends(get_operation_manager),
) -> OperationListResponse:
    operations = await manager.list_operations(
        states=[state] if state else None,
        active_only=active_only,
    )
    return OperationListResponse(operations=operations, count=len(operations))


@app.get("/ai/operations/active", response_model=OperationListResponse)
async def list_active_ai_operations(
    manager: OperationManager = Depends(get_operation_manager),
) -> OperationListResponse:
    operations = await manager.list_active()
    return OperationListResponse(operations=operations, count=len(operations))


@app.get(
    "/ai/operations/{operation_id}",
    response_model=AIOperation,
    responses=OPERATION_NOT_FOUND_RESPONSES,
)
async def get_ai_operation(
    operation_id: str,
    manager: OperationManager = Depends(get_operation_manager),
) -> AIOperation:
    return await manager.get(operation_id)


@app.get(
    "/ai/operations/{operation_id}/attempts",
    response_model=OperationAttemptListResponse,
    responses=OPERATION_NOT_FOUND_RESPONSES,
)
async def list_ai_operation_attempts(
    operation_id: str,
    manager: OperationManager = Depends(get_operation_manager),
    attempts: AIOperationAttemptsService = Depends(get_attempts_service),
) -> OperationAttemptListResponse:
    await manager.get(operation_id)
    records = await attempts.list_attempts(operation_id)
    return OperationAttemptListResponse(
        operation_id=operation_id,
        attempts=records,
        count=len(records),
    )


@app.post(
    "/ai/operations/{operation_id}/transition",
    response_model=AIOperation,
    responses=OPERATION_TRANSITION_RESPONSES,
)
async def transition_ai_operation(
    operation_id: str,
    payload: OperationTransitionRequest,
    manager: OperationManager = Depends(get_operation_manager),
) -> AIOperation:
    return await manager.transition(
        operation_id,
        payload.target_state,
        detail=payload.detail,
        result=payload.result,
        error=payload.error,
        metadata=payload.metadata,
    )


@app.post(
    "/ai/operations/{operation_id}/receive",
    response_model=AIOperation,
    responses=OPERATION_ACTION_RESPONSES,
)
async def receive_ai_operation(
    operation_id: str,
    payload: OperationActionRequest | None = None,
    manager: OperationManager = Depends(get_operation_manager),
) -> AIOperation:
    return await manager.receive(operation_id, detail=payload.detail if payload else None)


@app.post(
    "/ai/operations/{operation_id}/processing",
    response_model=AIOperation,
    responses=OPERATION_ACTION_RESPONSES,
)
async def start_ai_operation_processing(
    operation_id: str,
    payload: OperationActionRequest | None = None,
    manager: OperationManager = Depends(get_operation_manager),
) -> AIOperation:
    return await manager.start_processing(
        operation_id, detail=payload.detail if payload else None
    )


@app.post(
    "/ai/operations/{operation_id}/retry",
    response_model=AIOperation,
    responses=OPERATION_ACTION_RESPONSES,
)
async def retry_ai_operation(
    operation_id: str,
    payload: OperationActionRequest | None = None,
    manager: OperationManager = Depends(get_operation_manager),
) -> AIOperation:
    return await manager.retry(operation_id, detail=payload.detail if payload else None)


@app.post(
    "/ai/operations/{operation_id}/complete",
    response_model=AIOperation,
    responses=OPERATION_TRANSITION_RESPONSES,
)
async def complete_ai_operation(
    operation_id: str,
    payload: OperationCompleteRequest,
    manager: OperationManager = Depends(get_operation_manager),
) -> AIOperation:
    return await manager.complete(
        operation_id, payload.result, detail=payload.detail
    )


@app.post(
    "/ai/operations/{operation_id}/fail",
    response_model=AIOperation,
    responses=OPERATION_ACTION_RESPONSES,
)
async def fail_ai_operation(
    operation_id: str,
    payload: OperationFailRequest | None = None,
    manager: OperationManager = Depends(get_operation_manager),
) -> AIOperation:
    return await manager.fail(
        operation_id,
        error=payload.error if payload else None,
        detail=payload.detail if payload else None,
    )


@app.post(
    "/ai/operations/{operation_id}/cancel",
    response_model=AIOperation,
    responses=OPERATION_ACTION_RESPONSES,
)
async def cancel_ai_operation(
    operation_id: str,
    payload: OperationActionRequest | None = None,
    manager: OperationManager = Depends(get_operation_manager),
) -> AIOperation:
    return await manager.cancel(operation_id, detail=payload.detail if payload else None)


@app.get("/narratives/", response_model=NarrativeListResponse)
async def list_narratives(
    organization_name: str | None = Query(default=None),
    period_label: str | None = Query(default=None),
    status: str | None = Query(default=None),
    narratives_service: AIFinanceNarrativesService = Depends(
        get_finance_narratives_service
    ),
) -> NarrativeListResponse:
    narratives = await narratives_service.list_narratives(
        organization_name=organization_name,
        period_label=period_label,
        status=status,
    )
    return NarrativeListResponse(
        narratives=[NarrativeResponse.model_validate(item) for item in narratives],
        count=len(narratives),
    )


@app.post(
    "/freellm/chat/completions",
    response_model=ChatCompletionResponse,
    response_model_by_alias=True,
    response_model_exclude_none=True,
    responses=CHAT_COMPLETION_RESPONSES,
)
async def chat_completions(
    payload: ChatCompletionRequest,
    request: Request,
    response: Response,
    client: FreeLLMClient = Depends(get_client),
    operations: OperationManager = Depends(get_operation_manager),
    recovery: AIOperationRecoveryService = Depends(get_recovery_service),
) -> ChatCompletionResponse:
    request_id = getattr(request.state, "request_id", None)
    operation = await operations.create(
        request_id=request_id,
        metadata={"kind": "chat_completion", "model": payload.model},
        initial_state=OperationState.RECEIVED,
    )
    response.headers["X-Operation-ID"] = operation.operation_id
    request.state.operation_id = operation.operation_id
    try:
        async def call_client() -> Any:
            if isinstance(client, FreeLLMClient):
                return await client.create_chat_completion(
                    payload, request_id=request_id, internal_retries=False
                )
            return await client.create_chat_completion(payload, request_id=request_id)

        await recovery.execute(
            operation.operation_id,
            call_client,
            validator=validate_chat_completion_result,
            serialize=lambda result: result.model_dump(by_alias=True, exclude_none=True),
            detail="resultado validado",
        )
    except OperationValidationError as exc:
        raise FreeLLMServerError(
            message=f"Resposta inválida do FreeLLM: {exc.message}",
            status_code=502,
            error_type="server_error",
            code="invalid_result",
        ) from exc
    completed = await operations.get(operation.operation_id)
    return completed.result
