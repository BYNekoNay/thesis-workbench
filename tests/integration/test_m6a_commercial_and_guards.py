"""M6-A 集成测试：商业化账号钱包闭环、任务隔离、僵尸作业回收、限流、GC 与迁移回环。"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from app.models.agent import (
    ArtifactRow,
    BackgroundJobRow,
    Base,
    UserWalletRow,
)
from app.persistence.store import TaskStore, new_id, utcnow
from app.services.artifact_gc import run_artifact_gc
from app.storage.local import LocalArtifactStore
from tests.support import build_app

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "apps" / "api" / "alembic.ini"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register(
    client: TestClient,
    username: str,
    password: str = "Passw0rd!",
    email: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"username": username, "password": password}
    if email is not None:
        payload["email"] = email
    response = client.post("/api/v1/auth/register", json=payload)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_commercial_chain_auth_isolation_wallet_quota_and_redeem(
    settings_factory: Callable[..., Any],
) -> None:
    settings = settings_factory(
        auth_enabled=True,
        auth_jwt_secret="integration-jwt-secret",
        api_token="static-admin-token",
        wallet_enforce_balance=True,
        wallet_signup_bonus_tokens=50000,
    )
    app, client = build_app(settings)
    with client:
        alice = _register(client, "alice", email="alice@example.com")
        token_a = alice["access_token"]
        user_a_id = alice["user"]["id"]
        assert alice["token_type"] == "bearer"
        assert alice["expires_in"] == settings.auth_jwt_ttl_seconds

        # /me 与登录（支持邮箱）；错误密码与重复注册返回稳定错误码。
        me = client.get("/api/v1/auth/me", headers=_auth(token_a))
        assert me.status_code == 200, me.text
        assert me.json()["id"] == user_a_id
        assert me.json()["username"] == "alice"
        assert me.json()["auth_mode"] == "jwt"

        by_email = client.post(
            "/api/v1/auth/login",
            json={"username": "alice@example.com", "password": "Passw0rd!"},
        )
        assert by_email.status_code == 200, by_email.text
        assert by_email.json()["user"]["id"] == user_a_id
        wrong = client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "wrong-password"},
        )
        assert wrong.status_code == 401
        assert wrong.json()["error"]["code"] == "invalid_credentials"
        dup_name = client.post(
            "/api/v1/auth/register",
            json={"username": "alice", "password": "Passw0rd!"},
        )
        assert dup_name.status_code == 409
        assert dup_name.json()["error"]["code"] == "username_taken"
        dup_email = client.post(
            "/api/v1/auth/register",
            json={"username": "alice2", "password": "Passw0rd!", "email": "alice@example.com"},
        )
        assert dup_email.status_code == 409
        assert dup_email.json()["error"]["code"] == "email_taken"

        # 注册自动赠送体验额并写入 signup_bonus 流水。
        wallet = client.get("/api/v1/wallet", headers=_auth(token_a))
        assert wallet.status_code == 200, wallet.text
        wallet_body = wallet.json()
        assert wallet_body["owner_id"] == user_a_id
        assert wallet_body["token_balance"] == 50000
        assert wallet_body["total_granted_tokens"] == 50000
        assert wallet_body["total_consumed_tokens"] == 0
        assert wallet_body["wallet_enforce_balance"] is True
        txs = client.get("/api/v1/wallet/transactions", headers=_auth(token_a))
        assert txs.status_code == 200, txs.text
        assert txs.json()["total"] == 1
        assert txs.json()["items"][0]["kind"] == "signup_bonus"
        assert txs.json()["items"][0]["delta_tokens"] == 50000

        # Alice 创建任务自动绑定 owner_id。
        created = client.post(
            "/api/v1/tasks",
            json={"goal": "M6-A 商业化链路"},
            headers=_auth(token_a),
        )
        assert created.status_code == 201, created.text
        task_a = created.json()["task"]["id"]
        assert created.json()["task"]["owner_id"] == user_a_id

        # Alice 初始化草稿，Bob 跨用户访问任务/草稿/账本统一 404，任务列表不可见。
        seeded = client.post(
            f"/api/v1/tasks/{task_a}/rules/school",
            json={"preset": "engineering_thesis_general"},
            headers=_auth(token_a),
        )
        assert seeded.status_code == 200, seeded.text
        scaffolded = client.post(
            f"/api/v1/tasks/{task_a}/draft/scaffold",
            json={},
            headers=_auth(token_a),
        )
        assert scaffolded.status_code == 200, scaffolded.text
        draft_body = scaffolded.json()
        bob = _register(client, "bob")
        token_b = bob["access_token"]
        assert client.get(f"/api/v1/tasks/{task_a}", headers=_auth(token_b)).status_code == 404
        assert (
            client.get(f"/api/v1/tasks/{task_a}/draft", headers=_auth(token_b)).status_code == 404
        )
        assert (
            client.put(
                f"/api/v1/tasks/{task_a}/draft",
                json={
                    "expected_version": draft_body["version"],
                    "draft": draft_body["draft"],
                },
                headers=_auth(token_b),
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/v1/tasks/{task_a}/messages",
                json={"content": "越权尝试"},
                headers=_auth(token_b),
            ).status_code
            == 404
        )
        assert (
            client.get(f"/api/v1/usage/ledger?task_id={task_a}", headers=_auth(token_b)).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/v1/usage/ledger?owner_id={user_a_id}", headers=_auth(token_b)
            ).status_code
            == 404
        )
        assert client.get("/api/v1/tasks", headers=_auth(token_b)).json()["tasks"] == []

        # AI 调用记账并同步扣减钱包，流水关联 usage_ledger.id。
        reply = client.post(
            f"/api/v1/tasks/{task_a}/messages",
            json={"content": "你好"},
            headers=_auth(token_a),
        )
        assert reply.status_code == 200, reply.text
        after_call = client.get("/api/v1/wallet", headers=_auth(token_a)).json()
        assert after_call["token_balance"] < 50000
        assert after_call["total_consumed_tokens"] > 0
        ledger = client.get(f"/api/v1/usage/ledger?task_id={task_a}", headers=_auth(token_a))
        assert ledger.status_code == 200, ledger.text
        ledger_items = ledger.json()["items"]
        assert len(ledger_items) == 1
        assert ledger_items[0]["owner_id"] == user_a_id
        assert ledger_items[0]["total_tokens"] > 0
        ledger_id = ledger_items[0]["id"]
        tx_items = client.get("/api/v1/wallet/transactions", headers=_auth(token_a)).json()["items"]
        consume_tx = [item for item in tx_items if item["kind"] == "consume"]
        assert len(consume_tx) == 1
        assert consume_tx[0]["ref_id"] == ledger_id
        assert consume_tx[0]["delta_tokens"] == -ledger_items[0]["total_tokens"]
        summary = client.get("/api/v1/usage/summary", headers=_auth(token_a)).json()
        assert summary["owner_id"] == user_a_id
        assert summary["total_calls"] == 1
        assert summary["total_tokens"] == ledger_items[0]["total_tokens"]

        # 余额耗尽 -> 402 quota_exceeded。
        with app.state.session_factory() as session:
            wallet_row = session.get(UserWalletRow, user_a_id)
            assert wallet_row is not None
            wallet_row.token_balance = 0
            session.commit()
        exhausted = client.post(
            f"/api/v1/tasks/{task_a}/messages",
            json={"content": "余额为 0 时再调用"},
            headers=_auth(token_a),
        )
        assert exhausted.status_code == 402, exhausted.text
        error = exhausted.json()["error"]
        assert error["code"] == "quota_exceeded"
        assert error["details"]["owner_id"] == user_a_id

        # 普通用户不可生成兑换码；静态 api_token 管理员可批量生成。
        forbidden = client.post(
            "/api/v1/admin/redemption-codes",
            json={"count": 1, "grant_tokens": 1000},
            headers=_auth(token_a),
        )
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "admin_required"
        generated = client.post(
            "/api/v1/admin/redemption-codes",
            json={"count": 1, "grant_tokens": 1000, "max_uses": 1, "note": "M6-A 测试"},
            headers={"Authorization": "Bearer static-admin-token"},
        )
        assert generated.status_code == 200, generated.text
        code = generated.json()["codes"][0]["code"]
        assert generated.json()["codes"][0]["grant_tokens"] == 1000

        redeemed = client.post(
            "/api/v1/wallet/redeem",
            json={"code": f"  {code.lower()}  "},
            headers=_auth(token_a),
        )
        assert redeemed.status_code == 200, redeemed.text
        redeem_body = redeemed.json()
        assert redeem_body["granted_tokens"] == 1000
        assert redeem_body["token_balance"] == 1000
        assert redeem_body["transaction"]["kind"] == "redeem"
        assert redeem_body["transaction"]["delta_tokens"] == 1000
        reused = client.post("/api/v1/wallet/redeem", json={"code": code}, headers=_auth(token_b))
        assert reused.status_code == 409
        assert reused.json()["error"]["code"] == "redemption_code_exhausted"

        # 充值恢复后可再次调用 AI，账本累计两条。
        recovered = client.post(
            f"/api/v1/tasks/{task_a}/messages",
            json={"content": "充值后再次调用"},
            headers=_auth(token_a),
        )
        assert recovered.status_code == 200, recovered.text
        ledger_after = client.get(
            f"/api/v1/usage/ledger?task_id={task_a}", headers=_auth(token_a)
        ).json()
        assert ledger_after["total"] == 2
        final_wallet = client.get("/api/v1/wallet", headers=_auth(token_a)).json()
        assert final_wallet["total_consumed_tokens"] > after_call["total_consumed_tokens"]


def test_local_zero_friction_and_auth_me(settings_factory: Callable[..., Any]) -> None:
    _app, client = build_app(settings_factory())
    with client:
        me = client.get("/api/v1/auth/me")
        assert me.status_code == 200, me.text
        assert me.json()["id"] == "local-user"
        assert me.json()["username"] == "local-user"
        assert me.json()["auth_mode"] == "local"
        created = client.post("/api/v1/tasks", json={"goal": "本地零摩擦"})
        assert created.status_code == 201, created.text
        assert created.json()["task"]["owner_id"] == "local-user"
        wallet = client.get("/api/v1/wallet")
        assert wallet.status_code == 200, wallet.text
        assert wallet.json()["owner_id"] == "local-user"


def test_stale_jobs_recovered_on_lifespan_startup(
    settings_factory: Callable[..., Any],
) -> None:
    app, client = build_app(settings_factory())
    with app.state.session_factory() as session:
        store = TaskStore(session)
        task = store.create_task("僵尸作业回收", owner_id="local-user")
        session.add_all(
            [
                BackgroundJobRow(
                    id="job_stale_running",
                    task_id=task.id,
                    kind="audit",
                    status="running",
                    progress=40,
                    stage="rendering",
                    message="运行中",
                    payload={},
                    created_at=utcnow(),
                ),
                BackgroundJobRow(
                    id="job_stale_queued",
                    task_id=task.id,
                    kind="audit",
                    status="queued",
                    progress=0,
                    stage="queued",
                    message="排队中",
                    payload={},
                    created_at=utcnow(),
                ),
            ]
        )
        session.commit()

    with client:
        for job_id in ("job_stale_running", "job_stale_queued"):
            response = client.get(f"/api/v1/jobs/{job_id}")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["status"] == "failed"
            assert body["error"]["code"] == "server_restarted"
            assert body["error"]["message"] == "服务重启导致任务中断，请重新发起"
            assert body["finished_at"] is not None

    with app.state.session_factory() as session:
        rows = [
            session.get(BackgroundJobRow, item)
            for item in ("job_stale_running", "job_stale_queued")
        ]
        for row in rows:
            assert row is not None
            assert row.status == "failed"
            assert row.error_code == "server_restarted"
            assert row.error_message == "服务重启导致任务中断，请重新发起"
            assert row.finished_at is not None


def test_rate_limit_middleware_returns_429_with_retry_after(
    settings_factory: Callable[..., Any],
) -> None:
    settings = settings_factory(
        rate_limit_enabled=True,
        auth_enabled=True,
        auth_jwt_secret="rate-limit-secret",
    )
    _, client = build_app(settings)
    with client:
        statuses = []
        for index in range(20):
            response = client.post(
                "/api/v1/auth/login",
                json={"username": f"missing-{index}", "password": "bad-password"},
            )
            statuses.append(response.status_code)
        assert statuses == [401] * 20
        limited = client.post(
            "/api/v1/auth/login",
            json={"username": "missing-last", "password": "bad-password"},
        )
        assert limited.status_code == 429, limited.text
        error = limited.json()["error"]
        assert error["code"] == "rate_limit_exceeded"
        assert error["details"]["bucket"] == "auth"
        retry_after = limited.headers.get("Retry-After")
        assert retry_after is not None
        assert int(retry_after) >= 1


def test_artifact_gc_service_only_removes_expired_orphans(
    tmp_path: Path,
) -> None:
    engine = create_engine(f"sqlite:///{(tmp_path / 'gc.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False, future=True)
    storage = LocalArtifactStore(tmp_path / "gc-artifacts")
    with factory() as session:
        store = TaskStore(session)
        task = store.create_task("GC 测试", owner_id="local-user")
        stored = storage.save(
            task.id,
            "keep.pdf",
            BytesIO(b"%PDF-1.4 referenced artifact"),
            max_bytes=1024 * 1024,
        )
        session.add(
            ArtifactRow(
                id=new_id("art"),
                task_id=task.id,
                kind="file",
                name="keep",
                sha256=stored.sha256,
                size_bytes=stored.size_bytes,
                content={},
                confirmed=True,
                role="thesis",
                filename="keep.pdf",
                media_type=stored.media_type,
                storage_path=stored.relative_path,
                origin="upload",
                created_at=utcnow(),
            )
        )
        session.commit()
    try:
        now = time.time()
        old = now - 20 * 24 * 3600
        fresh = now - 1 * 24 * 3600
        referenced = storage.root / stored.relative_path
        os.utime(referenced, (old, old))
        orphan_old = storage.root / "orphan_old.bin"
        orphan_old.write_bytes(b"old orphan")
        os.utime(orphan_old, (old, old))
        orphan_fresh = storage.root / "orphan_fresh.bin"
        orphan_fresh.write_bytes(b"fresh orphan")
        os.utime(orphan_fresh, (fresh, fresh))
        tmp_dir = storage.root / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        old_temp = tmp_dir / "old.pdf"
        old_temp.write_bytes(b"old temp")
        os.utime(old_temp, (old, old))
        fresh_temp = tmp_dir / "fresh.pdf"
        fresh_temp.write_bytes(b"fresh temp")
        os.utime(fresh_temp, (fresh, fresh))

        report = run_artifact_gc(factory, storage, retention_days=14, execute=True)
        assert report.referenced_files == 1
        assert "orphan_old.bin" in report.orphan_paths
        assert "orphan_fresh.bin" not in report.orphan_paths
        assert "tmp/old.pdf" in report.expired_temp_paths
        assert "tmp/fresh.pdf" not in report.expired_temp_paths
        assert referenced.exists(), "数据库仍引用的活跃原稿绝不能被 GC 误删"
        assert not orphan_old.exists()
        assert orphan_fresh.exists()
        assert not old_temp.exists()
        assert fresh_temp.exists()
    finally:
        engine.dispose()


def test_migration_0023_roundtrip_with_seed(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'm6a-loop.db').as_posix()}"
    config = Config(str(ALEMBIC_INI))
    config.attributes["sqlalchemy_url"] = url
    command.upgrade(config, "0022_thesis_drafts")

    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO tasks (id, status, goal, content_review, auto_apply_edits, "
                    "owner_id, created_at, updated_at) VALUES "
                    "('task_seed', 'created', 'M6-A migration seed', 0, 0, 'local-user', "
                    "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
        assert "users" not in inspect(engine).get_table_names()

        command.upgrade(config, "head")
        tables_after_upgrade = set(inspect(engine).get_table_names())
        assert {"users", "user_wallets", "wallet_transactions", "redemption_codes"} <= (
            tables_after_upgrade
        )
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, username, email, password_hash, role, is_active, "
                    "created_at, updated_at) VALUES "
                    "('usr_seed', 'seed_user', NULL, 'scrypt$aa$bb', 'user', 1, "
                    "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO user_wallets (owner_id, token_balance, total_granted_tokens, "
                    "total_consumed_tokens, updated_at) VALUES "
                    "('usr_seed', 100, 100, 0, '2026-01-01 00:00:00')"
                )
            )
            assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1

        command.downgrade(config, "-1")
        tables_after_downgrade = set(inspect(engine).get_table_names())
        assert not (
            {"users", "user_wallets", "wallet_transactions", "redemption_codes"}
            & tables_after_downgrade
        )
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1

        command.upgrade(config, "head")
        assert {"users", "user_wallets", "wallet_transactions", "redemption_codes"} <= set(
            inspect(engine).get_table_names()
        )
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1
    finally:
        engine.dispose()
