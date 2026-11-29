# ==============================================================================
# Stage 1: Builder - Compile & install Python wheels into isolated virtualenv
# ==============================================================================
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --upgrade pip && \
    pip install -r requirements.txt

# ==============================================================================
# Stage 2: Production Runtime - Minimal image running under non-root user
# ==============================================================================
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Ho_Chi_Minh \
    PATH="/opt/venv/bin:$PATH" \
    SQLITE_DB_PATH=/app/data/biometric_history.db \
    LOCAL_EXPORT_DIR=/app/data/exports

WORKDIR /app

# Install tzdata for accurate Asia/Ho_Chi_Minh timezone handling & create non-root user
RUN apt-get update && \
    apt-get install -y --no-install-recommends tzdata && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid appgroup --shell /sbin/nologin --create-home appuser && \
    mkdir -p /app/data/exports && \
    chown -R appuser:appgroup /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=appuser:appgroup src/ /app/src/
COPY --chown=appuser:appgroup README.md /app/README.md

USER appuser

EXPOSE 8000 8080

CMD ["python", "-m", "src.main", "--days", "70", "--dry-run"]
