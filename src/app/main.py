from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from freellm.analysis import OPERATIONAL_PROFILE
from freellm.client import FreeLLMClient
from freellm.config import FreeLLMSettings
from freellm.errors import FreeLLMError
from freellm.models import ChatCompletionRequest

logger = logging.getLogger("fastbi.freellm")


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def load_settings() -> FreeLLMSettings | None:
    try:
        return FreeLLMSettings()  # type: ignore[call-arg]
    except Exception as exc:
        logger.warning("freellm_settings_not_loaded error=%s", exc)
        return None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = load_settings()
    app.state.settings = settings
    app.state.freellm_client = FreeLLMClient(settings=settings) if settings else None
    if settings:
        logger.info("freellm_client_initialized base_url=%s", settings.base_url)
    else:
        logger.warning("freellm_client_not_initialized_missing_settings")
    try:
        yield
    finally:
        client: FreeLLMClient | None = getattr(app.state, "freellm_client", None)
        if client is not None:
            await client.close()
            logger.info("freellm_client_closed")


app = FastAPI(
    title="FastBI AI Operational Layer - FreeLLM Integration",
    version="0.1.0",
    description="Camada de integração/análise operacional do FreeLLM API para o FastBI.",
    lifespan=lifespan,
)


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
    return JSONResponse(status_code=status, content=payload, headers=headers or None)


def get_client(request: Request) -> FreeLLMClient:
    client = getattr(request.app.state, "freellm_client", None)
    if client is None:
        raise HTTPException(status_code=503, detail="FreeLLM client não configurado (verifique FREELLM_BASE_URL/FREELLM_API_KEY)")
    return client


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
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


@app.get("/freellm/operational-profile")
async def operational_profile() -> dict:
    return OPERATIONAL_PROFILE


@app.get("/freellm/models")
async def list_models(client: FreeLLMClient = Depends(get_client)) -> dict:
    return await client.list_models()


@app.post("/freellm/chat/completions")
async def chat_completions(
    payload: ChatCompletionRequest,
    request: Request,
    client: FreeLLMClient = Depends(get_client),
) -> dict:
    request_id = getattr(request.state, "request_id", None)
    result = await client.create_chat_completion(payload, request_id=request_id)
    return result.model_dump(by_alias=True, exclude_none=True)
