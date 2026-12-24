# syntax=docker/dockerfile:1

# Multi-stage build using locked uv dependencies (no dev group, non-editable install).
FROM python:3.12-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install --no-cache-dir "uv==0.8.19"

WORKDIR /app
# hatchling requires README.md and LICENSE (license-files) when building the wheel.
# Everything copied below is explicit (never COPY the whole repo, keeping .env out of image layers).
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim AS runtime

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PAPER_AGENT_TASK_DB=/app/.cache/tasks.sqlite \
    PAPER_AGENT_PDF_CACHE_ROOT=/app/.cache/pdfs \
    PAPER_AGENT_LLM_CACHE_DB=/app/.cache/llm_cache.sqlite \
    PAPER_AGENT_SERVICE_OUT_ROOT=/app/outputs/paper-agent \
    PAPER_AGENT_SERVICE_EVIDENCE_DB=/app/.cache/evidence.sqlite

WORKDIR /app

# Non-root execution user (uid/gid 10001); writable state directories created and owned.
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid appuser --create-home --shell /usr/sbin/nologin appuser

# Only the isolated virtualenv is copied from builder (contains non-editable paper_agent + deps).
COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv

RUN mkdir -p /app/.cache /app/outputs \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).read()"]

CMD ["paper-agent", "serve", "--host", "0.0.0.0", "--port", "8000"]
