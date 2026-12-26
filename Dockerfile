FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY pyproject.toml README.md ./
COPY app ./app
COPY worker ./worker
COPY receiver ./receiver
COPY alembic ./alembic
COPY alembic.ini ./
COPY sql ./sql
COPY scripts/entrypoint.sh /entrypoint.sh

RUN pip install --no-cache-dir . \
    && chmod +x /entrypoint.sh

EXPOSE 8000 8081

ENTRYPOINT ["/entrypoint.sh"]
CMD ["api"]
