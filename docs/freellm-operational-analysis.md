# Análise operacional — FreeLLM API (instância local)

Data da análise: 2026-12-25 (sondas complementares em 2026-12-26)  
Escopo: comportamento observado na instância em execução (`container 154b603e0149`, imagem/commit `a773d8e`, `FREELLMAPI_INSTALL_METHOD=docker`) e inspeção do código distribuído em `/app/server/dist` dentro do container. Base URL local: `http://127.0.0.1:3001`.

Credenciais: a chave unificada de inferência (`settings.unified_api_key` no DB da instância) corresponde ao `FREELLM_API_KEY` configurado no `.env`; a chave nunca é registrada neste documento. O container também mantém `ENCRYPTION_KEY` para as chaves de provedor no DB.

## 1. Superfície da API (observada)

- UI web: `GET /` (200, HTML).
- API OpenAI-compatível (proxy de inferência): `POST /v1/chat/completions`, `GET /v1/models` (também há rotas `/v1/responses`, `/v1/embeddings`, `/v1/images/*`, `/v1/audio/*` no build).
- `GET /v1/models` retorna `{object:"list", data:[...]}`; cada modelo traz `id`, `context_window`/`context_length`, `available` e `unavailable_reason` (além de `name`, `owned_by`). Os slots `auto`, `fusion`, `claude-*` etc. aparecem como aliases roteados para modelos free.
- API administrativa `/api/*` (dashboard): protegida por sessão (`requireAuth`); **não** usa a chave unificada de inferência.
- Autenticação da inferência (`/v1/*`): `Authorization: Bearer <unified_api_key>` (também aceita `x-api-key` / `x-goog-api-key` no gateway). Resposta sem chave válida: `401`.
- Todas as respostas testadas (inclusive 401/400/404) trazem `X-Request-ID` e os headers do rate limit próprio do gateway: `X-RateLimit-Limit/Remaining/Reset` (observado: limite `120`). O `X-Request-ID` enviado pelo cliente é reutilizado como `execution_id` da requisição.

## 2. Formatos de resposta (reais)

### Sucesso — `POST /v1/chat/completions` (200, non-streaming)
Campos observados: `id`, `object=chat.completion`, `created`, `model` (modelo efetivamente roteado), `choices[]` (`message.role/content`, `finish_reason`), `usage` (`prompt_tokens`, `completion_tokens`, `total_tokens`, ...), `system_fingerprint`, `_routed_via` (`{platform, model}`) e `execution_id` (UUID; eco do `X-Request-ID`).

Exemplo real (resumido): HTTP 200 com `model="nvidia/nemotron-3.5-lightning:free"`, `_routed_via.platform="kilo"`, `finish_reason="length"`.

### Erros (envelope OpenAI-like)
`{"error":{"message":"...","type":"<tipo>","code"?:"...","retryAtMs"?:<epoch_ms>}, "execution_id"?:"..."}`

O `execution_id` é o `X-Request-ID` do grupo de tentativas; em `401` de chave inválida observado o corpo contém apenas `error` (sem `execution_id`). `retryAtMs` aparece dentro de `error` nos casos de exaustão com ETA conhecido (ex.: `exhaustedRetryError`/`routingExhaustionBody`).

| Situação | HTTP | type | code | Observação (fonte: `exhaustedRetryError`/`routingExhaustionBody`/rotas) |
|---|---:|---|---|---|
| Chave de cliente ausente/inválida | 401 | `authentication_error` | — | `"Invalid API key"` |
| Validação de payload do cliente | 400 | `invalid_request_error` | — | ex.: `messages` vazio; inclui `execution_id` |
| Todos os provedores rejeitam o pedido como inválido | 400 | `invalid_request_error` | `provider_rejected_request` | somente quando o trail inteiro é rejeição de request |
| Modelo inexistente no catálogo | 404 | `invalid_request_error` | `model_not_found` | orienta usar `auto`/`/v1/models`; inclui `execution_id` |
| Modelo removido/not found em todos os provedores | 404 | `invalid_request_error` | `model_not_found` | exaustão agregada de `model_not_found` |
| `Idempotency-Key` reutilizada com payload diferente | 409 | `invalid_request_error` | `idempotency_key_conflict` | não retryable; inclui `execution_id` |
| Contexto/prompt grande demais em todos os candidatos | 413 | `invalid_request_error` | `context_length_exceeded` | não retryable; reduzir prompt/histórico |
| Exaustão por rate limit/quota/tier/crédito (todos indisponíveis até tempo conhecido) | 429 | `rate_limit_error` | `rate_limit_exceeded`, `quota_exceeded`, `provider_checkin_required`, `routing_exhausted` | inclui `Retry-After` (segundos, derivado de `retryAtMs`) e `error.retryAtMs` quando há cooldown/ETA conhecido |
| Falhas upstream mistas/desconhecidas (5xx/timeout/transporte) ou todas as chaves de provedor inválidas | 502 | `provider_error` | `upstream_failed`, `provider_authentication_failed` | **sem** promessa de ETA; não é 429 nem 503 |
| Falhas específicas de composição (`fusion` não-JSON/erro fusion) | 502 | `server_error` | — | caminho específico de `fusion` |
| Provedor degradado (400 de deployment degradado), circuit breaker aberto, ou nenhum provedor/chave utilizável | 503 | `service_unavailable` | `provider_degraded`, `upstream_unhealthy`, `no_providers_configured` | retryable com backoff; pode voltar sem ETA |
| Erro interno do próprio gateway | 500 | — | — | reservado a bugs do gateway (não usado para falha de upstream) |

