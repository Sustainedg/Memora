FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 BMP_DATA_DIR=/var/lib/basic-memory-platform
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 platform \
    && mkdir -p /var/lib/basic-memory-platform \
    && chown -R platform:platform /var/lib/basic-memory-platform
USER platform
VOLUME ["/var/lib/basic-memory-platform"]
EXPOSE 8787
CMD ["basic-memory-platform"]
