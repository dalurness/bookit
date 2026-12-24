# One image for the API (which also serves the PWA) and the worker.
#   docker build -t bookit .
#   docker run bookit bookit-service api      (default)
#   docker run bookit bookit-service worker

FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.13-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "uv>=0.11,<0.12"
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --extra service --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --extra service
COPY --from=web /web/dist /app/web
RUN useradd --create-home --uid 1000 bookit && mkdir /data && chown bookit /data
USER bookit
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    BOOKIT_WEB_DIR=/app/web \
    BOOKIT_DATA_DIR=/data
EXPOSE 8000
CMD ["bookit-service", "api"]
