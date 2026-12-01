# syntax=docker/dockerfile:1

# --- frontend: build the React app once, on the build machine's native arch ---
FROM --platform=$BUILDPLATFORM node:22-alpine AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- runtime: Python API + the built static files ---
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LAYERLOG_DATA_DIR=/data \
    LAYERLOG_STATIC_DIR=/app/static \
    LAYERLOG_PORT=8000
WORKDIR /app
COPY backend/pyproject.toml ./backend/
COPY backend/layerlog ./backend/layerlog
RUN pip install ./backend && rm -rf ./backend
COPY --from=frontend /src/dist ./static
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"LAYERLOG_PORT\",\"8000\")}/api/health', timeout=4)"
CMD ["python", "-m", "layerlog.main"]
