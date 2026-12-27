from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from .finance_api_client import Organization, FinanceService, FinancialStatement


class OrganizationAnalysisContext(BaseModel):
    organization_name: str
    organization_id: Optional[str] = None
    analysis_scope: Literal["single", "group"] = "single"
    included_metrics: Optional[List[str]] = None
    excluded_metrics: Optional[List[str]] = None


class OrganizationAnalysisResult(BaseModel):
    organization_name: str
    success: bool
    financial_data: Optional[FinancialStatement] = None
    error: Optional[str] = None
    analysis_timestamp: str


class OrganizationOrchestrator:
    """Orquestrador que gerencia a análise financeira por organização com isolamento total."""

    def __init__(self, finance_service: FinanceService, max_concurrent: int = 5) -> None:
        self._finance_service = finance_service
        self._max_concurrent = max_concurrent
        self._active_analyses: Dict[str, bool] = {}

    async def analyze_organization(
        self,
        organization_name: str,
        statement_type: str,
        period: Optional[str] = None,
        **kwargs: Any,
    ) -> OrganizationAnalysisResult:
        """Analisa uma organização específica com isolamento completo."""
        if organization_name in self._active_analyses:
            return OrganizationAnalysisResult(
                organization_name=organization_name,
                success=False,
                error=f"Análise já em andamento para organização: {organization_name}",
            )

        self._active_analyses[organization_name] = True
        try:
            financial_data = await self._finance_service.fetch_financial_statement(
                organization_name=organization_name,
                statement_type=statement_type,
                period=period,
            )

            return OrganizationAnalysisResult(
                organization_name=organization_name,
                success=True,
                financial_data=financial_data,
            )
        except Exception as exc:
            return OrganizationAnalysisResult(
                organization_name=organization_name,
                success=False,
                error=str(exc),
            )
        finally:
            self._active_analyses.pop(organization_name, None)

    async def analyze_all_organizations(
        self,
        statement_type: str,
        period: Optional[str] = None,
        concurrency: Optional[int] = None,
        **kwargs: Any,
    ) -> List[OrganizationAnalysisResult]:
        """Analisa todas as organizações com controle de concorrência."""
        concurrency = concurrency or self._max_concurrent
        organizations = await self._finance_service.fetch_all_organizations()

        results: List[OrganizationAnalysisResult] = []
        semaphore = asyncio.Semaphore(concurrency)

        async def _analyze_with_semaphore(org: Organization) -> OrganizationAnalysisResult:
            async with semaphore:
                return await self.analyze_organization(
                    organization_name=org.organization_name,
                    statement_type=statement_type,
                    period=period,
                )

        tasks = [_analyze_with_semaphore(org) for org in organizations]
        results = await asyncio.gather(*tasks, return_exceptions=False)
        return results

    def get_active_analyses(self) -> Dict[str, bool]:
        """Retorna quais organizações têm análises em andamento."""
        return dict(self._active_analyses)
