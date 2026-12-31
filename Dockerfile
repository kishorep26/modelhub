# syntax=docker/dockerfile:1
# ---- build: resolve + install pinned deps into a venv ----
FROM python:3.14.10-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN python -m venv /venv
COPY requirements.lock pyproject.toml ./
# Dependencies first, against an empty package, so this slow layer is rebuilt only when
# the lock file or pyproject changes and not on every code change.
# requirements.lock pins every transitive version; only runtime deps are installed.
RUN mkdir -p src/modelhub && touch src/modelhub/__init__.py \
    && /venv/bin/pip install -c requirements.lock ".[train,s3]" \
    && /venv/bin/pip uninstall -y modelhub \
    && rm -rf build src
# (build/ must go: setuptools would reuse its copy of the placeholder __init__.py,
# because the real file copied below has an older timestamp.)
COPY src ./src
RUN /venv/bin/pip install --no-deps .

# ---- runtime ----
FROM python:3.14.10-slim
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    MODELHUB_ARTIFACT_ROOT=/data/artifacts
RUN useradd --create-home --uid 10001 modelhub && mkdir -p /data/artifacts \
    && chown -R modelhub /data
WORKDIR /app
COPY --from=build /venv /venv
COPY configs ./configs
COPY data ./data
COPY deploy/start.sh ./start.sh
# No USER line on purpose: start.sh starts as root only to chown the (root-owned) Fly
# volume at /data, then drops to uid 10001 with setpriv before running anything else.
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=60s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/healthz',timeout=2)"
CMD ["./start.sh"]
