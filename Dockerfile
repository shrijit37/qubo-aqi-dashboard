# ---- Stage 1: build the React + PWA frontend ----
FROM node:22-alpine AS ui

WORKDIR /ui
COPY package.json package-lock.json ./
RUN npm ci
COPY index.html vite.config.js ./
COPY public/ ./public/
COPY src/ ./src/
# Set the build arg APP_ENV=staging for stage.aqi.shrijit.tech so the footer
# label matches the deployment. Defaults to production.
ARG APP_ENV=production
ENV APP_ENV=$APP_ENV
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

COPY app.py aqi_auth.py ./
COPY --from=ui /ui/dist ./dist

RUN mkdir -p /data

EXPOSE 3000
VOLUME ["/data"]

CMD ["python", "app.py"]
