import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import app, get_finance_narratives_service
from app.services.ai_finance_narratives_repository import AIFinanceNarrativesRepository
from app.services.ai_finance_narratives_service import AIFinanceNarrativesService


class FakeConnection:
    def __init__(self, rows):
        self._rows = rows
        self.calls = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return self._rows


class FakeDatabase:
    def __init__(self, rows):
        self.connection_obj = FakeConnection(rows)

    @asynccontextmanager
    async def connection(self):
        yield self.connection_obj


def _narrative_row():
    now = datetime(2026, 12, 27, 22, 0, tzinfo=timezone.utc)
    return {
        "id": uuid.uuid4(),
        "organization_name": "Org Teste",
        "period_label": "2024",
        "purpose": "performance_position",
        "status": "COMPLETED",
        "overall_assessment": "Ok",
        "analysis_text": "Análise",
        "sections": '[{"title": "Seção", "order": 0}]',
        "financial_data": '{"cashflows": {"kpis": {"totalInflow": 1}}}',
        "prompt_context": '{"organization_context": {"organization_name": "Org Teste"}}',
        "raw_response": '{"model": "kilo-auto/free"}',
        "model_name": "kilo-auto/free",
        "source": "finance_pipeline",
        "error_message": None,
        "created_at": now,
        "updated_at": now,
    }


@pytest.mark.asyncio
async def test_repository_list_narratives_builds_parameterized_filters():
    repo = AIFinanceNarrativesRepository()
    connection = FakeConnection([{"id": uuid.uuid4()}])

    rows = await repo.list_narratives(
        connection,
        organization_name="Org Teste",
        period_label="2024",
        status="COMPLETED",
    )

    assert len(rows) == 1
    sql, args = connection.calls[0]
    assert "FROM fastbi_ai.ai_finance_narratives" in sql
    assert "organization_name = $1" in sql
    assert "period_label = $2" in sql
    assert "status = $3" in sql
    assert "ORDER BY created_at DESC" in sql
    assert args == ("Org Teste", "2024", "COMPLETED")
    assert "Org Teste" not in sql


@pytest.mark.asyncio
async def test_repository_list_narratives_without_filters_has_no_where():
    repo = AIFinanceNarrativesRepository()
    connection = FakeConnection([])

    await repo.list_narratives(connection)

    sql, args = connection.calls[0]
    assert "WHERE" not in sql
    assert args == ()


@pytest.mark.asyncio
async def test_service_list_narratives_normalizes_json_fields():
    db = FakeDatabase([_narrative_row()])
    service = AIFinanceNarrativesService(db)

    narratives = await service.list_narratives(
        organization_name="Org Teste", period_label="2024", status="COMPLETED"
    )

    sql, args = db.connection_obj.calls[0]
    assert args == ("Org Teste", "2024", "COMPLETED")
    assert "organization_name = $1" in sql
    assert len(narratives) == 1
    narrative = narratives[0]
    assert narrative["sections"] == [{"title": "Seção", "order": 0}]
    assert narrative["financial_data"] == {"cashflows": {"kpis": {"totalInflow": 1}}}
    assert narrative["prompt_context"] == {
        "organization_context": {"organization_name": "Org Teste"}
    }
    assert narrative["raw_response"] == {"model": "kilo-auto/free"}


def test_narratives_endpoint_uses_service_object_and_filters():
    row = _narrative_row()
    normalized = AIFinanceNarrativesService._normalize_row(row)

    class FakeService:
        def __init__(self):
            self.calls = []

        async def list_narratives(self, **kwargs):
            self.calls.append(kwargs)
            return [normalized]

    service = FakeService()
    app.dependency_overrides[get_finance_narratives_service] = lambda: service
    try:
        with TestClient(app) as client:
            response = client.get(
                "/narratives/",
                params={
                    "organization_name": "Org Teste",
                    "period_label": "2024",
                    "status": "COMPLETED",
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["narratives"][0]["organization_name"] == "Org Teste"
    assert body["narratives"][0]["sections"] == [{"title": "Seção", "order": 0}]
    assert service.calls == [
        {
            "organization_name": "Org Teste",
            "period_label": "2024",
            "status": "COMPLETED",
        }
    ]
