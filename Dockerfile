# The web app and the server in one image, because one process serves both.
FROM oven/bun:1.4.4-alpine AS web
WORKDIR /web
COPY web/package.json web/bun.lock ./
RUN bun install --frozen-lockfile
COPY web ./
RUN bun run build

FROM ghcr.io/astral-sh/uv:0.13.6-python3.14-trixie-slim AS python
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.14-slim-trixie
ENV PATH=/app/backend/.venv/bin:$PATH PYTHONUNBUFFERED=1 APP_ENV=production
WORKDIR /app/backend
RUN useradd --system --uid 10001 --no-create-home echosaathi \
    && install -d -o echosaathi /app/backend/cache
COPY --from=python /app/backend/.venv ./.venv
COPY backend ./
COPY --from=web /web/dist /app/web/dist
USER echosaathi
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8080/readyz', timeout=4)"]
CMD ["python", "server.py"]
