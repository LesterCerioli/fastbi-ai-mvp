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
        for marker in ["limitação", "limitacao", "limitações", "dados insuficientes", "não foi possível", "nao foi possivel", "não há", "nao ha"]:
            idx = text.lower().find(marker)
            if idx != -1:
                limitations = text[idx: idx + 260].strip()
                break
        return {"analysis_text": text, "key_figures": figures, "limitations": limitations}

    def structure_node(state: NarrativeState) -> NarrativeState:
        text = state.get("analysis_text") or ""
        paragraphs = [p.strip() for p in text.replace("\r", "").split("\n") if p.strip()]
        if not paragraphs and text:
            paragraphs = [text]
        joined = "\n\n".join(paragraphs)
        sections = [
            {"title": "Panorama geral", "content": paragraphs[0] if len(paragraphs) > 0 else "Sem diagnóstico disponível.", "order": 0},
            {"title": "O que os números mostram", "content": "\n\n".join(paragraphs[1:3]) if len(paragraphs) > 1 else "Os dados disponíveis são limitados para detalhar tendências.", "order": 1},
            {"title": "Riscos e oportunidades", "content": "\n\n".join(paragraphs[3:5]) if len(paragraphs) > 3 else "Com os dados atuais, os riscos e oportunidades precisam ser validados com mais informações.", "order": 2},
            {"title": "Próximos passos recomendados", "content": "\n\n".join(paragraphs[5:]) if len(paragraphs) > 5 else "Recomendo complementar a base (receita, custos, margem, caixa e histórico) para uma decisão mais segura.", "order": 3},
        ]
        if len(joined) < 400:
            sections[0]["content"] = joined
        return {"sections": sections}

    def compose_node(state: NarrativeState) -> NarrativeState:
        org = state.get("organization_name") or "organização"
        sections = state.get("sections") or []
        diagnosis = sections[0]["content"] if sections else "Sem análise disponível."
        overall = f"Visão consultiva — {org}: {diagnosis}".strip()
        return {"overall_assessment": overall[:1400], "sections": sections}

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