Notas: o corpo de exaustão é montado por `exhaustionErrorPayload`/`setExhaustionHeaders` (`fallback-loop.js`); `Retry-After` (segundos) é definido quando `retryAtMs` é conhecido e a resposta ainda não teve headers enviados. Sucesso de inferência também pode vir como SSE (`text/event-stream`) quando `stream=true`; `exhaustionErrorPayload` não é aplicável a stream já comprometido.

## 3. Mecanismos de fallback (confirmados no código)

Fonte: `server/dist/lib/fallback-loop.js` + `routes/proxy.js` + `lib/inbound-chat.js` + `routes/anthropic.js`.

- **Loop de fallback compartilhado** (`runFallbackLoop`) usado por `/v1/chat/completions`, `/v1/responses` e rota Anthropic-compatível.
- **Tentativas automáticas antes de falhar**: sim. O gateway tenta múltiplas rotas/modelos/chaves. Limite: `FALLBACK_MAX_RETRIES = 20` saltos de failover por requisição.
- **Orçamento de tempo (wall-clock)**: `FALLBACK_TIME_BUDGET_MS` (default `45000` ms, configurável por env/setting `fallback_time_budget_ms`). A 1ª tentativa sempre roda; a 1ª retentativa (retry) também é sempre permitida mesmo se o budget estourar; a partir da 2ª retentativa o budget pode impedir novos saltos. `0` desabilita o budget. O setting no DB tem precedência sobre a env.
- **Seleção de rota**: roteador escolhe candidato (estratégia de routing/bandit; `auto` delega ao router; cadeia de fallback/perfis). Respeita `skipKeys`/`skipModels`/`skipPlatforms` por requisição.
- **Retry por streaming truncado**: uma truncação ("stream ended unexpectedly") é retentada; streak de 3 (`TRUNCATION_STREAK_LIMIT`) em 5 min (`TRUNCATION_BENCH_MS`) penaliza a rota.
- **Reasoning-hold**: até 15s (`REASONING_HOLD_MAX_MS`) de reasoning sem saída visível antes de "commitar" o stream para não travar clientes.
- **Circuit breaker** por requisição (`newBreaker`) interrompe quando aberto; resposta terminal `503` `upstream_unhealthy`.
- **Stickness de sessão** e restauração de `reasoning_content` para modelos thinking (ex.: DeepSeek via OpenCode Zen) para evitar 400 em turnos seguintes.
- **Cache de resposta / idempotência**: camada de cache (opt-in via env/setting; headers `X-Routed-Via: cache`, `X-FreeLLM-Cache: HIT`) e dedupe por `Idempotency-Key` + fingerprint (apenas non-streaming; header `X-Routed-Via: idempotency`; conflito de payload → `409`). `X-FreeLLM-Compress` indica compressão.

## 4. Classificação de falhas e comportamento por tipo

