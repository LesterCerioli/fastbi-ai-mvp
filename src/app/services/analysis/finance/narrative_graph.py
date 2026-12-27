from __future__ import annotations

from typing import Any, Dict, List, TypedDict

from langgraph.graph import END, StateGraph


class NarrativeState(TypedDict, total=False):
    organization_name: str
    analysis_text: str
    financial_data: Dict[str, Any]
    sections: List[Dict[str, Any]]
    overall_assessment: str
    limitations: str
    key_figures: List[str]


def _extract_key_figures(financial_data: Dict[str, Any]) -> List[str]:
    figures: List[str] = []
    for key, value in list(financial_data.items())[:6]:
        if isinstance(value, dict):
            figures.append(f"{key}: {len(value)} campos")
        elif isinstance(value, list):
            figures.append(f"{key}: {len(value)} itens")
        else:
            figures.append(f"{key}: {value}")
    return figures


def build_consultative_narrative_graph():
    def extract_node(state: NarrativeState) -> NarrativeState:
        text = (state.get("analysis_text") or "").strip()
        figures = _extract_key_figures(state.get("financial_data") or {})
        limitations = ""
        for marker in ["limitação", "limitacao", "dados insuficientes", "não foi possível", "nao foi possivel"]:
            idx = text.lower().find(marker)
            if idx != -1:
                limitations = text[idx: idx + 220].strip()
                break
        return {"analysis_text": text, "key_figures": figures, "limitations": limitations}

    def structure_node(state: NarrativeState) -> NarrativeState:
        text = state.get("analysis_text") or ""
        paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
        base = paragraphs if paragraphs else [text] if text else []
        sections = [
            {"title": "Diagnóstico financeiro", "content": base[0] if len(base) > 0 else "Sem diagnóstico disponível.", "order": 0},
            {"title": "Evidências e indicadores", "content": " ".join(base[1:3]) if len(base) > 1 else "Evidências limitadas nos dados retornados.", "order": 1},
            {"title": "Riscos e oportunidades", "content": " ".join(base[3:5]) if len(base) > 3 else "Recomenda-se aprofundar riscos e oportunidades com dados adicionais.", "order": 2},
            {"title": "Recomendações consultivas", "content": " ".join(base[5:]) if len(base) > 5 else "Priorizar ações de margem, caixa e eficiência operacional com acompanhamento periódico.", "order": 3},
        ]
        return {"sections": sections}

    def compose_node(state: NarrativeState) -> NarrativeState:
        org = state.get("organization_name") or "organização"
        sections = state.get("sections") or []
        diagnosis = sections[0]["content"] if sections else "Sem análise disponível."
        overall = f"Análise consultiva para {org}. {diagnosis}".strip()
        return {"overall_assessment": overall[:1200], "sections": sections}

    graph = StateGraph(NarrativeState)
    graph.add_node("extract", extract_node)
    graph.add_node("structure", structure_node)
    graph.add_node("compose", compose_node)
    graph.set_entry_point("extract")
    graph.add_edge("extract", "structure")
    graph.add_edge("structure", "compose")
    graph.add_edge("compose", END)
    return graph.compile()


def generate_consultative_narrative(
    *,
    organization_name: str,
    analysis_text: str,
    financial_data: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    app = build_consultative_narrative_graph()
    result = app.invoke(
        {
            "organization_name": organization_name,
            "analysis_text": analysis_text,
            "financial_data": financial_data or {},
        }
    )
    return result
