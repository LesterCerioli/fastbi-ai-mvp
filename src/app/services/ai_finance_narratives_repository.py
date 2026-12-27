from __future__ import annotations

from typing import Any


class AIFinanceNarrativesRepository:
    async def create_narrative(
        self,
        connection: Any,
        *,
        organization_name: str,
        period_label: str | None,
        purpose: str,
        status: str,
        overall_assessment: str | None,
        analysis_text: str | None,
        sections: str,
        financial_data: str,
        prompt_context: str,
        raw_response: str | None,
        model_name: str | None,
        source: str,
        error_message: str | None,
    ) -> Any:
        return await connection.fetchrow(
            """
            INSERT INTO fastbi_ai.ai_finance_narratives (
                organization_name,
                period_label,
                purpose,
                status,
                overall_assessment,
                analysis_text,
                sections,
                financial_data,
                prompt_context,
                raw_response,
                model_name,
                source,
                error_message
            )
            VALUES (
                $1, $2, $3, $4, $5, $6,
                $7::jsonb, $8::jsonb, $9::jsonb, $10::jsonb,
                $11, $12, $13
            )
            RETURNING
                id,
                organization_name,
                period_label,
                purpose,
                status,
                overall_assessment,
                analysis_text,
                sections,
                financial_data,
                prompt_context,
                raw_response,
                model_name,
                source,
                error_message,
                created_at,
                updated_at
            """,
            organization_name,
            period_label,
            purpose,
            status,
            overall_assessment,
            analysis_text,
            sections,
            financial_data,
            prompt_context,
            raw_response,
            model_name,
            source,
            error_message,
        )