| Falha | Tratamento (retry/fallback) | Efeito de cooldown/estado |
|---|---|---|
| **429 / rate limit / quota** | retryable; falha sobre para outra rota | cooldown via `cooldownDecisionForLimit`; se sinal de quota diária esgotada → bench até próximo reset (UTC midnight; Google: midnight Pacific) ou honra `Retry-After` (authoritative). 429 real alimenta heurística de exaustão; timeout/5xx não. |
| **402 payment required** (saldo/crédito) | retryable (falha sobre) | bench longo (`getPaymentRequiredCooldownMs`, teto por operador) source `credit`. APINex 402 "daily check-in required" → 15 min, source `checkin`, NÃO limpo por probe de saldo. |
| **403 model access forbidden** (tier) | retryable; modelo pulado para esta requisição | bench de tier (dia, sob teto) source `tier`; modelo marcado `skipModel` na requisição. |
| **403 account suspended** | tratado como crédito/conta | bench longo (como 402). |
| **404 model_not_found (upstream)** | retryable; modelo pulado na requisição | marca sinal de aposentadoria do modelo; conta `model_not_found` por plataforma — >=3 modelos distintos 404 na mesma requisição ⇒ pula a plataforma inteira (exceto `custom`). |
| **5xx / timeout / transporte / provider degraded** | retryable; falha sobre | falha de nível de provedor ⇒ pula a PLATAFORMA inteira na requisição; registra cooldown/penalidade. |
| **Context too large / 413 size** | falha sobre; modelo pulado na requisição | aprende tamanho reportado pelo provedor para ajustar roteamento; sem bench de saúde. |
| **Erro de argumento de tool / formato (request-level, `skipModelForRequest`)** | falha sobre | pula o modelo só nesta requisição, **sem** cooldown/penalidade. |
| **Bad request de provedor (não-cliente)** | depende | pode aprender limite/size; tratado conforme classificação. |
| **Chave de provedor inválida (401 upstream)** | falha sobre | chaves de provedor em revalidação; se todas falharem em auth → terminal `502 provider_authentication_failed`. |
| **Abort do cliente / hedge** | não penaliza como falha do provedor | interrompe; hedge só "conta" contra provedor se ficou silencioso por grande fração do budget. |
| **Sucesso** | — | limpa janela de falhas do modelo, registra sucesso/latência/tokens, marca key saudável. |

Outros mecanismos:
- **Bench por modelo (sliding window)**: ≥3 falhas retryable em 15 min ⇒ bench do modelo em TODAS as chaves roteáveis por 10 min (source `heuristic`), sem encurtar bench mais longo existente.
- **Streak de completion vazia**: isenção `skipBench` só até 3 consecutivas; depois passa a penalizar.
- **Aprendizado**: aprende limites (TPM/RPM/RPD/TPD) e teto de output/contexto a partir de erros do provedor; persiste cooldowns em `rate_limit_cooldowns` (`source`: authoritative/heuristic/credit/tier/checkin).

## 5. Como a indisponibilidade temporária é comunicada

- **HTTP 429** + `Retry-After` (segundos) + `error.retryAtMs` (epoch ms) quando **todos** os candidatos estão indisponíveis até um momento conhecido (rate limit/quota/credit/tier/check-in). Códigos: `rate_limit_exceeded`, `quota_exceeded`, `provider_checkin_required`, `routing_exhausted`.
- **HTTP 502** `provider_error` (`upstream_failed`/`provider_authentication_failed`) quando as falhas são mistas/desconhecidas (5xx/timeout/transporte) ou todas as chaves de provedor são inválidas — o gateway não promete recuperação por espera com ETA. Também `502 server_error` em falhas específicas de `fusion`.
- **HTTP 503** `service_unavailable` (`provider_degraded`, `upstream_unhealthy`, `no_providers_configured`) em provedor degradado, circuit breaker aberto ou ausência de provedor configurado; não indica ETA de recuperação.
- **HTTP 413/404/400** para causas permanentes da requisição/modelo/payload; **409** para conflito de idempotência.
- **Headers**: `X-Request-ID` (sempre; ecoado como `execution_id`), `X-RateLimit-*` do próprio gateway, `Retry-After` quando há `retryAtMs`; em respostas roteadas/cache, `_routed_via`/`X-Routed-Via`, `X-FreeLLM-Cache`, `X-FreeLLM-Compress`.
- **Estado interno** (admin DB): `rate_limit_cooldowns` (platform/model/key/expires/source), `request_attempts` (outcome por tentativa: ok/rate_limited/error...), `requests` (status/latência/tokens/erro).
- O cliente **não** precisa conhecer provedor interno: recebe erro normalizado OpenAI-like + `Retry-After`/status/código.

## 6. Limites e configurações (instância observada)

