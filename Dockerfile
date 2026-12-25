# Stage 1: Build React + TypeScript + Tailwind SPA
FROM node:20-alpine AS frontend-builder
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Unified FastAPI + Background Worker runtime image
FROM python:3.12-slim AS runtime
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    ENABLE_EMBEDDED_WORKER=true

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend /app/backend
COPY scripts /app/scripts
COPY eval /app/eval
COPY sample_conversations.jsonl ndr_events.jsonl /app/
COPY --from=frontend-builder /src/frontend/dist /app/frontend/dist

RUN sed -i 's/\r$//' /app/backend/start-web.sh && chmod 0755 /app/backend/start-web.sh

WORKDIR /app/backend
EXPOSE 10000

CMD ["/app/backend/start-web.sh"]
