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
WORKDIR /app
COPY pyproject.toml README.md ./
COPY backend ./backend
COPY compat ./compat
COPY --from=frontend /build/frontend/dist ./frontend/dist
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 platform \
    && mkdir -p /var/lib/memora \
    && chown -R platform:platform /var/lib/memora
USER platform
VOLUME ["/var/lib/memora"]
EXPOSE 8787
CMD ["memora"]
