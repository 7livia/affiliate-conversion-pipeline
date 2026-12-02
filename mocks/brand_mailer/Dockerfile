FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY mocks/brand_mailer/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY mocks/__init__.py ./mocks/__init__.py
COPY mocks/datagen/ ./mocks/datagen/
COPY mocks/brand_mailer/ ./mocks/brand_mailer/

CMD ["python", "-m", "mocks.brand_mailer.mailer"]
