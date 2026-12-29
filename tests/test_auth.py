from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import GlobalUsageCounter, User
from app.main import app
from app.services.auth import hash_password, set_setting
from app.services.quota import quota_snapshot, reserve_quota
from fastapi import HTTPException


def test_registration_verification_login_csrf_and_isolation(monkeypatch) -> None:
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "auth_test_mode", True)
    suffix = uuid4().hex[:8]
    email_a = f"a_{suffix}@example.org"
    email_b = f"b_{suffix}@example.org"
    client_a = TestClient(app)
    registered = client_a.post("/api/v1/auth/register", json={"email": email_a, "password": "Password123", "display_name": "账号A", "accept_terms": True, "privacy_policy_version": settings.privacy_policy_version})
    assert registered.status_code == 201
    token = registered.json()["test_token"]
    assert client_a.post("/api/v1/auth/verify-email", json={"token": token}).status_code == 200
    logged = client_a.post("/api/v1/auth/login", json={"email": email_a, "password": "Password123"})
    assert logged.status_code == 200
    csrf = client_a.cookies.get(settings.csrf_cookie_name)
    assert csrf
    project = client_a.post("/api/v1/projects", headers={"X-CSRF-Token": csrf}, json={"name": "A项目"})
    assert project.status_code == 201
    project_id = project.json()["project_id"]
    uploaded = client_a.post(
        f"/api/v1/projects/{project_id}/sources",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("a.txt", "账号A的脱敏访谈资料", "text/plain")},
        data={"source_type": "interview", "title": "A资料"},
    )
    assert uploaded.status_code == 201
    source_id = uploaded.json()["source_id"]
    artifact = client_a.post(
        f"/api/v1/projects/{project_id}/artifacts",
        headers={"X-CSRF-Token": csrf},
        json={"artifact_type": "interview_report", "title": "A成果"},
    )
    assert artifact.status_code == 201
    artifact_id = artifact.json()["artifact_id"]
    assert client_a.get("/api/v1/auth/me").json()["user"]["email"] == email_a
    assert client_a.post("/api/v1/auth/logout").status_code == 200

    client_b = TestClient(app)
    registered_b = client_b.post("/api/v1/auth/register", json={"email": email_b, "password": "Password123", "display_name": "账号B", "accept_terms": True, "privacy_policy_version": settings.privacy_policy_version})
    assert registered_b.status_code == 201
    assert client_b.post("/api/v1/auth/verify-email", json={"token": registered_b.json()["test_token"]}).status_code == 200
    assert client_b.post("/api/v1/auth/login", json={"email": email_b, "password": "Password123"}).status_code == 200
    csrf_b = client_b.cookies.get(settings.csrf_cookie_name)
    assert client_b.get(f"/api/v1/projects/{project_id}").status_code == 404
    assert client_b.delete(f"/api/v1/projects/{project_id}", headers={"X-CSRF-Token": csrf_b}).status_code == 404
    assert client_b.get(f"/api/v1/projects/{project_id}/sources").status_code == 404
    assert client_b.get(f"/api/v1/sources/{source_id}/versions").status_code == 404
    assert client_b.get(f"/api/v1/files/{uploaded.json()['latest_version_id']}/download").status_code == 403
    assert client_b.delete(f"/api/v1/projects/{project_id}/sources/{source_id}", headers={"X-CSRF-Token": csrf_b}).status_code == 404
    assert client_b.get(f"/api/v1/reports/{artifact_id}").status_code == 404
    assert client_b.delete(f"/api/v1/reports/{artifact_id}", headers={"X-CSRF-Token": csrf_b}).status_code == 404


def test_production_rejects_x_user_id_without_session(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "allow_dev_user_header", True)
    response = TestClient(app).get("/api/v1/projects", headers={"X-User-ID": "spoofed"})
    assert response.status_code == 401


