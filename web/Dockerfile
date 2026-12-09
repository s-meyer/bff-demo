# Stufe 1: Svelte-SPA bauen
FROM node:24-alpine AS spa
WORKDIR /spa
COPY spa/package.json spa/package-lock.json* ./
RUN npm install
COPY spa/ .
RUN npm run build

# Stufe 2: Python-BFF, liefert die gebaute SPA mit aus (Same Origin)
FROM python:3.13-slim
WORKDIR /app
COPY bff/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bff/app ./app
COPY --from=spa /spa/dist ./static
ENV STATIC_DIR=/app/static
RUN useradd --create-home app
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
