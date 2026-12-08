FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv

WORKDIR /app
# folioclient (FOLIO login, token refresh), lxml (bibframe2marc), pymongo
# installed into the image's own Python, at the versions uv.lock pins
ENV UV_PROJECT_ENVIRONMENT=/usr/local
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache

COPY settings.py bf.py folio.py tracker.py compare.py report.py server.py ./
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN useradd --system --uid 1001 --no-create-home tracker \
    && mkdir -p /data && chown tracker:tracker /data \
    && chmod +x /usr/local/bin/docker-entrypoint.sh

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    RECORD_TRACKER_PORT=8080 \
    RECORD_TRACKER_DATA_DIR=/data \
    RECORD_TRACKER_BF2MARC_DIR=/opt/bibframe2marc

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ['RECORD_TRACKER_PORT'], timeout=4)"

# starts as root only to make the mounted data directory writable, then drops to "tracker"
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "server.py"]
