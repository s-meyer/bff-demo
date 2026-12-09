# Stufe 1: Svelte-SPA bauen
FROM node:24-alpine AS spa
WORKDIR /spa
COPY spa/package.json spa/package-lock.json ./
RUN npm ci
COPY spa/ .
RUN npm run build

# Stufe 2: Python-Abhängigkeiten des BFF mit uv installieren
FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim AS builder
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_PYTHON_DOWNLOADS=0
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=bff/uv.lock,target=uv.lock \
    --mount=type=bind,source=bff/pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project

# Stufe 3: Laufzeit-Image. Der BFF liefert die gebaute SPA mit aus (Same Origin).
FROM python:3.13-slim-trixie
RUN groupadd --system --gid 999 nonroot \
 && useradd --system --gid 999 --uid 999 --create-home nonroot
WORKDIR /app
COPY --from=builder --chown=nonroot:nonroot /app/.venv /app/.venv
COPY --chown=nonroot:nonroot bff/app ./app
COPY --from=spa --chown=nonroot:nonroot /spa/dist ./static
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    STATIC_DIR=/app/static
USER nonroot
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
