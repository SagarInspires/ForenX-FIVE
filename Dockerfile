FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FORENX_BIND=0.0.0.0 \
    FORENX_DATA=/tmp/forenx/evidence.sqlite3

RUN apt-get update && apt-get install -y --no-install-recommends \
      libgl1 libglib2.0-0 tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system forenx \
    && useradd --system --gid forenx --no-create-home forenx

WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY forensic/ forensic/
COPY web/ web/

USER forenx
CMD ["python", "app.py"]
