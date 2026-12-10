FROM python:3.12-slim

# Don't write .pyc files; print logs immediately instead of buffering them.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install dependencies first, so Docker can reuse these layers
# when only your code changes.
COPY pipeline/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Download Chromium plus the Linux libraries it needs. This is the slow,
# large step (a few hundred MB), and it's cached after the first build.
RUN playwright install --with-deps chromium

COPY pipeline/ ./pipeline/
COPY rules/ ./rules/
# The digest email uses the dashboard's plain-language wording.
COPY dashboard/__init__.py dashboard/wording.py ./dashboard/

CMD ["python", "-m", "pipeline.main"]
