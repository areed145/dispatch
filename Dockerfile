FROM python:3.13-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[all]" && useradd --system --home /var/lib/dispatch dispatch && mkdir -p /var/lib/dispatch /etc/dispatch \
    && chown dispatch /var/lib/dispatch
USER dispatch
ENV DISPATCH_CONFIG=/etc/dispatch/dispatch.yaml DISPATCH_STORE=sqlite:////var/lib/dispatch/dispatch.db PYTHONUNBUFFERED=1
EXPOSE 8100
VOLUME ["/var/lib/dispatch"]
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/healthz')"
CMD ["dispatch", "serve"]
