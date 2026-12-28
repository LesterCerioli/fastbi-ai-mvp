import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest

from app.workers.ai_finance_analysis_mig import (
    AIFinanceNarrativesMigrationWorker,
    GoDatabaseSettings,
    TARGET_TABLE,
)


def _row(created_at, *, status="COMPLETED", sections=None, raw_response=None):
    return {
        "id": uuid.uuid4(),
        "organization_name": "Org Teste",
        "period_label": "2024",
        "purpose": "performance_position",
        "status": status,
        "overall_assessment": "Ok",
        "analysis_text": "Análise",
        "sections": sections if sections is not None else [{"title": "Seção", "order": 0}],
        "financial_data": {"cashflows": {"kpis": {"totalInflow": 1}}},
        "prompt_context": {"organization_context": {"organization_name": "Org Teste"}},
        "raw_response": raw_response,
        "model_name": "kilo-auto/free",
        "source": "finance_pipeline",
        "error_message": None,
        "created_at": created_at,
        "updated_at": created_at,
    }


class FakeSourceConnection:
    def __init__(self, batches):
        self._batches = list(batches)
        self.calls = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        if not self._batches:
            return []
        return self._batches.pop(0)


class FakeSourceDatabase:
    def __init__(self, batches):
        self.connection_obj = FakeSourceConnection(batches)
        self.connections = 0

    @asynccontextmanager
    async def connection(self):
        self.connections += 1
        yield self.connection_obj


class FakeTargetConnection:
    def __init__(self, existing_ids):
        self._existing_ids = set(existing_ids)
        self.calls = []

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        row_id = args[0]
        if row_id in self._existing_ids:
            return None
        self._existing_ids.add(row_id)
        return {"id": row_id}


class FakeTargetDatabase:
    def __init__(self, existing_ids=()):
        self.connection_obj = FakeTargetConnection(existing_ids)
        self.transactions = 0

    @asynccontextmanager
    async def transaction(self):
        self.transactions += 1
        yield self.connection_obj


@pytest.mark.asyncio
async def test_run_once_migrates_all_rows_in_batches_with_parameterized_sql():
    t1 = datetime(2026, 12, 27, 22, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 27, 22, 1, tzinfo=timezone.utc)
    t3 = datetime(2026, 12, 27, 22, 2, tzinfo=timezone.utc)
    rows = [
        _row(t1),
        _row(t2, status="FAILED", sections=[], raw_response=None),
        _row(t3),
    ]
    source = FakeSourceDatabase([rows[:2], rows[2:]])
    target = FakeTargetDatabase()
    worker = AIFinanceNarrativesMigrationWorker(
        source, target, interval_seconds=300.0, batch_size=2
    )

    migrated = await worker.run_once()

    assert migrated == 3
    assert source.connections == 2
    assert target.transactions == 2
    assert len(target.connection_obj.calls) == 3
    inserts = target.connection_obj.calls
    for sql, args in inserts:
        assert TARGET_TABLE in sql
        assert "ON CONFLICT (id) DO NOTHING" in sql
        assert "Org Teste" not in sql
    first_args = inserts[0][1]
    assert first_args[0] == rows[0]["id"]
    assert first_args[12] == "finance_pipeline"
    assert first_args[7].startswith("[")
    second_args = inserts[1][1]
    assert second_args[8].startswith("{")
    assert second_args[10] is None

    select_calls = source.connection_obj.calls
    assert [args for _, args in select_calls] == [(2,), (t2, rows[1]["id"], 2)]


@pytest.mark.asyncio
async def test_run_once_skips_existing_narratives_idempotently():
    t1 = datetime(2026, 12, 27, 22, 0, tzinfo=timezone.utc)
    first = _row(t1)
    second = _row(t1)
    source = FakeSourceDatabase([[first, second], []])
    target = FakeTargetDatabase(existing_ids=[first["id"]])
    worker = AIFinanceNarrativesMigrationWorker(source, target, batch_size=10)

    migrated = await worker.run_once()

    assert migrated == 1
    assert len(target.connection_obj.calls) == 2


def test_go_database_settings_reads_environment_aliases(monkeypatch):
    monkeypatch.setenv("DB_HOST_Go", "go-db-host")
    monkeypatch.setenv("DB_PORT_Go", "6543")
    monkeypatch.setenv("DB_USER_Go", "go-user")
    monkeypatch.setenv("DB_PASSWORD_Go", "go-password")
    monkeypatch.setenv("DB_NAME_Go", "go-database")
    monkeypatch.setenv("DB_TIMEZONE_Go", "UTC")

    settings = GoDatabaseSettings(_env_file=None)

    assert settings.host == "go-db-host"
    assert settings.port == 6543
    assert settings.user == "go-user"
    assert settings.database == "go-database"
    assert settings.timezone == "UTC"
    assert settings.statement_cache_size == 0
    assert settings.password.get_secret_value() == "go-password"
