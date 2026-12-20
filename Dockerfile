# syntax=docker/dockerfile:1

FROM python:3.11-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 ethtool \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.lock.txt requirements-dev.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.lock.txt

FROM base AS dev
RUN pip install --no-cache-dir -r /app/requirements-dev.txt
COPY src/ /app/src/
COPY tests/ /app/tests/
COPY scripts/ /app/scripts/
COPY docker/ /app/docker/
RUN chmod +x /app/docker/*.sh
ENV APP_CONFIG=/app/configs/default.yaml
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["/app/docker/dev.sh"]

FROM base AS runtime
COPY src/ /app/src/
COPY configs/ /app/configs/
COPY scripts/ /app/scripts/
COPY docker/ /app/docker/
RUN chmod +x /app/docker/*.sh
ENV APP_CONFIG=/app/configs/default.yaml
EXPOSE 8080
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["/app/docker/start.sh"]
