"""健康检查：区分 API / DB / Redis / LibreOffice，必检项失败返回 503。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.api import health as health_api
from app.capabilities import (
    CheckResult,
    capabilities_from_checks,
    probe_libreoffice,
    reset_libreoffice_cache,
)
from app.core.config import Settings
from app.main import create_app


def test_health_reports_every_capability(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()

    assert set(body["checks"]) >= {"api", "db", "redis", "libreoffice", "model"}
    assert body["checks"]["api"]["status"] == "ok"
    assert body["checks"]["db"]["status"] == "ok"
    assert body["checks"]["redis"]["status"] == "disabled"
    assert body["version"] == __version__
    assert body["app_env"] == "test"

    # 汇总状态必须与各分项自洽，而不是写死的常量。
    statuses = [check["status"] for check in body["checks"].values()]
    if any(check["required"] and check["status"] != "ok" for check in body["checks"].values()):
        assert body["status"] == "unavailable"
    elif any(status not in {"ok", "disabled"} for status in statuses):
        assert body["status"] == "degraded"
    else:
        assert body["status"] == "ok"


def test_health_exposes_libreoffice_gap_instead_of_hiding_it(client: TestClient) -> None:
    libreoffice = client.get("/api/v1/health").json()["checks"]["libreoffice"]
    assert libreoffice["status"] in {"ok", "unavailable", "error"}
    assert libreoffice["detail"]
    assert libreoffice["required"] is False


def test_liveness_is_minimal(client: TestClient) -> None:
    response = client.get("/api/v1/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_readiness_is_ok_when_required_checks_pass(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    assert response.json()["status"] != "unavailable"


def test_unreachable_database_makes_readiness_503(
    tmp_path: Path, settings_factory: Callable[..., Settings]
) -> None:
    """把 sqlite 指向一个普通文件作为目录：连接必然失败，但进程不能崩。"""
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    broken = settings_factory(database_url=f"sqlite:///{blocker.as_posix()}/db.sqlite")

    with TestClient(create_app(broken)) as client:
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["status"] == "unavailable"
        assert health.json()["checks"]["db"]["status"] in {"unavailable", "error"}

        ready = client.get("/api/v1/health/ready")
        assert ready.status_code == 503
        assert ready.json()["checks"]["db"]["required"] is True


def test_request_id_is_propagated(client: TestClient) -> None:
    response = client.get("/api/v1/health/live", headers={"x-request-id": "test-request-id"})
    assert response.headers["x-request-id"] == "test-request-id"

    generated = client.get("/api/v1/health/live")
    assert len(generated.headers["x-request-id"]) == 32


def test_index_points_at_health_and_docs(client: TestClient) -> None:
    body = client.get("/").json()
    assert body["version"] == __version__
    assert body["health"] == "/api/v1/health"


@pytest.mark.parametrize("path", ["/api/v1/health", "/api/v1/health/live", "/api/v1/health/ready"])
def test_health_endpoints_stay_fast(client: TestClient, path: str) -> None:
    """U-001 验收：除模型调用外无阻塞请求；Redis 未配置时不应引入探测超时。"""
    import time

    started = time.perf_counter()
    response = client.get(path)
    elapsed = time.perf_counter() - started
    assert response.status_code in {200, 503}
    assert elapsed < 1.0, f"{path} 耗时 {elapsed:.3f}s，健康检查不应阻塞"


def test_health_exposes_render_capability_from_checks(client: TestClient) -> None:
    body = client.get("/api/v1/health").json()
    assert set(body["capabilities"]) == {"render_pdf"}
    assert isinstance(body["capabilities"]["render_pdf"], bool)
    assert body["capabilities"]["render_pdf"] is (body["checks"]["libreoffice"]["status"] == "ok")


def test_capabilities_derived_from_libreoffice_check() -> None:
    assert capabilities_from_checks(
        [CheckResult(name="libreoffice", status="ok", detail="soffice 7.6")]
    ) == {"render_pdf": True}
    assert capabilities_from_checks(
        [CheckResult(name="libreoffice", status="unavailable", detail="未找到 soffice")]
    ) == {"render_pdf": False}
    assert capabilities_from_checks(
        [CheckResult(name="libreoffice", status="error", detail="退出码 1")]
    ) == {"render_pdf": False}
    assert capabilities_from_checks([CheckResult(name="api", status="ok", detail="alive")]) == {
        "render_pdf": False
    }


def test_health_capability_reflects_probe_results(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_checks = [
        CheckResult(name="api", status="ok", detail="alive", required=True),
        CheckResult(name="db", status="ok", detail="ok", required=True),
        CheckResult(name="redis", status="disabled", detail="未配置"),
        CheckResult(name="model", status="ok", detail="mock"),
    ]

    def fake_probe(engine, settings):
        return [
            *base_checks,
            CheckResult(name="libreoffice", status="ok", detail="soffice 7.6"),
        ]

    monkeypatch.setattr(health_api, "probe_all", fake_probe)
    body = client.get("/api/v1/health").json()
    assert body["capabilities"] == {"render_pdf": True}

    def fake_missing(engine, settings):
        return [
            *base_checks,
            CheckResult(name="libreoffice", status="unavailable", detail="未找到 soffice"),
        ]

    monkeypatch.setattr(health_api, "probe_all", fake_missing)
    body = client.get("/api/v1/health").json()
    assert body["capabilities"] == {"render_pdf": False}


def test_probe_libreoffice_uses_cache_and_short_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reset_libreoffice_cache()
    calls: list[float] = []
    fake_binary = tmp_path / "soffice"

    def fake_find(override: Path | None = None) -> Path:
        return fake_binary

    def fake_check(path: Path | None, *, timeout_s: float = 15.0) -> CheckResult:
        calls.append(timeout_s)
        return CheckResult(name="libreoffice", status="ok", detail="soffice fake", latency_ms=1.0)

    monkeypatch.setattr("app.capabilities.find_soffice", fake_find)
    monkeypatch.setattr("app.capabilities.check_libreoffice", fake_check)
    try:
        first = probe_libreoffice(None, timeout_s=0.5)
        second = probe_libreoffice(None, timeout_s=0.5)
        assert first.status == "ok"
        assert second.status == "ok"
        assert calls == [0.5]

        reset_libreoffice_cache()
        probe_libreoffice(None, timeout_s=0.5)
        assert calls == [0.5, 0.5]
    finally:
        reset_libreoffice_cache()
