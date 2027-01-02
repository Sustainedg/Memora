FROM node:22-alpine AS frontend
WORKDIR /build
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend ./frontend
WORKDIR /build/frontend
RUN pnpm build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MEMORA_DATA_DIR=/var/lib/memora
ARG BASIC_MEMORY_VERSION=1.1.0
ARG PIP_INDEX_URL=""
ENV MEMORA_BUNDLED_ENGINE_DIR=/opt/memora-engine
WORKDIR /app
COPY pyproject.toml README.md ./
COPY backend ./backend
COPY compat ./compat
COPY --from=frontend /build/frontend/dist ./frontend/dist
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 platform \
    && mkdir -p /var/lib/memora \
    && chown -R platform:platform /var/lib/memora \
    && python -m venv /opt/memora-engine \
    && if [ -n "$PIP_INDEX_URL" ]; then \
         /opt/memora-engine/bin/python -m pip install --no-cache-dir --timeout 60 --retries 5 -i "$PIP_INDEX_URL" "basic-memory==${BASIC_MEMORY_VERSION}"; \
       else \
         /opt/memora-engine/bin/python -m pip install --no-cache-dir --timeout 60 --retries 5 "basic-memory==${BASIC_MEMORY_VERSION}"; \
       fi \
    && /opt/memora-engine/bin/python -c "import basic_memory" \
    && chmod -R a+rX /app \
    && chown -R root:root /opt/memora-engine \
    && chmod -R a+rX /opt/memora-engine
USER platform
VOLUME ["/var/lib/memora"]
EXPOSE 8787
CMD ["memora"]
