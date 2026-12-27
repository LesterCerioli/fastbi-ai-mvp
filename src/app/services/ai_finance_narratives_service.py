from __future__ import annotations

import json
from typing import Any

from .ai_finance_narratives_repository import AIFinanceNarrativesRepository
from .database import Database


def _dump_json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


class AIFinanceNarrativesService:
    def __init__(
        self,
        database: Database,
        *,
        repository: AIFinanceNarrativesRepository | None = None,
    ) -> None:
        self._database = database
        self._repository = repository or AIFinanceNarrativesRepository()

    async def save_narrative(
        self,
        *,
        organization_name: str,
        period_label: str | None,
        purpose: str,
        status: str,
        overall_assessment: str | None,
        analysis_text: str | None,
        sections: list[dict[str, Any]] | None,
        financial_data: dict[str, Any] | None,
        prompt_context: dict[str, Any] | None,
        raw_response: dict[str, Any] | None,
        model_name: str | None,
        source: str = "finance_pipeline",
        error_message: str | None = None,
    ) -> dict[str, Any]:
        async with self._database.transaction() as connection:
            row = await self._repository.create_narrative(
                connection,
                organization_name=organization_name,
                period_label=period_label,
                purpose=purpose,
                status=status,
                overall_assessment=overall_assessment,
                analysis_text=analysis_text,
                sections=_dump_json(sections or []) or "[]",
                financial_data=_dump_json(financial_data or {}) or "{}",
                prompt_context=_dump_json(prompt_context or {}) or "{}",
                raw_response=_dump_json(raw_response),
                model_name=model_name,
                source=source,
                error_message=error_message,
            )
        return dict(row) if row is not None else {}