def test_session_last_seen_update_is_debounced(monkeypatch) -> None:
    """登录校验不能每个请求都写库。

    这是网页验收里真实踩到的：异步任务的进度轮询 1.5 秒一次，每次都触发
    `last_seen_at` 的写事务，与后台线程的进度写入抢写锁，SQLite 直接
    `database is locked` → 500，前端轮询中断。改成 5 分钟粒度后，读请求真的只读。
    """

    from datetime import datetime, timedelta

    from app.core.db_models import AuthSession

    suffix = uuid4().hex[:8]
    user_id = f"usr_seen_{suffix}"
    with SessionLocal() as db:
        db.add(
            User(
                user_id=user_id,
                email=f"seen_{suffix}@example.org",
                password_hash=hash_password("Password123"),
                display_name="活跃时间测试",
                status="active",
                email_verified=True,
            )
        )
        db.commit()

    client = TestClient(app)
    assert client.post("/api/v1/auth/login", json={"email": f"seen_{suffix}@example.org", "password": "Password123"}).status_code == 200

    with SessionLocal() as db:
        first = db.query(AuthSession).filter(AuthSession.user_id == user_id).one().last_seen_at

    assert client.get("/api/v1/auth/me").status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 200

    with SessionLocal() as db:
        unchanged = db.query(AuthSession).filter(AuthSession.user_id == user_id).one().last_seen_at
    assert unchanged == first, "同一窗口内不应重复写 last_seen_at"

    stale = datetime.utcnow() - timedelta(minutes=10)
    with SessionLocal() as db:
        row = db.query(AuthSession).filter(AuthSession.user_id == user_id).one()
        row.last_seen_at = stale
        db.commit()

    assert client.get("/api/v1/auth/me").status_code == 200
    with SessionLocal() as db:
        refreshed = db.query(AuthSession).filter(AuthSession.user_id == user_id).one().last_seen_at
    assert refreshed > stale, "超过窗口后应刷新 last_seen_at"


def test_admin_can_disable_user_and_revoke_sessions(monkeypatch) -> None:
    monkeypatch.setattr(settings, "registration_enabled", True)
    suffix = uuid4().hex[:8]
    with SessionLocal() as db:
        user = User(user_id=f"usr_admin_test_{suffix}", email=f"admin_{suffix}@example.org", password_hash=hash_password("Admin1234"), display_name="管理员", role="admin", status="active", email_verified=True)
        target = User(user_id=f"usr_target_test_{suffix}", email=f"target_{suffix}@example.org", password_hash=hash_password("Target1234"), display_name="目标", role="user", status="active", email_verified=True)
        db.add_all([user, target]); db.commit()
    admin = TestClient(app)
    assert admin.post("/api/v1/auth/login", json={"email": f"admin_{suffix}@example.org", "password": "Admin1234"}).status_code == 200
    csrf = admin.cookies.get(settings.csrf_cookie_name)
    response = admin.patch(f"/api/v1/auth/admin/users/usr_target_test_{suffix}/status", headers={"X-CSRF-Token": csrf}, json={"status": "disabled"})
    assert response.status_code == 200
    target_client = TestClient(app)
    assert target_client.post("/api/v1/auth/login", json={"email": f"target_{suffix}@example.org", "password": "Target1234"}).status_code == 403


def test_quota_exhaustion_is_enforced_server_side(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "daily_deep_analysis_limit", 1)
    user_id = f"usr_quota_{uuid4().hex[:12]}"
    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"quota_{uuid4().hex[:8]}@example.org", display_name="额度测试", email_verified=True))
        db.commit()
        reserve_quota(db, user_id, "deep_analysis")
        try:
            reserve_quota(db, user_id, "deep_analysis")
        except HTTPException as exc:
            assert exc.status_code == 429
        else:
            raise AssertionError("quota should reject the second request")
        assert quota_snapshot(db, user_id)["deep_analysis"]["used"] == 1


def test_admin_quota_is_not_capped_by_user_daily_limit(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "daily_deep_analysis_limit", 1)
    monkeypatch.setattr(settings, "admin_daily_deep_analysis_limit", 0)
    monkeypatch.setattr("app.services.quota._today", lambda: "2099-02-01")
    admin_id = f"usr_quota_admin_{uuid4().hex[:12]}"
    with SessionLocal() as db:
        db.query(GlobalUsageCounter).filter(GlobalUsageCounter.usage_date == "2099-02-01").delete()
        db.add(User(user_id=admin_id, email=f"quota_admin_{uuid4().hex[:8]}@example.org", display_name="额度管理员", role="admin", email_verified=True))
        db.commit()
        for _ in range(4):
            reserve_quota(db, admin_id, "deep_analysis")
        snapshot = quota_snapshot(db, admin_id)["deep_analysis"]
        assert snapshot["used"] == 4
        assert snapshot["limit"] is None


