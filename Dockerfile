# Quadrapp Edge Gateway as a service (for example on the EC2 next to the backend's broker).
# Configure it with environment variables (see .env.example); the outbox lives in /data.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EDGE_PORT=5000 \
    EDGE_DATABASE_PATH=/data/quadrapp_edge.db

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN useradd --system --uid 10001 --create-home edge \
    && mkdir -p /data && chown edge /data
USER edge

# The SQLite outbox: readings not yet acknowledged by the backend survive a restart.
VOLUME ["/data"]
EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/health', timeout=4)"

# One worker process: it owns the outbox publisher and heartbeat threads (more would publish twice).
CMD ["gunicorn", "--workers", "1", "--threads", "8", "--bind", "0.0.0.0:5000", \
     "--access-logfile", "-", "app:create_running_app()"]
