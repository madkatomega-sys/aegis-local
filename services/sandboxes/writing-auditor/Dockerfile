# onnxruntime has no wheels for Python 3.15 yet (1.32.0 stops at 3.14); the other images use 3.15.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin aegis \
 && mkdir -p /data && chown 10001:10001 /data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY vault.py embed.py vectors.py nli.py server.py ./

USER 10001
VOLUME ["/data"]
EXPOSE 8000
CMD ["python", "server.py"]
