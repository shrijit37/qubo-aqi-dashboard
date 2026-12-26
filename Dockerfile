# ---- Stage 1: build the React + PWA frontend ----
FROM node:22-alpine AS ui

WORKDIR /ui
COPY package.json package-lock.json ./
RUN npm ci
COPY index.html vite.config.js ./
COPY public/ ./public/
COPY src/ ./src/
# Build args let Coolify identify the deployment in the footer. Both default to
# empty so Vite can derive APP_ENV from the tracked branch and fall back to
# CI-provided commit vars; an explicitly supplied APP_ENV/APP_COMMIT still wins.
ARG APP_ENV=
ARG APP_COMMIT=""
ENV APP_ENV=$APP_ENV
ENV APP_COMMIT=$APP_COMMIT
RUN npm run build

# ---- Stage 2: Python service serving the built app ----
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    STATIC_DIR=/app/dist

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py aqi_auth.py night_air.py forecast.py forecast_store.py \
     freshness.py control.py control_store.py room_model.py push.py ./
COPY scripts/evaluate_control.py ./scripts/
COPY --from=ui /ui/dist ./dist

RUN mkdir -p /data

EXPOSE 3000
VOLUME ["/data"]

CMD ["python", "app.py"]
