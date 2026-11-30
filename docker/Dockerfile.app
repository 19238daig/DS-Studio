# Application image: multi-stage frontend build + Python runtime.
# Used by docker-compose.yml for api + worker services (sandbox image stays
# separate: docker/Dockerfile -> ds-analysis:local).
ARG NODE_IMAGE=node:22-slim
ARG PYTHON_IMAGE=python:3.12-slim
ARG DOCKER_CLI_IMAGE=docker:27-cli
FROM ${DOCKER_CLI_IMAGE} AS docker-cli
FROM ${NODE_IMAGE} AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM ${PYTHON_IMAGE}
USER root
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MPLBACKEND=Agg MPLCONFIGDIR=/tmp/matplotlib
WORKDIR /app
COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir -r /tmp/requirements.lock
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
# Noto CJK fonts for Chinese chart labels inside the sandbox-adjacent runtime.
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk=1:20240730+repack1-1 curl \
    && rm -rf /var/lib/apt/lists/*
COPY src/ src/
COPY config/ config/
COPY templates/ templates/
COPY skills/ skills/
COPY db/ db/
COPY worker.py pyproject.toml ./
COPY scripts/ scripts/
COPY --from=frontend /build/dist frontend/dist
EXPOSE 8000
RUN mkdir -p /workspace && chown 1000:1000 /workspace
USER 1000:1000
ENTRYPOINT []
CMD ["python", "-m", "uvicorn", "src.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
