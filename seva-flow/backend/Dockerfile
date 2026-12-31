# syntax=docker/dockerfile:1.7

# ---------- Stage 1: Dependency builder ----------
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

# Install runtime dependencies into an isolated virtual environment
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
# Production stage excludes dev tooling only via separate wheel install
RUN pip install --upgrade pip==25.1.1 \
    && pip install -r requirements.txt

# ---------- Stage 2: Minimal production runtime ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PDF_TAMIL_FONT_PATH="/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf" \
    FORWARDED_ALLOW_IPS="127.0.0.1"

# Install Unicode Tamil fonts for ReportLab PDF receipts/reports and create non-root user
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-core \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 sevaflow \
    && useradd --system --uid 10001 --gid sevaflow --no-create-home --shell /usr/sbin/nologin sevaflow

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=sevaflow:sevaflow app ./app
COPY --chown=sevaflow:sevaflow migrations ./migrations
COPY --chown=sevaflow:sevaflow scripts ./scripts
COPY --chown=sevaflow:sevaflow alembic.ini ./alembic.ini

USER sevaflow

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS:-127.0.0.1}\" --no-server-header"]
