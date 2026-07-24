# Stage 1 — build dependencies into a virtualenv
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --upgrade pip \
    && pip install -r requirements.txt


# Stage 2 — lean runtime image
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app \
    APP_HOME=/app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system leadforge \
    && useradd --system --gid leadforge --create-home --home-dir /home/leadforge leadforge

WORKDIR ${APP_HOME}

COPY --from=builder /opt/venv /opt/venv
COPY --chown=leadforge:leadforge . ${APP_HOME}

# Normalize Windows CRLF on the entrypoint when building from a Windows checkout.
RUN sed -i 's/\r$//' ${APP_HOME}/docker-entrypoint.sh \
    && chmod +x ${APP_HOME}/docker-entrypoint.sh \
    && chown -R leadforge:leadforge ${APP_HOME}

USER leadforge

EXPOSE 8000

ENTRYPOINT ["/bin/sh", "/app/docker-entrypoint.sh"]
CMD ["web"]
