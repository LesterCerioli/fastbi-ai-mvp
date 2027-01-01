FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY src ./src

ENV OAUTH_API_BASE_URL="" \
    CLIENT_ID_1="" \
    SECRET_1="" \
    FREELLM_BASE_URL="" \
    FREELLM_API_KEY="" \
    DB_HOST="" \
    DB_PORT="" \
    DB_USER="" \
    DB_PASSWORD="" \
    DB_NAME="" \
    DB_TIMEZONE="" \
    DB_POOL_MIN_SIZE="" \
    DB_POOL_MAX_SIZE="" \
    DB_COMMAND_TIMEOUT_SECONDS="" \
    DB_HOST_Go="" \
    DB_PORT_Go="" \
    DB_USER_Go="" \
    DB_PASSWORD_Go="" \
    DB_NAME_Go="" \
    DB_TIMEZONE_Go="" \
    APP_ENV="" \
    LOG_LEVEL="" \
    AI_OPERATIONS_MAX_CONCURRENT="" \
    DB_POOL_MIN_SIZE="" \
    DB_POOL_MAX_SIZE="" \
    AI_RECOVERY_MAX_ATTEMPTS="" \
    AI_RECOVERY_INITIAL_DELAY_SECONDS="" \
    AI_RECOVERY_MULTIPLIER="" \
    AI_RECOVERY_MAX_DELAY_SECONDS="" \
    AI_RECOVERY_JITTER_RATIO="" \
    AI_RECOVERY_MAX_TOTAL_SECONDS="" \
    AI_RECOVERY_MAX_RETRY_AFTER_SECONDS="" \
    AI_RECOVERY_RESPECT_RETRY_AFTER="" \
    SWAGGER_USER="" \
    SWAGGER_PASSWORD="" 

EXPOSE 3333

CMD ["uvicorn", "app.main:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "3333"]
