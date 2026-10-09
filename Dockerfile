# Paper-only recorder: one process, non-root, data on a mounted volume.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

RUN useradd --system --create-home --uid 10001 engine \
    && mkdir -p /data && chown engine:engine /data
USER engine
VOLUME ["/data"]

# Public market collection needs no secret. Optional read-only reference-feed
# credentials come from REFERENCE_FEED_* environment variables at run time.
ENTRYPOINT ["prediction-engine"]
CMD ["record", "--data-dir", "/data"]
