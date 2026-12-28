"""个人 Token 计费账本集成测试：自动记账、估算兜底、API 汇总/明细/CSV 与单价快照。"""

from __future__ import annotations

from datetime import UTC
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.core.config import AppEnv, Settings
from app.models.agent import UsageLedgerRow
from app.persistence.model_calls import SqlModelCallRecorder
from app.persistence.store import utcnow
from app.services.billing import BillingConfig, ModelPrice, resolve_call_tokens
from model_gateway import Message, ModelCallRecord, ModelRequest
from tests.support import build_app, make_settings


def _settings(db_path: Path, *, input_price: float, output_price: float) -> Settings:
    return make_settings(
        app_env=AppEnv.test,
        database_url=f"sqlite:///{db_path.as_posix()}",
        billing_currency="CNY",
        billing_price_table={
            "mock/mock-echo-1": {
                "input_per_1k": input_price,
                "output_per_1k": output_price,
            }
        },
    )


def _create_task(client: TestClient) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "计费账本集成测试"})
    assert response.status_code == 201, response.text
    return str(response.json()["task"]["id"])


def _call_model(app: Any, task_id: str, *, purpose: str, prompt: str) -> Any:
    return app.state.model_gateway.complete(
        ModelRequest(
            messages=[Message(role="user", content=prompt)],
            purpose=purpose,
            prompt_template="billing-test/v1",
        ),
        task_id=task_id,
    )


def test_usage_ledger_auto_records_and_api_summary_ledger_csv(tmp_path: Path) -> None:
    db_path = tmp_path / "billing.db"
    settings = _settings(db_path, input_price=2.0, output_price=4.0)
    app, client = build_app(settings)
    try:
        with client:
            task_id = _create_task(client)
            chat = _call_model(app, task_id, purpose="agent", prompt="请检查这段中文论文正文" * 12)
            spec = _call_model(
                app, task_id, purpose="rules_from_spec", prompt="从这份规范中抽取规则" * 10
            )

            with app.state.session_factory() as session:
                rows = list(session.query(UsageLedgerRow).all())
            assert len(rows) == 2
            assert {row.feature for row in rows} == {"chat", "spec_extract"}
            by_feature_from_db = {row.feature: row for row in rows}
            chat_row = by_feature_from_db["chat"]
            assert chat_row.owner_id == "local-user"
            assert chat_row.task_id == task_id
            assert chat_row.provider == "mock"
            assert chat_row.model_name == "mock-echo-1"
            assert chat_row.token_source == "reported"
            assert chat_row.prompt_tokens == chat.usage.prompt_tokens
            assert chat_row.completion_tokens == chat.usage.completion_tokens
            assert chat_row.total_tokens == chat.usage.total_tokens
            assert chat_row.unit_price_input_per_1k == 2.0
            assert chat_row.unit_price_output_per_1k == 4.0
            expected_cost = round(
                chat.usage.prompt_tokens / 1000 * 2.0 + chat.usage.completion_tokens / 1000 * 4.0,
                6,
            )
            assert chat_row.cost_amount == expected_cost
            assert chat_row.currency == "CNY"

            # 明细 JSON：分页 + owner/task 过滤
            ledger_resp = client.get(
                "/api/v1/usage/ledger",
                params={"owner_id": "local-user", "task_id": task_id, "limit": 1, "offset": 0},
            )
            assert ledger_resp.status_code == 200, ledger_resp.text
            ledger = ledger_resp.json()
            assert ledger["total"] == 2
            assert ledger["limit"] == 1 and ledger["offset"] == 0
            assert len(ledger["items"]) == 1

            page2 = client.get(
                "/api/v1/usage/ledger",
                params={"owner_id": "local-user", "task_id": task_id, "limit": 1, "offset": 1},
            ).json()
            assert page2["total"] == 2
            assert len(page2["items"]) == 1
            assert page2["items"][0]["id"] != ledger["items"][0]["id"]

            # 汇总：总量与按 feature / model_name 分组
            summary_resp = client.get(
                "/api/v1/usage/summary",
                params={"owner_id": "local-user", "task_id": task_id},
            )
            assert summary_resp.status_code == 200, summary_resp.text
            summary = summary_resp.json()
            assert summary["total_calls"] == 2
            assert summary["prompt_tokens"] == chat.usage.prompt_tokens + spec.usage.prompt_tokens
            assert (
                summary["completion_tokens"]
                == chat.usage.completion_tokens + spec.usage.completion_tokens
            )
            assert (
                summary["total_tokens"] == summary["prompt_tokens"] + summary["completion_tokens"]
            )
            assert summary["cost_amount"] == round(sum(row.cost_amount for row in rows), 6)
            assert summary["currency"] == "CNY"
            assert {item["feature"] for item in summary["by_feature"]} == {
                "chat",
                "spec_extract",
            }
            assert [item["model_name"] for item in summary["by_model"]] == ["mock-echo-1"]

            # CSV 对账单：UTF-8 BOM + 表头 + 两条明细
            csv_resp = client.get(
                "/api/v1/usage/ledger",
                params={"owner_id": "local-user", "task_id": task_id, "format": "csv"},
            )
            assert csv_resp.status_code == 200, csv_resp.text
            assert csv_resp.headers["content-type"].startswith("text/csv")
            assert "usage_ledger.csv" in csv_resp.headers["content-disposition"]
            text = csv_resp.content.decode("utf-8")
            assert text.startswith("\ufeffid,owner_id,org_id,task_id,feature,provider,model_name")
            lines = [line for line in text.splitlines() if line.strip()]
            assert len(lines) == 3
            assert any(",chat," in line for line in lines)
            assert any(",spec_extract," in line for line in lines)

            # 时间范围过滤：未来窗口为空
            future = client.get(
                "/api/v1/usage/summary",
                params={"owner_id": "local-user", "start": "2099-01-01T00:00:00Z"},
            ).json()
            assert future["total_calls"] == 0
            assert future["by_feature"] == [] and future["by_model"] == []

            bad_range = client.get(
                "/api/v1/usage/summary",
                params={"start": "2026-12-28T00:00:00Z", "end": "2026-12-27T00:00:00Z"},
            )
            assert bad_range.status_code == 422
    finally:
        client.close()
        app.state.engine.dispose()


