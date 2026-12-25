# 便捷入口。Windows 上 make 通常不存在，日常请直接用 scripts/*.ps1。
# 这里用 powershell.exe（5.1）而不是 pwsh，因为前者在任何 Windows 上都有；
# 装了 PowerShell 7 也可以用 pwsh 直接跑同名脚本。

ifeq ($(OS),Windows_NT)
PS := powershell -NoProfile -ExecutionPolicy Bypass -File
BOOTSTRAP := $(PS) scripts/bootstrap.ps1
DEV := $(PS) scripts/dev.ps1
TEST := $(PS) scripts/test.ps1
SMOKE := $(PS) scripts/smoke.ps1
LINT := $(PS) scripts/test.ps1 -SkipWeb
MIGRATE := .venv/Scripts/python -m alembic -c apps/api/alembic.ini upgrade head
else
BOOTSTRAP := python3 -m venv .venv && .venv/bin/python -m pip install -e ".[dev]" && pnpm install
DEV := .venv/bin/python -m alembic -c apps/api/alembic.ini upgrade head && \
	.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
TEST := .venv/bin/python -m pytest -q && .venv/bin/python -m ruff check . && \
	.venv/bin/python -m ruff format --check . && .venv/bin/python -m pyright && \
	pnpm typecheck && pnpm lint && pnpm --filter @tsw/web test
SMOKE := .venv/bin/python -m pytest -q tests/integration/test_health.py
LINT := .venv/bin/python -m ruff check . && .venv/bin/python -m ruff format --check .
MIGRATE := .venv/bin/python -m alembic -c apps/api/alembic.ini upgrade head
endif

.PHONY: bootstrap dev test smoke lint migrate

bootstrap:
	$(BOOTSTRAP)

dev:
	$(DEV)

test:
	$(TEST)

smoke:
	$(SMOKE)

lint:
	$(LINT)

migrate:
	$(MIGRATE)
