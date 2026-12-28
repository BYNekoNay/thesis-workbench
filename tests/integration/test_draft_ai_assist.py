"""M6-B 段落级 AI 辅助：色差返回不落库、钱包扣费/402、LLM 限流与跨用户隔离。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from app.core.rate_limit import match_rate_limit_bucket
from app.models.agent import UserWalletRow
from tests.support import build_app


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register(client: TestClient, username: str) -> dict[str, Any]:
    response = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "Passw0rd!"},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _scaffolded_task(client: TestClient, headers: dict[str, str] | None = None) -> str:
    created = client.post("/api/v1/tasks", json={"goal": "M6-B AI 辅助"}, headers=headers)
    assert created.status_code == 201, created.text
    task_id = str(created.json()["task"]["id"])
    seeded = client.post(
        f"/api/v1/tasks/{task_id}/rules/school",
        json={"preset": "engineering_thesis_general"},
        headers=headers,
    )
    assert seeded.status_code == 200, seeded.text
    scaffolded = client.post(f"/api/v1/tasks/{task_id}/draft/scaffold", json={}, headers=headers)
    assert scaffolded.status_code == 200, scaffolded.text
    return task_id


def _assist(
    client: TestClient,
    task_id: str,
    *,
    text: str = "本文提出了一种基于规则引擎的论文格式审查方法，能够识别常见格式问题。",
    mode: str = "academic",
    headers: dict[str, str] | None = None,
) -> Any:
    return client.post(
        f"/api/v1/tasks/{task_id}/draft/ai-assist",
        json={
            "text": text,
            "mode": mode,
            "instruction": "保持学术克制",
            "section_title": "第一章 绪论",
        },
        headers=headers,
    )


def test_draft_ai_assist_returns_spans_without_overwriting_draft(
    settings_factory: Callable[..., Any],
) -> None:
    assert match_rate_limit_bucket("POST", "/api/v1/tasks/t1/draft/ai-assist") == "llm"
    _app, client = build_app(settings_factory())
    with client:
        task_id = _scaffolded_task(client)
        before = client.get(f"/api/v1/tasks/{task_id}/draft").json()
        response = _assist(client, task_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["mode"] == "academic"
        assert body["original_text"] == (
            "本文提出了一种基于规则引擎的论文格式审查方法，能够识别常见格式问题。"
        )
        assert body["revised_text"] and body["revised_text"] != body["original_text"]
        assert body["degraded"] is True
        assert body["note"]
        spans = body["spans"]
        assert spans
        assert {span["op"] for span in spans} <= {"equal", "delete", "insert"}
        rebuilt_revised = "".join(
            span["text"] for span in spans if span["op"] in {"equal", "insert"}
        )
        rebuilt_original = "".join(
            span["text"] for span in spans if span["op"] in {"equal", "delete"}
        )
        assert rebuilt_revised == body["revised_text"]
        assert rebuilt_original == body["original_text"]

        after = client.get(f"/api/v1/tasks/{task_id}/draft").json()
        assert after["version"] == before["version"]
        assert after["draft"] == before["draft"]

        blank = client.post(
            f"/api/v1/tasks/{task_id}/draft/ai-assist",
            json={"text": "   ", "mode": "polish"},
        )
        assert blank.status_code == 422
        too_long = client.post(
            f"/api/v1/tasks/{task_id}/draft/ai-assist",
            json={"text": "字" * 8001, "mode": "polish"},
        )
        assert too_long.status_code == 422


def test_draft_ai_assist_bills_ledger_and_wallet_and_blocks_when_empty(
    settings_factory: Callable[..., Any],
) -> None:
    settings = settings_factory(
        auth_enabled=True,
        auth_jwt_secret="draft-assist-secret",
        wallet_enforce_balance=True,
        wallet_signup_bonus_tokens=50000,
    )
    app, client = build_app(settings)
    with client:
        alice = _register(client, "alice_assist")
        token_a = alice["access_token"]
        user_a_id = alice["user"]["id"]
        task_id = _scaffolded_task(client, headers=_auth(token_a))

        response = _assist(client, task_id, headers=_auth(token_a))
        assert response.status_code == 200, response.text
        wallet = client.get("/api/v1/wallet", headers=_auth(token_a)).json()
        assert wallet["token_balance"] < 50000
        assert wallet["total_consumed_tokens"] > 0
        ledger = client.get(
            f"/api/v1/usage/ledger?task_id={task_id}", headers=_auth(token_a)
        ).json()
        assert ledger["total"] == 1
        item = ledger["items"][0]
        assert item["owner_id"] == user_a_id
        assert item["feature"] == "rewrite"
        assert item["total_tokens"] > 0

        with app.state.session_factory() as session:
            row = session.get(UserWalletRow, user_a_id)
            assert row is not None
            row.token_balance = 0
            session.commit()
        blocked = _assist(client, task_id, headers=_auth(token_a))
        assert blocked.status_code == 402, blocked.text
        error = blocked.json()["error"]
        assert error["code"] == "quota_exceeded"
        assert error["details"]["owner_id"] == user_a_id
        ledger_after = client.get(
            f"/api/v1/usage/ledger?task_id={task_id}", headers=_auth(token_a)
        ).json()
        assert ledger_after["total"] == 1


def test_draft_ai_assist_hits_llm_rate_limit_bucket(
    settings_factory: Callable[..., Any],
) -> None:
    settings = settings_factory(rate_limit_enabled=True)
    _, client = build_app(settings)
    with client:
        task_id = _scaffolded_task(client)
        for _ in range(30):
            response = _assist(client, task_id)
            assert response.status_code == 200, response.text
        limited = _assist(client, task_id)
        assert limited.status_code == 429, limited.text
        error = limited.json()["error"]
        assert error["code"] == "rate_limit_exceeded"
        assert error["details"]["bucket"] == "llm"
        retry_after = limited.headers.get("Retry-After")
        assert retry_after is not None and int(retry_after) >= 1


def test_draft_ai_assist_cross_user_access_returns_404(
    settings_factory: Callable[..., Any],
) -> None:
    settings = settings_factory(
        auth_enabled=True,
        auth_jwt_secret="draft-assist-isolation-secret",
    )
    _, client = build_app(settings)
    with client:
        alice = _register(client, "alice_owner")
        bob = _register(client, "bob_other")
        task_id = _scaffolded_task(client, headers=_auth(alice["access_token"]))
        cross = _assist(client, task_id, headers=_auth(bob["access_token"]))
        assert cross.status_code == 404, cross.text
        assert cross.json()["error"]["code"] == "not_found"
        unauthenticated = _assist(client, task_id)
        assert unauthenticated.status_code == 401, unauthenticated.text
        ledger = client.get(
            f"/api/v1/usage/ledger?task_id={task_id}",
            headers=_auth(alice["access_token"]),
        ).json()
        assert ledger["total"] == 0
