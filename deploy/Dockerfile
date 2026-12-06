FROM python:3.13-slim

ARG SING_BOX_VERSION=1.14.7
ARG TARGETARCH=amd64

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# sing-box нужен для валидации генерируемых конфигов: `sing-box check`
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates tar \
    && curl -fsSL "https://github.com/SagerNet/sing-box/releases/download/v${SING_BOX_VERSION}/sing-box-${SING_BOX_VERSION}-linux-${TARGETARCH}.tar.gz" -o /tmp/sing-box.tar.gz \
    && tar -xzf /tmp/sing-box.tar.gz -C /tmp \
    && mv "/tmp/sing-box-${SING_BOX_VERSION}-linux-${TARGETARCH}/sing-box" /usr/local/bin/sing-box \
    && chmod +x /usr/local/bin/sing-box \
    && sing-box version \
    && rm -rf /tmp/sing-box* \
    && apt-get purge -y curl \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

COPY . .

RUN addgroup --system app \
    && adduser --system --ingroup app appuser \
    && mkdir -p /app/data /app/data/backups \
    && chown -R appuser:app /app

USER appuser
ENV PYTHONUNBUFFERED=1 \
    DB_PATH=/app/data/bot.db \
    APP_HOST=0.0.0.0 \
    APP_PORT=8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3); sys.exit(0)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]