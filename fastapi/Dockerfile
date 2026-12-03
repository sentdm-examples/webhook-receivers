FROM python:3.15-slim
WORKDIR /app
COPY pyproject.toml ./
COPY receiver ./receiver
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 app && mkdir /app/data && chown app /app/data
USER app
ENV PORT=8000 DATABASE_PATH=/app/data/events.db
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ['PORT']+'/healthz')"
CMD ["sh", "-c", "exec uvicorn receiver.main:app --host 0.0.0.0 --port ${PORT}"]
