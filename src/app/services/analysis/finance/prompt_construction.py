from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class FinancialAnalysisPurpose:
    performance_position = "performance_position"
    trend_analysis = "trend_analysis"
    risk_assessment = "risk_assessment"
    opportunity_identification = "opportunity_identification"
    custom = "custom"


class FinancialAnalysisScope(BaseModel):
    organization_name: str
    purpose: str = FinancialAnalysisPurpose.custom
    period: Optional[str] = None
    metrics: Optional[List[str]] = None
    include_conclusions: bool = True
    include_recommendations: bool = True


class FinancialAnalysisPrompt(BaseModel):
    system_role: str = Field(
        default="Você é um Analista Sênior de Finanças corporativas especializado em avaliar o desempenho e a posição financeira de organizações."
    )
    user_prompt: str
    financial_data: Dict[str, Any] = Field(default_factory=dict)
    organization_context: Dict[str, Any] = Field(default_factory=dict)
    analysis_instructions: Optional[str] = None
    expected_structure: Optional[Dict[str, Any]] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

    model_config = {"extra": "allow"}


class PromptConstructionService:
    @staticmethod
    def build_system_role() -> str:
        return "Você é um Analista Sênior de Finanças corporativas especializado em avaliar o desempenho e a posição financeira de organizações."

    @staticmethod
    def build_user_prompt(
        organization_name: str,
        financial_data: Dict[str, Any],
        purpose: str = FinancialAnalysisPurpose.custom,
        period: Optional[str] = None,
        additional_instructions: Optional[str] = None,
    ) -> str:
        period_text = f"Período: {period}" if period else "Período: não especificado."
        try:
            data_json = json.dumps(financial_data, ensure_ascii=False, default=str)[:12000]
        except Exception:
            data_json = str(financial_data)[:12000]
        return f"""
Analise os dados financeiros reais da organização '{organization_name}'.

{period_text}
Objetivo da análise: {purpose}

Dados financeiros (JSON):
{data_json}

Instruções adicionais: {additional_instructions if additional_instructions else 'Nenhuma.'}

Com base exclusivamente nesses dados:
1. Avalie desempenho e posição financeira.
2. Identifique tendências, riscos e oportunidades.
3. Aponte pontos fortes/fracos e variações relevantes.
4. Dê conclusões suportadas pelos dados.
5. Indique limitações/dados ausentes sem inventar números.
""".strip()

    @classmethod
    def construct_prompt(
        cls,
        organization_name: str,
        financial_data: Dict[str, Any],
        purpose: str = FinancialAnalysisPurpose.custom,
        period: Optional[str] = None,
        additional_instructions: Optional[str] = None,
    ) -> FinancialAnalysisPrompt:
        user_prompt = cls.build_user_prompt(
            organization_name=organization_name,
            financial_data=financial_data,
            purpose=purpose,
            period=period,
            additional_instructions=additional_instructions,
        )
        return FinancialAnalysisPrompt(
            user_prompt=user_prompt,
            financial_data=financial_data,
            organization_context={
                "organization_name": organization_name,
                "purpose": purpose,
                "period": period,
            },
        )
