FROM python:3.13-slim

ARG VCS_REF=unknown
ARG VERSION=1.2.1
ARG CREATED=unknown

LABEL org.opencontainers.image.title="Stock1" \
      org.opencontainers.image.description="Self-hosted A-share research and paper trading service" \
      org.opencontainers.image.source="https://github.com/QFQC/test" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.created="${CREATED}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MALLOC_ARENA_MAX=2 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    STOCK1_API_HOST=0.0.0.0 \
    STOCK1_API_PORT=8000 \
    STOCK1_DATABASE_AUTO_INIT=false \
    STOCK1_BUILD_COMMIT_SHA=${VCS_REF}

WORKDIR /app

RUN groupadd --gid 10001 stock1 && \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /app --shell /usr/sbin/nologin stock1 && \
    mkdir -p /app/data && chown -R 10001:10001 /app

COPY requirements.txt requirements-market-data.txt ./
# Include the separately maintained market-data extra in the deployable image;
# the Tushare scheduler job remains disabled unless explicitly opted in.
RUN python -m pip install --upgrade pip && \
    python -m pip install -r requirements.txt -r requirements-market-data.txt

COPY --chown=stock1:stock1 . .
# Patch the reviewed BaoStock SDK receive loop at image-build time. The patcher
# fails the build if the installed SDK source no longer matches the expected shape.
RUN python scripts/patch_baostock_eof.py

USER stock1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3).read()"

CMD ["python", "-m", "ashare.web"]
