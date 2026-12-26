# 说明：本镜像**未**包含 LibreOffice，因此容器里的 /api/v1/health 会如实报告
# libreoffice=unavailable，0.4 的渲染能力不会假装可用。
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/apps/api:/app

WORKDIR /app

COPY pyproject.toml README.md ./
COPY apps/api ./apps/api
COPY packages ./packages
COPY workers ./workers

RUN pip install --no-cache-dir -e . \
    && useradd --create-home --uid 10001 appuser \
    && mkdir -p /app/var/artifacts \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
