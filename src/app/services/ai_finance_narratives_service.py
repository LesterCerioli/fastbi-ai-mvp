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

    async def list_narratives(
        self,
        *,
        organization_name: str | None = None,
        period_label: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        async with self._database.connection() as connection:
            rows = await self._repository.list_narratives(
                connection,
                organization_name=organization_name,
                period_label=period_label,
                status=status,
            )
        return [self._normalize_row(row) for row in rows]

    @staticmethod
    def _normalize_row(row: Any) -> dict[str, Any]:
        data = dict(row)
        data["sections"] = _load_json(data.get("sections"), [])
        data["financial_data"] = _load_json(data.get("financial_data"), {})
        data["prompt_context"] = _load_json(data.get("prompt_context"), {})
        data["raw_response"] = _load_json(data.get("raw_response"), None)
        return data


def _load_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
    return value
