# FastBI AI Operational Layer

Python/FastAPI service that provides the operational foundation for AI features in FastBI. It centralizes access to the FreeLLM gateway, manages the lifecycle of AI operations, persists operation state in PostgreSQL, and exposes a consistent API for other FastBI modules.

## Why this service exists

AI features in an enterprise platform need more than direct calls to a language model. They need a reliable operational layer that can:

- Keep AI requests consistent across different FastBI modules.
- Handle temporary provider failures without exposing internal infrastructure details to users.
- Track every AI request from creation to completion, failure, or cancellation.
- Validate results before marking an operation as completed.
- Persist operational state so requests can be inspected after a restart or across multiple service instances.
- Keep credentials and provider details isolated from application code.
- Provide a single integration point for future AI capabilities instead of building a separate integration for every module.

This service is that layer. It does not replace FastBI business rules, calculations, or official controls. It complements them by providing a reliable and observable AI execution foundation.

## Problems this solution addresses

### Centralized AI access

Instead of each FastBI module calling AI providers directly, modules use this service. The FreeLLM client centralizes authentication, timeouts, retries, error mapping, and request correlation.

### Unreliable or temporarily unavailable AI providers

AI gateways and providers can return rate limits, temporary outages, timeouts, or malformed responses. The FreeLLM client:

- Retries transient failures with backoff and jitter.
- Respects `Retry-After` and `retryAtMs` metadata.
- Distinguishes retryable failures from permanent client errors.
- Maps provider errors into a consistent error envelope.
- Preserves request correlation through `X-Request-ID` and `execution_id`.

### Lack of visibility into AI processing

Every AI operation has a unique identifier, a valid state, timestamps, attempt count, metadata, result, error information, and a transition history. Operations in progress can be queried through the API.

### Inconsistent operation state

The lifecycle is controlled by an explicit state machine. Invalid transitions are rejected, terminal states are final, and completion is allowed only after result validation.

### Database access and security risks

All database access uses an asynchronous PostgreSQL pool and parameterized native SQL. SQL statements live in the service/repository layer, never in API endpoints. User-controlled values are passed as query parameters to prevent SQL injection.

### Credential exposure

All credentials and environment-specific settings are loaded from environment variables or the root `.env` file. Secrets are never hardcoded, logged, or returned by the API.

## Architecture

```text
src/
├── app/
│   ├── main.py                         # FastAPI application and endpoints
│   └── services/
│       ├── database.py                         # Async PostgreSQL pool and transactions
│       ├── ai_operation_attempts_repository.py # Parameterized attempt trail queries
│       ├── ai_operation_attempts_service.py    # Attempt trail persistence/query service
│       ├── ai_operation_recovery_service.py    # Retry/recovery orchestration for operations
│       ├── ai_operations_repository.py         # Parameterized native SQL queries
│       └── ai_operations_service.py            # Persistent operation lifecycle service
├── freellm/
│   ├── analysis.py                     # Operational profile of the FreeLLM gateway
│   ├── client.py                       # Async FreeLLM client with retries
│   ├── config.py                       # Environment-based settings
│   ├── errors.py                       # Normalized error types
│   ├── interfaces.py                   # Gateway protocol
│   ├── models.py                       # Request/response models
│   ├── operations.py                   # Operation state machine and validation
│   ├── operations_config.py            # Operation concurrency settings
│   ├── recovery.py                     # Retry policy, failure classification, backoff
│   └── transport.py                    # HTTP transport abstraction
└── queries/
    ├── 001_create_ai_operations.sql
    ├── 002_create_ai_operation_events.sql
    └── 003_create_ai_operation_attempts.sql
```

The application uses the persistent `AIOperationsService` when PostgreSQL is available. If the database cannot be reached during startup, it falls back to the in-memory `OperationManager` so the service can still start; persistent storage is required for production continuity across restarts and multiple instances.

## Operation lifecycle

Supported states:

- `QUEUED`
- `RECEIVED`
- `PROCESSING`
- `RETRYING`
- `COMPLETED`
- `FAILED`
- `CANCELLED`

Allowed transitions:

```text
QUEUED     -> RECEIVED, CANCELLED
RECEIVED   -> PROCESSING, FAILED, CANCELLED
PROCESSING -> RETRYING, COMPLETED, FAILED, CANCELLED
RETRYING   -> PROCESSING, FAILED, CANCELLED
COMPLETED  -> (terminal)
FAILED     -> (terminal)
CANCELLED  -> (terminal)
```

Each operation records:

