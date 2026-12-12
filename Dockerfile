FROM python:3.12-slim

ARG ECHARTS_VERSION=5.6.0
ARG ECHARTS_SHA256=bf4a223524e40b77c304bec67e1222cf551f14880cf42c69dc046558e11c07b1

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DB_PATH=/data/xmr_eta.db \
    PORT=8000

WORKDIR /app

# Install Python dependencies first for better layer caching
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY app ./app
COPY scripts ./scripts

# Bundle Apache ECharts locally at build time with strict SHA-256 verification (zero external CDN calls at runtime)
RUN mkdir -p /app/app/static/vendor && \
    python -c "import hashlib, pathlib, sys, urllib.request; \
dst = pathlib.Path('/app/app/static/vendor/echarts.min.js'); \
urllib.request.urlretrieve('https://cdn.jsdelivr.net/npm/echarts@${ECHARTS_VERSION}/dist/echarts.min.js', dst); \
digest = hashlib.sha256(dst.read_bytes()).hexdigest(); \
digest == '${ECHARTS_SHA256}' or sys.exit(f'ECharts SHA-256 mismatch: got {digest}')"

# Create non-root user, persistent data directory, and privilege-dropping entrypoint
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh && \
    useradd --create-home --uid 1000 --shell /usr/sbin/nologin xmr && \
    mkdir -p /data && \
    chown -R xmr:xmr /app /data

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"8000\")}/health', timeout=4)" || exit 1

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host \"${HOST:-127.0.0.1}\" --port \"${PORT:-8000}\" --proxy-headers --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS:-127.0.0.1}\" --limit-concurrency \"${UVICORN_LIMIT_CONCURRENCY:-100}\" --timeout-keep-alive 5"]