def test_ledger_price_snapshot_is_immutable_after_price_change(tmp_path: Path) -> None:
    db_path = tmp_path / "snapshot.db"
    app1, client1 = build_app(_settings(db_path, input_price=1.0, output_price=2.0))
    try:
        with client1:
            task1 = _create_task(client1)
            first = _call_model(app1, task1, purpose="agent", prompt="第一版价格" * 20)
    finally:
        client1.close()
        app1.state.engine.dispose()

    app2, client2 = build_app(_settings(db_path, input_price=3.0, output_price=6.0))
    try:
        with client2:
            task2 = _create_task(client2)
            second = _call_model(app2, task2, purpose="rewrite", prompt="第二版价格" * 20)
            ledger = client2.get(
                "/api/v1/usage/ledger", params={"owner_id": "local-user", "limit": 50}
            ).json()
            assert ledger["total"] == 2
            items = ledger["items"]
            old = next(item for item in items if item["task_id"] == task1)
            new = next(item for item in items if item["task_id"] == task2)
            # 历史账单单价/金额不被后续调价改写
            assert old["unit_price_input_per_1k"] == 1.0
            assert old["unit_price_output_per_1k"] == 2.0
            assert old["cost_amount"] == round(
                first.usage.prompt_tokens / 1000 * 1.0 + first.usage.completion_tokens / 1000 * 2.0,
                6,
            )
            assert new["unit_price_input_per_1k"] == 3.0
            assert new["unit_price_output_per_1k"] == 6.0
            assert new["cost_amount"] == round(
                second.usage.prompt_tokens / 1000 * 3.0
                + second.usage.completion_tokens / 1000 * 6.0,
                6,
            )
            assert new["feature"] == "rewrite"
            summary = client2.get("/api/v1/usage/summary", params={"owner_id": "local-user"}).json()
            assert summary["total_calls"] == 2
            assert summary["cost_amount"] == round(old["cost_amount"] + new["cost_amount"], 6)
            assert {item["feature"] for item in summary["by_feature"]} == {"chat", "rewrite"}
    finally:
        client2.close()
        app2.state.engine.dispose()


def test_sql_recorder_estimated_fallback_and_skips_failed_calls(tmp_path: Path) -> None:
    db_path = tmp_path / "estimated.db"
    app, client = build_app(_settings(db_path, input_price=1.0, output_price=2.0))
    try:
        with client:
            task_id = _create_task(client)
            recorder = SqlModelCallRecorder(
                app.state.session_factory,
                billing_config=BillingConfig(
                    price_table={"mock/mock-echo-1": ModelPrice(1.0, 2.0)}
                ),
            )
            base: dict[str, Any] = {
                "provider": "mock",
                "model": "mock-echo-1",
                "model_version": "mock-echo-1",
                "prompt_template": "billing-test/v1",
                "purpose": "rules_from_spec",
                "error_code": None,
                "attempts": 1,
                "latency_ms": 1.0,
                "prompt_chars": 300,
                "response_chars": 150,
                "prompt_sha256": "a" * 64,
                "response_sha256": "b" * 64,
                "prompt_tokens": 0,
                "completion_tokens": None,
                "cost_usd": 0.0,
                "destination": "local",
                "task_id": task_id,
            }
            recorder.record(
                ModelCallRecord(
                    **{**base, "status": "failed", "response_sha256": None, "response_chars": 0}
                )
            )
            recorder.record(ModelCallRecord(**{**base, "status": "succeeded"}))
            expected = resolve_call_tokens(
                prompt_tokens=0,
                completion_tokens=None,
                prompt_chars=300,
                response_chars=150,
            )
            with app.state.session_factory() as session:
                rows = list(session.query(UsageLedgerRow).all())
            assert len(rows) == 1
            row = rows[0]
            assert row.feature == "spec_extract"
            assert row.token_source == "estimated"
            assert row.prompt_tokens == expected.prompt_tokens == 200
            assert row.completion_tokens == expected.completion_tokens == 100
            assert row.total_tokens == 300
            assert row.cost_amount == round(200 / 1000 * 1.0 + 100 / 1000 * 2.0, 6)
            assert row.created_at is not None
            assert row.created_at.replace(tzinfo=UTC) <= utcnow()
    finally:
        client.close()
        app.state.engine.dispose()