- `operation_id`: unique UUID generated by the database.
- `request_id`: optional request correlation identifier.
- `state`: current lifecycle state.
- `metadata`: non-sensitive operation metadata.
- `result`: validated result for completed operations.
- `error`: sanitized failure information.
- `attempts`: number of processing attempts.
- `created_at`, `updated_at`, `started_at`, `completed_at`.
- `history`: ordered state transition events.

Completion requires a non-empty result and, for chat completions, a response containing at least one choice with message content or reasoning. Invalid results keep the operation out of `COMPLETED` and mark it as `FAILED` when processed through the chat endpoint.

## Database schema

The SQL scripts create the `fastbi_ai` schema and its tables:

- `fastbi_ai.ai_operations`: current state and data for each operation.
- `fastbi_ai.ai_operation_events`: immutable transition history.
- `fastbi_ai.ai_operation_attempts`: per-attempt recovery trail with outcome, error, delay, and next retry timestamp.

Every table has an `id uuid PRIMARY KEY DEFAULT gen_random_uuid()` column generated by PostgreSQL on insert. Foreign keys and indexes support operation lookup, active-operation queries, and event history retrieval.

Apply the scripts in order using the configured `DB_*` environment variables:

```bash
PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
  -f src/queries/001_create_ai_operations.sql
PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
  -f src/queries/002_create_ai_operation_events.sql
PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
  -f src/queries/003_create_ai_operation_attempts.sql
```

The PostgreSQL port is always read from `DB_PORT`; no port value is hardcoded in the application.

## Environment configuration

Create a `.env` file in the project root or provide environment variables. Never commit real credentials.

Example variable names and placeholder values:

```dotenv
# PostgreSQL
DB_HOST=your-postgres-host
DB_PORT=5432
DB_USER=your-db-user
DB_PASSWORD=your-db-password
DB_NAME=your-db-name
DB_TIMEZONE=UTC
DB_POOL_MIN_SIZE=5
DB_POOL_MAX_SIZE=20
DB_COMMAND_TIMEOUT_SECONDS=60
DB_STATEMENT_CACHE_SIZE=0

# FreeLLM gateway
FREELLM_BASE_URL=http://your-freellm-host:3001
FREELLM_API_KEY=your-freellm-api-key
FREELLM_TIMEOUT_SECONDS=60
FREELLM_MAX_RETRIES=3
FREELLM_MAX_RETRY_AFTER_SECONDS=30
FREELLM_MAX_CONNECTIONS=100
FREELLM_MAX_KEEPALIVE_CONNECTIONS=20

# AI operations
AI_OPERATIONS_MAX_CONCURRENT=100

# AI recovery / retry policy
AI_RECOVERY_MAX_ATTEMPTS=3
AI_RECOVERY_INITIAL_DELAY_SECONDS=0.5
AI_RECOVERY_MULTIPLIER=2.0
AI_RECOVERY_MAX_DELAY_SECONDS=30
AI_RECOVERY_JITTER_RATIO=0.25
AI_RECOVERY_MAX_TOTAL_SECONDS=120
AI_RECOVERY_MAX_RETRY_AFTER_SECONDS=30
AI_RECOVERY_RESPECT_RETRY_AFTER=true

# FastBI Go API (optional, only when a task requires integration)
OAUTH_API_BASE_URL=http://your-fastbi-api-host
CLIENT_ID_1=your-client-id
SECRET_1=your-client-secret

# Application
APP_ENV=development
LOG_LEVEL=INFO
```

Notes:

- `DB_STATEMENT_CACHE_SIZE=0` is the default because transaction-mode poolers do not support asyncpg prepared statement caching reliably.
- `AI_OPERATIONS_MAX_CONCURRENT=0` means unlimited concurrent active operations.
- `OAUTH_API_BASE_URL`, `CLIENT_ID_1`, and `SECRET_1` are reserved for optional integration with the FastBI Go API. They are not required for the core operation lifecycle.
- The `.env` file is ignored by Git and must never contain values committed to the repository.

## Running the service

Install dependencies:

```bash
python -m venv venv
venv/bin/python -m pip install -r requirements.txt
```

Start the API (the `--app-dir src` is required because the app package lives under `src/`):

```bash
uvicorn app.main:app --app-dir src --host 0.0.0.0 --port 3333 --reload
```

For a production-like run without auto-reload, remove `--reload` and set the desired port.


Run the test suite:

```bash
venv/bin/python -m pytest -q
```

## API endpoints

### Health and readiness

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Basic application health check. |
| `GET` | `/ready` | Checks FreeLLM connectivity and configuration. |

### FreeLLM integration

