"""CORS：规则保存用的 PUT 预检与真实请求都要允许跨域。"""

from __future__ import annotations

from fastapi.testclient import TestClient

ORIGIN = "http://localhost:3000"


def test_rules_put_preflight_allows_put(agent_client: TestClient) -> None:
    response = agent_client.options(
        "/api/v1/tasks/task_any/rules",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == ORIGIN
    allowed = {
        item.strip().upper()
        for item in response.headers["access-control-allow-methods"].split(",")
        if item.strip()
    }
    assert "PUT" in allowed
    assert "content-type" in response.headers["access-control-allow-headers"].lower()


def test_rule_save_put_returns_cors_headers(agent_client: TestClient) -> None:
    created = agent_client.post("/api/v1/tasks", json={"goal": "CORS 保存规则"})
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]
    seeded = agent_client.post(
        f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "panzhihua_thesis"}
    )
    assert seeded.status_code == 200, seeded.text
    before = seeded.json()["version"]

    saved = agent_client.put(
        f"/api/v1/tasks/{task_id}/rules",
        headers={"Origin": ORIGIN},
        json={
            "rules": [
                {
                    "path": "page.margins.top_mm",
                    "value": 28.0,
                    "status": "confirmed",
                }
            ]
        },
    )

    assert saved.status_code == 200, saved.text
    assert saved.headers["access-control-allow-origin"] == ORIGIN
    assert saved.json()["version"] == before + 1
    assert saved.json()["status"] == "draft"
