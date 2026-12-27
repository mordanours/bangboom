FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

COPY pyproject.toml ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir \
      "fastapi>=0.115.0" \
      "uvicorn[standard]>=0.32.0" \
      "httpx>=0.27.0" \
      "pydantic>=2.9.0" \
      "cryptography>=43.0.0" \
      "PyJWT>=2.9.0" \
      "croniter>=3.0.0" \
      "beautifulsoup4>=4.12.3" \
      "python-multipart>=0.0.12" \
      "tzdata>=2024.2"

COPY app ./app

RUN mkdir -p /data/db /data/memory /data/files/general /data/files/spaces

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
