# App container: Flask + DuckDB, served by gunicorn.
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py db.py ./
COPY templates templates
COPY static static
ENV WX_DATA_DIR=/data \
    WX_DB_PATH=/db/wx.duckdb \
    PYTHONUNBUFFERED=1
EXPOSE 8000
# One worker: it owns the DuckDB store and its background refresher.
# Threads serve concurrent requests from the in-memory result cache.
# The long timeout covers the first-ever load of the full history.
CMD ["gunicorn", "main:app", "--workers", "1", "--threads", "8", \
     "--bind", "0.0.0.0:8000", "--timeout", "600", "--access-logfile", "-"]
