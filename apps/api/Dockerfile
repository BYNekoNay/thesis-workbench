# 说明：轻量默认镜像（INSTALL_LIBREOFFICE=false）**未**包含 LibreOffice，因此容器里的
# /api/v1/health 会如实报告 libreoffice=unavailable，0.4 的渲染能力不会假装可用。
# 全功能镜像：构建时传入 --build-arg INSTALL_LIBREOFFICE=true（见 docker-compose.full.yml），
# 在镜像构建层固化安装 libreoffice-writer + 中文字体（构建期完成，不依赖运行时下载）。
ARG INSTALL_LIBREOFFICE=false
FROM python:3.12-slim
ARG INSTALL_LIBREOFFICE

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/apps/api:/app

WORKDIR /app

RUN if [ "$INSTALL_LIBREOFFICE" = "true" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends \
            libreoffice-writer \
            fonts-noto-cjk \
            fonts-liberation \
        && fc-cache -fv \
        && rm -rf /var/lib/apt/lists/*; \
    fi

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
