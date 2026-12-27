from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class FinanceAPISettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    base_url: str = Field(default="http://localhost:5065", alias="OAUTH_API_BASE_URL")
    auth_token_url: str = Field(default="", alias="FINANCE_AUTH_TOKEN_URL")
    client_id: str = Field(default="", alias="CLIENT_ID_1")
    client_secret: str = Field(default="", alias="SECRET_1")
    timeout_seconds: float = Field(default=30.0, ge=1)
    command_timeout_seconds: float = Field(default=60.0, ge=1)
    max_token_retries: int = Field(default=3, ge=1)


class FinanceError(Exception):
    def __init__(self, message: str, type: str = "api_error", code: Optional[str] = None, status_code: Optional[int] = None):
        super().__init__(message)
        self.message = message
        self.type = type
        self.code = code
        self.status_code = status_code


class FinanceErrorPayload(BaseModel):
    message: str
    type: str
    code: Optional[str] = None
    status_code: Optional[int] = None


class Organization(BaseModel):
    organization_name: str = Field(alias="name")
    organization_id: Optional[str] = Field(default=None, alias="id")
    metadata: Dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True, "extra": "allow"}


class OrganizationsListResponse(BaseModel):
    organizations: List[Organization] = Field(default_factory=list)
    total_count: int = 0
    page: int = 1
    page_size: int = 100
    total_pages: int = 0

    model_config = {"populate_by_name": True, "extra": "allow"}


class FinancialDataPoint(BaseModel):
    account_name: str
    account_code: Optional[str] = None
    value: float
    currency: str
    period: str
    date: Optional[str] = None


class FinancialStatement(BaseModel):
    statement_type: str  # e.g., "balance_sheet", "income_statement", "cash_flow"
    period: str
    data: List[FinancialDataPoint]
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict)


class FinanceAPIResponse(BaseModel):
    success: bool
    data: Optional[Any] = None
    error: Optional[FinanceErrorPayload] = None
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict)


