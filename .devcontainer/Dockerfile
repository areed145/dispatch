# Ops OS dev container: Python 3.13, nats-server for the tests that need a real broker, uv, and the
# Postgres client. Written by relay/tools/sync_devkit.py; change it there, not here.
FROM mcr.microsoft.com/devcontainers/python:1-3.13-bookworm

ARG NATS_VERSION=v2.14.11
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    curl -fsSL -o /tmp/nats.tgz "https://github.com/nats-io/nats-server/releases/download/${NATS_VERSION}/nats-server-${NATS_VERSION}-linux-${arch}.tar.gz"; \
    tar -xzf /tmp/nats.tgz -C /tmp; \
    install "/tmp/nats-server-${NATS_VERSION}-linux-${arch}/nats-server" /usr/local/bin/; \
    rm -rf /tmp/nats*; \
    apt-get update; \
    apt-get install -y --no-install-recommends postgresql-client make; \
    rm -rf /var/lib/apt/lists/*; \
    pip install --no-cache-dir uv pre-commit
