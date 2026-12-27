from __future__ import annotations

import asyncio
import logging
from typing import Any

from .finance_api_client import FinanceService
from .freellm_integration import FinancialAnalysisFreeLLMIntegration
from .natural_language_transformer import NaturalLanguageTransformer
from .organization_orchestrator import OrganizationOrchestrator
from .prompt_construction import PromptConstructionService

logger = logging.getLogger("fastbi.finance_pipeline")


class FinancialAnalysisPipelineRunner:
    def __init__(self, poll_interval_seconds: float = 60.0, narratives_service: Any | None = None) -> None:
        self._poll_interval_seconds = poll_interval_seconds
        self._running = False
        self._narratives_service = narratives_service

    async def run_once(self) -> list[dict[str, Any]]:
        finance_service = FinanceService()
        transformer = NaturalLanguageTransformer()
        try:
            token = await finance_service.client._get_new_token()
            logger.info("finance_pipeline_token_acquired token_preview=%s...", (token[:12] if token else ""))
        except Exception as exc:
            logger.warning("finance_pipeline_token_prefetch_failed error=%s", exc)
        organizations = await finance_service.fetch_all_organizations()
        logger.info("finance_pipeline_organizations_found count=%s", len(organizations))
        results: list[dict[str, Any]] = []
        for org in organizations:
            org_name = org.organization_name
            try:
                financial_payload: dict[str, Any] = {}
                finance_endpoints = [
                    ("period_comparison", "/api/v1/ai/financial/period-comparison", {"period1_days": "90", "period2_days": "90"}),
                    ("cogs_breakdown", "/api/v1/ai/financial/cogs-breakdown", {}),
                    ("margin_by_dimension", "/api/v1/ai/financial/margin-by-dimension", {"dimension": "product"}),
                    ("margin_leaks", "/api/v1/ai/financial/margin-leaks", {}),
                    ("channel_profitability", "/api/v1/ai/financial/channel-profitability", {"lookback_days": "90"}),
                    ("cashflows", "/api/v1/analytics/cashflows", {}),
                    ("revenue_insights", "/api/v1/analytics/revenue-insights", {}),
                    ("revenue_executive", "/api/v1/reports/revenue/executive", {}),
                ]
                for key, endpoint, params in finance_endpoints:
                    try:
                        data = await finance_service.fetch_financial_data(
                            organization_name=org_name,
                            endpoint=endpoint,
                            params=params,
                        )
                        if data:
                            financial_payload[key] = data
                            logger.info("finance_pipeline_financial_data_received organization=%s endpoint=%s", org_name, key)
                    except Exception as fetch_exc:
                        logger.warning("finance_pipeline_financial_fetch_failed organization=%s endpoint=%s error=%s", org_name, key, fetch_exc)
                if not financial_payload:
                    logger.info("finance_pipeline_no_data organization=%s", org_name)
                    continue
                prompt = PromptConstructionService.construct_prompt(
                    organization_name=org_name,
                    financial_data=financial_payload,
                    purpose="performance_position",
                    period="2024",
                    additional_instructions="Escreva como um consultor financeiro humano, com contexto de negócio, linguagem natural e recomendações práticas. Cite os números disponíveis.",
                )
                freellm_integration = FinancialAnalysisFreeLLMIntegration()
                analysis_result = await freellm_integration.submit_analysis(
                    prompt=prompt,
                    organization_name=org_name,
                )
                nl_result = transformer.transform(
                    raw_response=analysis_result.raw_response or {"analysis_text": analysis_result.analysis_text},
                    organization_name=org_name,
                    financial_data=financial_payload,
                )
                logger.info(
                    "finance_pipeline_analysis_completed organization=%s success=%s sections=%s",
                    org_name,
                    analysis_result.success,
                    len(nl_result.sections),
                )
                logger.info("finance_pipeline_narrative organization=%s text=%s", org_name, (nl_result.overall_assessment or "")[:500])
                if self._narratives_service is not None:
                    try:
                        await self._narratives_service.save_narrative(
                            organization_name=org_name,
                            period_label="2024",
                            purpose="performance_position",
                            status="COMPLETED" if analysis_result.success else "FAILED",
                            overall_assessment=nl_result.overall_assessment,
                            analysis_text=analysis_result.analysis_text,
                            sections=[s.model_dump() for s in nl_result.sections],
                            financial_data=financial_payload,
                            prompt_context={
                                "system_role": prompt.system_role,
                                "user_prompt": prompt.user_prompt,
                                "organization_context": prompt.organization_context,
                                "metadata": prompt.metadata,
                            },
                            raw_response=analysis_result.raw_response,
                            model_name=((analysis_result.raw_response or {}).get("model") if isinstance(analysis_result.raw_response, dict) else None),
                            source="finance_pipeline",
                            error_message=getattr(analysis_result, "error", None),
                        )
                        logger.info("finance_pipeline_narrative_persisted organization=%s", org_name)
                    except Exception as persist_exc:
                        logger.warning("finance_pipeline_narrative_persist_failed organization=%s error=%s", org_name, persist_exc)
                results.append(
                    {
                        "organization": org_name,
                        "success": analysis_result.success,
                        "analysis_text": analysis_result.analysis_text,
                        "natural_language": nl_result.overall_assessment,
                        "sections": [s.model_dump() for s in nl_result.sections],
                    }
                )
            except Exception as exc:
                logger.error("finance_pipeline_organization_failed organization=%s error=%s", org_name, exc, exc_info=True)
        return results

    async def run_forever(self) -> None:
        self._running = True
        logger.info("finance_pipeline_loop_started interval_seconds=%s", self._poll_interval_seconds)
        while self._running:
            try:
                results = await self.run_once()
                logger.info("finance_pipeline_cycle_completed results=%s", len(results))
            except Exception as exc:
                logger.error("finance_pipeline_cycle_failed error=%s", exc, exc_info=True)
            await asyncio.sleep(self._poll_interval_seconds)

    def stop(self) -> None:
        self._running = False