class FinanceAPIClient:
    """Cliente para a Finance API do FastBI Go backend com autenticação JWT por chamada."""

    def __init__(self, settings: FinanceAPISettings | None = None) -> None:
        self._settings = settings or FinanceAPISettings()  # type: ignore[call-arg]
        self._client = httpx.AsyncClient(
            base_url=self._settings.base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout=self._settings.timeout_seconds),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=5),
        )
        self._token: Optional[str] = None
        self._token_timestamp: Optional[float] = None

    async def __aenter__(self) -> "FinanceAPIClient":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self._client.aclose()

    async def _get_new_token(self) -> str:
        """Obtém um novo token JWT via POST /api/v1/auth/token (novo token a cada chamada)."""
        base = self._settings.base_url.rstrip("/")
        token_url = self._settings.auth_token_url or f"{base}/api/v1/auth/token"
        payload = {
            "client_id": self._settings.client_id,
            "secret": self._settings.client_secret,
        }
        try:
            response = await self._client.post(
                token_url,
                json=payload,
                timeout=httpx.Timeout(timeout=self._settings.timeout_seconds),
            )
            if response.status_code >= 400:
                raise FinanceError(
                    message=f"Falha ao obter token: HTTP {response.status_code}",
                    type="auth_error",
                    status_code=response.status_code,
                )
            token_data = response.json()
            token = token_data.get("token") or token_data.get("access_token") or ""
            self._token = token
            self._token_timestamp = __import__("time").time()
            return token
        except FinanceError:
            raise
        except Exception as exc:
            raise FinanceError(
                message=f"Erro ao comunicar com endpoint de token: {str(exc)}",
                type="auth_communication_error",
            )

    async def _ensure_valid_token(self) -> str:
        """Garante que há um token válido; se necessário, obtém um novo."""
        # Always get a new token per the requirement: "exige novo token"
        # According to the requirement, a new token is required for each call
        return await self._get_new_token()

    async def _request_with_auth(
        self,
        method: str,
        url: str,
        params: Optional[Dict[str, str]] = None,
        json: Optional[Dict[str, Any]] = None,
    ) -> httpx.Response:
        """Faz uma requisição HTTP com autenticação JWT renovada a cada chamada."""
        token = await self._ensure_valid_token()
        headers = {"Authorization": f"Bearer {token}"}
        kwargs: Dict[str, Any] = {
            "params": params,
            "headers": headers,
            "timeout": httpx.Timeout(timeout=self._settings.timeout_seconds),
        }
        if json is not None:
            kwargs["json"] = json
        response = await self._client.request(method.upper(), url, **kwargs)
        return response

    async def list_organizations(self) -> OrganizationsListResponse:
        """Retrieve all organizations available for financial analysis."""
        base = self._settings.base_url.rstrip("/")
        response = await self._request_with_auth("GET", f"{base}/api/v1/organizations")
        return self._handle_response(response, OrganizationsListResponse)

    async def get_financial_statement(
        self,
        organization_name: str,
        statement_type: str,
        period: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Retrieve a specific financial statement for an organization (new token per call)."""
        params: Dict[str, str] = {"organization_name": organization_name}
        if period:
            params["period"] = period
        base = self._settings.base_url.rstrip("/")
        endpoint_map = {
            "income_statement": "/api/v1/ai/financial/period-comparison",
            "balance_sheet": "/api/v1/ai/financial/margin-by-dimension",
            "cash_flow": "/api/v1/analytics/cashflows",
            "revenue_insights": "/api/v1/analytics/revenue-insights",
            "cogs_breakdown": "/api/v1/ai/financial/cogs-breakdown",
        }
        path = endpoint_map.get(statement_type, "/api/v1/ai/financial/period-comparison")
        response = await self._request_with_auth("GET", f"{base}{path}", params=params)
        return self._handle_response(response)

    async def get_financial_data(
        self,
        organization_name: str,
        endpoint: str,
        params: Optional[Dict[str, str]] = None,
    ) -> Any:
        """Retrieve general financial data via a specific Finance endpoint (new token per call)."""
        base = self._settings.base_url.rstrip("/")
        query = dict(params or {})
        query["organization_name"] = organization_name
        normalized = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        if not normalized.startswith("/api/v1/"):
            normalized = f"/api/v1/ai/financial{normalized}"
        response = await self._request_with_auth("GET", f"{base}{normalized}", params=query)
        return self._handle_response(response)

    def _handle_response(
        self, response: httpx.Response, model: type[BaseModel] | None = None
    ) -> Any:
        try:
            body = response.json()
        except Exception:
            body = {"message": response.text}

        if response.status_code >= 400:
            error = body.get("error") if isinstance(body, dict) else None
            if isinstance(error, dict):
                message = str(error.get("message") or f"HTTP {response.status_code}")
                err_type = str(error.get("type") or "api_error")
                code = error.get("code")
            else:
                message = str((body or {}).get("message") or f"HTTP {response.status_code}") if isinstance(body, dict) else f"HTTP {response.status_code}"
                err_type = "api_error"
                code = None
            raise FinanceError(message=message, type=err_type, code=code, status_code=response.status_code)

        if model is None:
            return body
        if isinstance(body, dict) and "data" in body and isinstance(body["data"], (dict, list)):
            try:
                return model.model_validate(body["data"])
            except Exception:
                pass
        return model.model_validate(body)


class FinanceService:
    """Serviço principal de integração com a Finance API."""

    def __init__(self, client: FinanceAPIClient | None = None) -> None:
        self._client = client or FinanceAPIClient()

    @property
    def client(self) -> FinanceAPIClient:
        return self._client

    async def fetch_all_organizations(self) -> List[Organization]:
        """Busca todas as organizações disponíveis."""
        response = await self.client.list_organizations()
        return response.organizations

    async def fetch_financial_statement(
        self,
        organization_name: str,
        statement_type: str,
        period: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Busca um demonstrativo financeiro para uma organização."""
        return await self.client.get_financial_statement(
            organization_name=organization_name,
            statement_type=statement_type,
            period=period,
        )

    async def fetch_financial_data(
        self,
        organization_name: str,
        endpoint: str,
        params: Optional[Dict[str, str]] = None,
    ) -> Any:
        """Busca dados financeiros de um endpoint Finance para uma organização."""
        return await self.client.get_financial_data(
            organization_name=organization_name,
            endpoint=endpoint,
            params=params,
        )

    async def fetch_organization_data(
        self,
        organization_name: str,
        endpoint: str,
        params: Optional[Dict[str, str]] = None,
    ) -> Any:
        """Busca dados financeiros de uma organização via endpoint específico."""
        return await self.client.get_financial_data(
            organization_name=organization_name,
            endpoint=endpoint,
            params=params,
        )
