# Data/files container: mirrors the upstream NDJSON logs onto the shared volume.
FROM python:3.12-slim
WORKDIR /sync
RUN pip install --no-cache-dir tzdata==2025.3
COPY sync.py .
ENV WX_DATA_DIR=/data PYTHONUNBUFFERED=1
VOLUME /data
CMD ["python", "sync.py"]
