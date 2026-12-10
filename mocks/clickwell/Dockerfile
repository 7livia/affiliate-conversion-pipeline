FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY mocks/clickwell/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY mocks/__init__.py mocks/chaos.py mocks/world_clock.py mocks/statements.py ./mocks/
COPY mocks/datagen/ ./mocks/datagen/
COPY mocks/clickwell/ ./mocks/clickwell/

CMD ["uvicorn", "mocks.clickwell.app:app", "--host", "0.0.0.0", "--port", "8000"]