def test_admin_quota_respects_explicit_admin_limit(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "admin_daily_deep_analysis_limit", 2)
    monkeypatch.setattr("app.services.quota._today", lambda: "2099-02-02")
    admin_id = f"usr_quota_admin_{uuid4().hex[:12]}"
    with SessionLocal() as db:
        db.query(GlobalUsageCounter).filter(GlobalUsageCounter.usage_date == "2099-02-02").delete()
        db.add(User(user_id=admin_id, email=f"quota_admin_{uuid4().hex[:8]}@example.org", display_name="额度管理员", role="admin", email_verified=True))
        db.commit()
        reserve_quota(db, admin_id, "deep_analysis")
        reserve_quota(db, admin_id, "deep_analysis")
        try:
            reserve_quota(db, admin_id, "deep_analysis")
        except HTTPException as exc:
            assert exc.status_code == 429
            assert "上限 2 次" in exc.detail
        else:
            raise AssertionError("explicit admin limit should reject the third request")
        assert quota_snapshot(db, admin_id)["deep_analysis"]["limit"] == 2


def test_global_model_call_budget_is_enforced(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "daily_global_model_call_limit", 1)
    monkeypatch.setattr("app.services.quota._today", lambda: "2099-01-01")
    first_id = f"usr_global_a_{uuid4().hex[:10]}"
    second_id = f"usr_global_b_{uuid4().hex[:10]}"
    with SessionLocal() as db:
        db.query(GlobalUsageCounter).filter(GlobalUsageCounter.usage_date == "2099-01-01").delete()
        db.add_all(
            [
                User(user_id=first_id, email=f"global_a_{uuid4().hex[:8]}@example.org", display_name="全站A", email_verified=True),
                User(user_id=second_id, email=f"global_b_{uuid4().hex[:8]}@example.org", display_name="全站B", email_verified=True),
            ]
        )
        db.commit()
        reserve_quota(db, first_id, "ai_request")
        try:
            reserve_quota(db, second_id, "ai_request")
        except HTTPException as exc:
            assert exc.status_code == 429
        else:
            raise AssertionError("global call budget should reject the second user")


def test_password_reset_token_is_one_time(monkeypatch) -> None:
    monkeypatch.setattr(settings, "auth_test_mode", True)
    suffix = uuid4().hex[:8]
    email = f"reset_{suffix}@example.org"
    with SessionLocal() as db:
        db.add(User(user_id=f"usr_reset_{suffix}", email=email, password_hash=hash_password("OldPass123"), display_name="重置测试", status="active", email_verified=True))
        db.commit()
    client = TestClient(app)
    response = client.post("/api/v1/auth/request-password-reset", json={"email": email})
    assert response.status_code == 200
    token = response.json()["test_token"]
    assert client.post("/api/v1/auth/reset-password", json={"token": token, "new_password": "NewPass123"}).status_code == 200
    reused = client.post("/api/v1/auth/reset-password", json={"token": token, "new_password": "OtherPass123"})
    assert reused.status_code == 400


def test_auth_test_mode_is_disabled_outside_local_environment(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "auth_test_mode", True)
    email = f"prod-test-mode-{uuid4().hex[:8]}@example.org"
    with SessionLocal() as db:
        db.add(User(user_id=f"usr_prod_test_{uuid4().hex[:12]}", email=email, password_hash=hash_password("Password123"), display_name="生产测试", status="active", email_verified=True))
        db.commit()
    response = TestClient(app).post(
        "/api/v1/auth/request-password-reset", json={"email": email}
    )
    assert response.status_code == 503
    assert "test_token" not in response.json()


def test_admin_model_pause_blocks_new_quota_reservations(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    user_id = f"usr_pause_{uuid4().hex[:12]}"
    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"pause_{uuid4().hex[:8]}@example.org", display_name="暂停测试", email_verified=True))
        db.commit()
        set_setting(db, "model_service_enabled", "false")
        try:
            try:
                reserve_quota(db, user_id, "ai_request")
            except HTTPException as exc:
                assert exc.status_code == 503
            else:
                raise AssertionError("paused model service should reject new reservations")
        finally:
            set_setting(db, "model_service_enabled", "true")
