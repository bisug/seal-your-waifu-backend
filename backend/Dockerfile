# Stage 1: Pinned uv binary
FROM ghcr.io/astral-sh/uv:0.13.5 AS uv

# Stage 2: Dependency Builder
FROM python:3.15.2-slim-bookworm AS python-builder

COPY --from=uv /uv /uvx /bin/

WORKDIR /app

# Install build dependencies for binary Python packages when prebuilt wheels are unavailable
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libffi-dev \
    libssl-dev \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Copy the lockfile and resolve from it (--locked fails if pyproject and
# uv.lock drift apart) so image builds are reproducible.
COPY pyproject.toml uv.lock ./

# --no-install-project keeps only dependencies in this stage
RUN uv sync --locked --no-install-project --no-default-groups

# Stage 3: Final Production Image
FROM python:3.15.2-slim-bookworm

RUN python -c "import sys; assert sys.version_info[:3] == (3, 15, 2), sys.version"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:${PATH}"

WORKDIR /app

# Install runtime dependencies (curl for healthchecks)
RUN apt-get update && apt-get install -y --no-install-recommends curl && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# Create a non-root user for security
RUN useradd -m -u 1000 botuser

# Copy application code explicitly to keep the image slim
# The context (backend/) contains the package (backend/), config.py, and scripts/
COPY --chown=botuser:botuser . /app/

# Copy the dependency environment from the builder LAST so a host venv
# that slipped into the build context can never shadow it
COPY --from=python-builder --chown=botuser:botuser /app/.venv /app/.venv

USER botuser

# Expose port (Heroku sets $PORT automatically, but we define a default for local testing)
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:${PORT:-8080}/readyz || exit 1

CMD ["sh", "-c", "uvicorn backend.webapp.main:app --host 0.0.0.0 --port ${PORT:-8080} --loop uvloop --http httptools --no-server-header --no-date-header"]
