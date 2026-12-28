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

    async def list_narratives(
        self,
        connection: Any,
        *,
        organization_name: str | None = None,
        period_label: str | None = None,
        status: str | None = None,
    ) -> list[Any]:
        conditions: list[str] = []
        parameters: list[Any] = []
        if organization_name is not None:
            parameters.append(organization_name)
            conditions.append(f"organization_name = ${len(parameters)}")
        if period_label is not None:
            parameters.append(period_label)
            conditions.append(f"period_label = ${len(parameters)}")
        if status is not None:
            parameters.append(status)
            conditions.append(f"status = ${len(parameters)}")
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = await connection.fetch(
            f"""
            SELECT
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
            FROM fastbi_ai.ai_finance_narratives
            {where_clause}
            ORDER BY created_at DESC, id DESC
            """,
            *parameters,
        )
        return list(rows)