- `FALLBACK_MAX_RETRIES = 20` (hardcoded).
- `FALLBACK_TIME_BUDGET_MS` default `45000` (env/setting `fallback_time_budget_ms`; 0 desativa; setting no DB prevalece).
- `MODEL_FAILURE_WINDOW_MS=15min`, `MODEL_FAILURE_THRESHOLD=3`, `MODEL_FAILURE_COOLDOWN_MS=10min`.
- `TRUNCATION_STREAK_LIMIT=3`, `TRUNCATION_BENCH_MS=5min`.
- `EMPTY_COMPLETION_STREAK_LIMIT=3`.
- `REASONING_HOLD_MAX_MS=15000`.
- Gateway rate limit observado: 120 req / janela (headers `X-RateLimit-*`).
- Limites por modelo/chave (RPM/RPD/TPM/TPD, context_window, monthly budget) existem no schema (`models`/`api_keys`) e são usados pelo router/scorer/cooldown; podem ser aprendidos dos erros.
- Auth: Bearer unificado; chaves de provedor criptografadas no DB (`ENCRYPTION_KEY` no container).
- Cache de resposta é opt-in (env/setting) e idempotência (`Idempotency-Key`) vale só para non-streaming.

## 7. Limitações operacionais / riscos

- A instância é um gateway comunitário "best-effort" (modelos free/remotos mudam, podem sumir, ter quota diária, ou exigir check-in). Disponibilidade **não** é garantida por modelo específico.
- `model_not_found`/429/402 podem ocorrer por exaustão de cota, modelo aposentado ou gate de tier/conta; o gateway mascara parte disso via fallback, mas pode esgotar em `429` (com ETA), `502` (upstream/desconhecido) ou `503` (degradado/breaker/sem provedor).
- Stream pode truncar ou ficar só em "reasoning" até o hold; clientes devem tratar SSE/finish_reason defensivos. O cliente Python deste repositório **não** implementa streaming e rejeita `stream=true` explicitamente.
- O orçamento de tempo default (45s) limita cadeias longas de failover; aumentá-lo amplia latência de cauda.
- Capacidades variam por modelo (tools/vision/context_window) — consultar `/v1/models` (`supported_parameters`, `context_window`, `available`).
- `/api/*` é superfície administrativa (sessão) — não expor; usar apenas `/v1/*` com a chave unificada para inferência.
- Em `401` de chave de cliente, não há `execution_id` no corpo; nos demais erros de gateway há.

## 8. Diretrizes de integração Python (baseadas no comportamento real)

1. **Usar o endpoint OpenAI-compatível** `POST {base}/v1/chat/completions` com `Authorization: Bearer <FREELLM_API_KEY>`; preferir `model="auto"` para delegar roteamento/fallback ao gateway (ou um modelo explícito de `/v1/models`).
2. **Timeouts cliente**: definir timeout HTTP > budget do gateway (recomendado `>= 60s`; gateway pode gastar ~45s em failover). Não usar timeout muito curto ou confundirá com falha do gateway.
3. **Retry com backoff**: tratar `408`, `429`, `500/502/503/504` e timeout/erro de transporte como transitórios. Respeitar `Retry-After`/`error.retryAtMs`; se o ETA exceder o limite aceitável de espera do cliente (ex.: 30s), devolver o erro em vez de dormir menos que o servidor pediu. Sem ETA, backoff exponencial com jitter (ex.: teto 30s) e limite de tentativas — nunca loop infinito.
4. **Não retry cego em 4xx**: `400` (payload/`provider_rejected_request`), `401`, `403` terminal, `404` (`model_not_found`), `409` (`idempotency_key_conflict`) e `413` (`context_length_exceeded`) são definitivos; `408` é transitório.
5. **Correlação e idempotência**: enviar `X-Request-ID` por chamada de negócio (o gateway ecoa como `execution_id`); registrar `X-Request-ID`/`execution_id` sem logar a chave. Para repeats seguros em non-streaming, enviar `Idempotency-Key` estável (mesmo payload; payload diferente → `409`).
6. **Interpretar o envelope de erro** `error.type/code/message` + `error.retryAtMs` e `status`; distinguir `429` (ETA conhecido) de `502`/`503` (sem ETA) para decidir espera vs backoff.
7. **Não assumir modelo efetivo**: ler `model`/`_routed_via` da resposta; o roteador pode escolher outro (especialmente com `auto`).
8. **Streaming**: não suportado pelo cliente atual (rejeitado com `streaming_unsupported`). Se implementado em outro cliente, tratar `[DONE]`, truncamento, `finish_reason=length` e ausência de conteúdo (reasoning-only) defensivamente.
9. **Segredos**: carregar `FREELLM_BASE_URL`/`FREELLM_API_KEY` de ambiente/`.env`; nunca logar chave.
10. **Separação de responsabilidades (SOLID)**: config (`config.py`), modelos (`models.py`), erros (`errors.py`), transporte HTTP (`transport.py`), protocolo (`interfaces.py`), política de retry/cliente (`client.py`) e app FastAPI (`app/main.py`); injetar transporte para teste.
