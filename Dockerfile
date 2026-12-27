FROM python:3.12-slim

# Print logs at once instead of buffering them, and don't write .pyc files.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 FINDOC_DATA_DIR=/data
WORKDIR /srv

# Packages first: Docker reuses this slow step until requirements.txt changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# The app runs as a user without rights: it can write to /data and nowhere else that matters.
RUN useradd --uid 10001 --no-create-home findoc && mkdir /data && chown findoc /data
USER findoc

# The host chooses the port through PORT. One process only: the upload limit is counted in memory.
# --no-proxy-headers: we read the visitor's address ourselves, see app/limits.py.
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --no-proxy-headers --no-server-header"]

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import os, urllib.request as u; u.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", 8000)}/healthz', timeout=4)"
