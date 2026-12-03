FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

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