FROM python:3.13-slim-bookworm

ARG APP_VERSION=0.0.1
LABEL org.opencontainers.image.title="huggingface_mirror" \
      org.opencontainers.image.version="${APP_VERSION}"

ENV APP_VERSION=${APP_VERSION} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY mirror ./mirror
# Der Dienst liest die Anwendung mit der konfigurierten PUID und PGID.
RUN chmod 0755 /app \
    && find /app/mirror -type d -exec chmod 0755 {} + \
    && find /app/mirror -type f -exec chmod 0644 {} + \
    && install -d -m 0755 /xyz
COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint

EXPOSE 49002 49003
ENTRYPOINT ["docker-entrypoint"]
CMD ["python", "-m", "mirror"]
