from app.main import app


def _response_schema(path: str, method: str, status: str) -> dict:
    schema = app.openapi()
    return schema["paths"][path][method]["responses"][status]["content"]["application/json"][
        "schema"
    ]


def test_openapi_uses_specific_response_models_per_endpoint_and_status():
    schema = app.openapi()

    health = schema["paths"]["/health"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert health == {"$ref": "#/components/schemas/HealthResponse"}

    created = schema["paths"]["/ai/operations"]["post"]["responses"]
    assert created["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AIOperation"
    }
    assert created["409"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/OperationAlreadyExistsErrorResponse"
    }
    assert created["429"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/OperationConcurrencyLimitErrorResponse"
    }

    operation_get = schema["paths"]["/ai/operations/{operation_id}"]["get"]["responses"]
    assert operation_get["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AIOperation"
    }
    assert operation_get["404"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/OperationNotFoundErrorResponse"
    }

    transition = schema["paths"]["/ai/operations/{operation_id}/transition"]["post"][
        "responses"
    ]
    assert transition["409"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/InvalidOperationTransitionErrorResponse"
    }
    assert "anyOf" in transition["422"]["content"]["application/json"]["schema"]

    chat = schema["paths"]["/freellm/chat/completions"]["post"]["responses"]
    assert chat["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ChatCompletionResponse"
    }
    assert chat["502"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/FreeLLMErrorResponse"
    }
    assert "anyOf" in chat["429"]["content"]["application/json"]["schema"]

    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            if method not in {"get", "post", "put", "delete", "patch"}:
                continue
            for status, response in operation.get("responses", {}).items():
                response_schema = (
                    response.get("content", {})
                    .get("application/json", {})
                    .get("schema", {})
                )
                assert not (
                    response_schema.get("type") == "object"
                    and response_schema.get("additionalProperties") == {"type": "string"}
                ), f"Generic string dictionary response found for {method.upper()} {path} {status}"