| Method | Path | Description |
|---|---|---|
| `GET` | `/freellm/operational-profile` | Returns the documented operational profile of the FreeLLM gateway. |
| `GET` | `/freellm/models` | Lists models available through FreeLLM. |
| `POST` | `/freellm/chat/completions` | Creates a chat completion and tracks it as an AI operation. Returns `X-Operation-ID` in the response headers. |

Example request:

```bash
curl -X POST http://localhost:8000/freellm/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "Summarize the latest results."}]
  }'
```

### AI operations

| Method | Path | Description |
|---|---|---|
| `POST` | `/ai/operations` | Creates a new operation in `QUEUED` state by default. |
| `GET` | `/ai/operations` | Lists operations. Supports `state` and `active_only` query parameters. |
| `GET` | `/ai/operations/active` | Lists all non-terminal operations. |
| `GET` | `/ai/operations/{operation_id}` | Returns one operation with its transition history. |
| `GET` | `/ai/operations/{operation_id}/attempts` | Returns the operation attempt trail with recovery delays and errors. |
| `POST` | `/ai/operations/{operation_id}/transition` | Performs a validated transition to a target state. |
| `POST` | `/ai/operations/{operation_id}/receive` | Transitions to `RECEIVED`. |
| `POST` | `/ai/operations/{operation_id}/processing` | Transitions to `PROCESSING`. |
| `POST` | `/ai/operations/{operation_id}/retry` | Transitions to `RETRYING`. |
| `POST` | `/ai/operations/{operation_id}/complete` | Validates the result and transitions to `COMPLETED`. |
| `POST` | `/ai/operations/{operation_id}/fail` | Transitions to `FAILED` with sanitized error data. |
| `POST` | `/ai/operations/{operation_id}/cancel` | Transitions to `CANCELLED`. |

Example operation flow:

```bash
OPERATION_ID=$(curl -s -X POST http://localhost:8000/ai/operations \
  -H "Content-Type: application/json" \
  -d '{"request_id":"req-123","metadata":{"kind":"analysis"}}' \
  | python -c 'import json,sys; print(json.load(sys.stdin)["operation_id"])')

curl -X POST "http://localhost:8000/ai/operations/${OPERATION_ID}/receive"
curl -X POST "http://localhost:8000/ai/operations/${OPERATION_ID}/processing"
curl -X POST "http://localhost:8000/ai/operations/${OPERATION_ID}/complete" \
  -H "Content-Type: application/json" \
  -d '{"result":{"answer":"ok"}}'
```

## Recovery mechanism

The recovery service (`AIOperationRecoveryService`) classifies failures before deciding whether to retry:

- Temporary failures (408, 425, 429, 5xx, timeouts, transport errors) can generate new attempts.
- Permanent failures (400, 401, 403, 404, 409, 413, validation errors, unexpected errors) stop immediately with a controlled `FAILED` state.
- Backoff is exponential with configurable jitter and delay caps.
- `Retry-After` and `error.retryAtMs` informed by FreeLLM are respected; waits above `AI_RECOVERY_MAX_RETRY_AFTER_SECONDS` fail as `retry_after_exceeded`.
- `AI_RECOVERY_MAX_ATTEMPTS` and `AI_RECOVERY_MAX_TOTAL_SECONDS` prevent infinite loops.
- Exhaustion ends in `FAILED` with error type `retry_exhausted` and reason (`max_attempts_exhausted`, `max_total_time_exceeded`, or `retry_after_exceeded`).
- While waiting, the operation transitions `PROCESSING -> RETRYING -> PROCESSING`, and every attempt is persisted in `fastbi_ai.ai_operation_attempts` with outcome, timing, error, and delay.

## Error handling

Errors use a consistent JSON envelope:

```json
{
  "error": {
    "message": "Human-readable message",
    "type": "error_type",
    "code": "optional_code",
    "request_id": "request-correlation-id"
  }
}
```

Operation errors use specific HTTP status codes:

- `404`: operation not found.
- `409`: invalid state transition or duplicate operation.
- `422`: result validation failed.
- `429`: concurrent operation limit exceeded.
- `502`/`503`: upstream FreeLLM failures or unavailability.

## Design principles

- Additive evolution: preserve existing behavior and extend through new modules, services, and endpoints.
- Separation of concerns: configuration, models, errors, transport, domain state machine, persistence, and HTTP layer are isolated.
- No SQL in API endpoints: endpoints consume service objects; SQL is isolated in the repository layer.
- Parameterized SQL only: all user-controlled values are passed as query parameters.
- Async I/O: HTTP calls and PostgreSQL access are asynchronous to support high concurrency.
- Environment-based secrets: credentials are never hardcoded or exposed.
- Explicit lifecycle: invalid transitions and unvalidated results are rejected.
- Observability: requests include correlation identifiers and structured operational logs.
