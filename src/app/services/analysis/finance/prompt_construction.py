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
        default=(
            "Você é um consultor financeiro sênior, especialista em análise corporativa. "
            "Escreve em português natural, claro e humano, como em uma conversa executiva bem fundamentada. "
            "Conecta números ao contexto de negócio, explica impactos práticos e evita tom robótico. "
            "Nunca inventa números; quando faltar dado, deixa isso explícito com transparência."
        )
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
        return (
            "Você é um consultor financeiro sênior, especialista em análise corporativa. "
            "Escreve em português natural, claro e humano, como em uma conversa executiva bem fundamentada. "
            "Conecta números ao contexto de negócio, explica impactos práticos e evita tom robótico. "
            "Nunca inventa números; quando faltar dado, deixa isso explícito com transparência."
        )

    @staticmethod
    def build_user_prompt(
        organization_name: str,
        financial_data: Dict[str, Any],
        purpose: str = FinancialAnalysisPurpose.custom,
        period: Optional[str] = None,
        additional_instructions: Optional[str] = None,
    ) -> str:
        period_text = f"Período analisado: {period}" if period else "Período analisado: não informado."
        try:
            data_json = json.dumps(financial_data, ensure_ascii=False, default=str)[:12000]
        except Exception:
            data_json = str(financial_data)[:12000]
        return f"""
Analise os dados financeiros reais da organização "{organization_name}".

{period_text}
Objetivo da análise: {purpose}

Dados financeiros (JSON):
{data_json}

Instruções adicionais: {additional_instructions if additional_instructions else "Nenhuma."}

Entregue uma análise consultiva, natural e objetiva, em português, com este formato:
1. Panorama geral: leitura executiva do momento financeiro (cite números/datas quando existirem).
2. O que os números mostram: principais achados, comparações e tendências, com significado para o negócio.
3. Pontos de atenção e riscos: riscos concretos baseados nos dados.
4. Oportunidades e próximos passos: recomendações práticas e priorizadas.
5. Limitações dos dados: o que não dá para concluir com o que foi fornecido.

Regras:
- Baseie-se exclusivamente nos dados fornecidos.
- Não invente valores, períodos ou causas não suportadas.
- Use linguagem profissional, humana e direta.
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
