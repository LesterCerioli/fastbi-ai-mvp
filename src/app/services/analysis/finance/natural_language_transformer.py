from __future__ import annotations

from typing import Any, Dict, List, Optional

import json

from pydantic import BaseModel, Field

from .narrative_graph import generate_consultative_narrative


class FinancialAnalysisSection(BaseModel):
    title: str
    content: str
    order: int
    is_conclusion: bool = False
    is_recommendation: bool = False


class NaturalLanguageTransformResult(BaseModel):
    organization_name: str
    overall_assessment: str
    sections: List[FinancialAnalysisSection] = Field(default_factory=list)
    key_figures: Dict[str, Any] = Field(default_factory=dict)
    limitations: Optional[str] = None
    generated_at: str = Field(default_factory=lambda: __import__("datetime").datetime.now().isoformat())
    confidence: float = Field(default=0.9)


class NaturalLanguageTransformer:
    def transform(
        self,
        raw_response: Dict[str, Any],
        organization_name: str,
        financial_data: Dict[str, Any] | None = None,
    ) -> NaturalLanguageTransformResult:
        analysis_text = self._extract_analysis_text(raw_response)
        if not analysis_text:
            return self._fallback_result(organization_name, "Não foi possível extrair texto da resposta.")
        narrative = generate_consultative_narrative(
            organization_name=organization_name,
            analysis_text=analysis_text,
            financial_data=financial_data or {},
        )
        sections = [
            FinancialAnalysisSection(
                title=s.get("title", "Seção"),
                content=s.get("content", ""),
                order=int(s.get("order", i)),
                is_conclusion="conclus" in str(s.get("title", "")).lower(),
                is_recommendation="recomend" in str(s.get("title", "")).lower(),
            )
            for i, s in enumerate(narrative.get("sections") or [])
        ]
        return NaturalLanguageTransformResult(
            organization_name=organization_name,
            overall_assessment=narrative.get("overall_assessment") or analysis_text[:500],
            sections=sections,
            key_figures={"highlights": narrative.get("key_figures") or []},
            limitations=narrative.get("limitations") or None,
        )

    def _extract_analysis_text(self, raw_response: Dict[str, Any]) -> Optional[str]:
        choices = raw_response.get("choices", [])
        if not choices or not isinstance(choices, list):
            # support direct text payloads
            if isinstance(raw_response, dict):
                for k in ("analysis_text", "text", "content"):
                    v = raw_response.get(k)
                    if isinstance(v, str) and v.strip():
                        return v
            return None
        first = choices[0] or {}
        message = first.get("message", {}) if isinstance(first, dict) else {}
        content = message.get("content") if isinstance(message, dict) else None
        if not content and isinstance(message, dict):
            content = message.get("reasoning")
        if not content:
            return None
        return str(content)

    def _fallback_result(self, organization_name: str, error_msg: str) -> NaturalLanguageTransformResult:
        return NaturalLanguageTransformResult(
            organization_name=organization_name,
            overall_assessment=f"Erro na transformação: {error_msg}",
            sections=[],
            key_figures={},
            limitations=error_msg,
        )
