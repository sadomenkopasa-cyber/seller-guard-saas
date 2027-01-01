FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SELLERGUARD_PRODUCTION=1 \
    SELLERGUARD_DATA=/home/seller/data

RUN useradd --create-home --uid 1000 seller
WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY frontend/index.html ./frontend/
COPY frontend/static/ ./frontend/static/

USER seller
EXPOSE 7860
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7860", "--workers", "1", "--no-access-log", "--no-proxy-headers"]
