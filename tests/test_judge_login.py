from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import SystemSetting, User
from app.main import app
from app.services.auth import ensure_judge_account, hash_password, verify_password


def test_missing_bootstrap_password_does_not_seed_account(monkeypatch) -> None:
    monkeypatch.setattr(settings, "judge_login_enabled", True)
    monkeypatch.setattr(settings, "judge_login_name", "missing-" + uuid4().hex[:8])
    monkeypatch.setattr(settings, "judge_login_password", "")
    with SessionLocal() as db:
        assert ensure_judge_account(db) is None


def test_judge_account_seeded_and_login_by_name(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "judge_login_enabled", True)
    monkeypatch.setattr(settings, "judge_login_name", "judge01")
    test_password = "T9-" + uuid4().hex
    monkeypatch.setattr(settings, "judge_login_password", test_password)

    # 幂等创建体验账号（普通 user 角色，已激活，无需邮箱验证）。
    with SessionLocal() as db:
        user = ensure_judge_account(db)
        assert user is not None
        assert user.email == "judge01"
        assert user.role == "user"
        assert user.email_verified is True
        assert user.status == "active"

    # 评委用登录名 + 密码直接登录。
    client = TestClient(app)
    logged = client.post("/api/v1/auth/login", json={"email": "judge01", "password": test_password})
    assert logged.status_code == 200
    assert logged.json()["user"]["role"] == "user"

    # 二次调用幂等，不重复创建。
    with SessionLocal() as db:
        again = ensure_judge_account(db)
        assert again.user_id == user.user_id


def test_judge_config_endpoint_exposes_name_and_toggle(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    client = TestClient(app)
    config = client.get("/api/v1/auth/config").json()
    assert "judge_login_enabled" in config
    assert "judge_login_name" in config
    assert config["judge_login_name"] == settings.judge_login_name


def test_admin_can_toggle_and_rename_judge(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "judge_login_enabled", True)
    login_name = "test-" + uuid4().hex[:8]
    monkeypatch.setattr(settings, "judge_login_name", login_name)
    test_password = "T9-" + uuid4().hex
    monkeypatch.setattr(settings, "judge_login_password", test_password)
    suffix = uuid4().hex[:8]
    admin_email = f"admin_{suffix}@example.org"
    with SessionLocal() as db:
        db.add(User(user_id=f"usr_adm_{suffix}", email=admin_email, password_hash=hash_password("Admin1234"), display_name="管理员", role="admin", status="active", email_verified=True))
        db.commit()
        judge = ensure_judge_account(db)
        assert judge is not None
        judge_id = judge.user_id

    admin = TestClient(app)
    assert admin.post("/api/v1/auth/login", json={"email": admin_email, "password": "Admin1234"}).status_code == 200
    csrf = admin.cookies.get(settings.csrf_cookie_name)
    headers = {"X-CSRF-Token": csrf}
    guest = TestClient(app)
    credentials = {"email": login_name, "password": test_password}
    assert guest.post("/api/v1/auth/login", json=credentials).status_code == 200

    # 关闭体验入口。
    off = admin.patch("/api/v1/auth/admin/judge-config", headers={"X-CSRF-Token": csrf}, json={"enabled": False})
    assert off.status_code == 200
    assert off.json()["judge_login_enabled"] is False
    assert guest.get("/api/v1/auth/me").status_code == 401
    assert guest.post("/api/v1/auth/login", json=credentials).status_code == 403

    # 重新开启。
    on = admin.patch("/api/v1/auth/admin/judge-config", headers={"X-CSRF-Token": csrf}, json={"enabled": True})
    assert on.status_code == 200
    assert on.json()["judge_login_enabled"] is True
    assert guest.get("/api/v1/auth/me").status_code == 401
    assert guest.post("/api/v1/auth/login", json=credentials).status_code == 200

    replacement = "R7-" + uuid4().hex
    with SessionLocal() as db:
        db.merge(SystemSetting(setting_key="judge_login_password", setting_value=test_password))
        db.commit()
    changed = admin.patch("/api/v1/auth/admin/judge-config", headers=headers, json={"password": replacement})
    assert changed.status_code == 200
    assert replacement not in changed.text
    assert replacement not in guest.get("/api/v1/auth/config").text
    assert guest.get("/api/v1/auth/me").status_code == 401
    assert guest.post("/api/v1/auth/login", json=credentials).status_code == 401
    with SessionLocal() as db:
        assert db.get(SystemSetting, "judge_login_password") is None
        assert verify_password(db.get(User, judge_id).password_hash, replacement)
        assert ensure_judge_account(db).user_id == judge_id
    assert guest.post("/api/v1/auth/login", json={"email": login_name, "password": replacement}).status_code == 200


def test_admin_can_initialize_password_before_enabling(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "judge_login_password", "")
    name = "new-" + uuid4().hex[:8]
    monkeypatch.setattr(settings, "judge_login_name", name)
    admin_email = f"admin_{uuid4().hex[:8]}@example.org"
    password = "A4-" + uuid4().hex
    with SessionLocal() as db:
        db.add(User(user_id="usr_" + uuid4().hex[:16], email=admin_email, password_hash=hash_password(password),
                    display_name="管理员", role="admin", status="active", email_verified=True))
        db.commit()
    admin = TestClient(app)
    assert admin.post("/api/v1/auth/login", json={"email": admin_email, "password": password}).status_code == 200
    headers = {"X-CSRF-Token": admin.cookies.get(settings.csrf_cookie_name)}
    url = "/api/v1/auth/admin/judge-config"
    assert admin.patch(url, headers=headers, json={"enabled": False}).status_code == 200
    assert admin.patch(url, headers=headers, json={"enabled": True}).status_code == 400
    reviewer_password = "G3-" + uuid4().hex
    result = admin.patch(url, headers=headers, json={"password": reviewer_password})
    assert result.status_code == 200 and result.json()["judge_login_enabled"] is False
    assert admin.patch(url, headers=headers, json={"enabled": True}).status_code == 200
    guest = TestClient(app)
    assert guest.post("/api/v1/auth/login", json={"email": name, "password": reviewer_password}).status_code == 200
    with SessionLocal() as db:
        assert db.get(SystemSetting, "judge_login_password") is None


def test_migration_drops_legacy_plaintext_without_resetting_password(monkeypatch) -> None:
    from scripts.migrate import main

    monkeypatch.setattr(settings, "judge_login_name", "migr-" + uuid4().hex[:8])
    monkeypatch.setattr(settings, "judge_login_enabled", True)
    initial = "M8-" + uuid4().hex
    monkeypatch.setattr(settings, "judge_login_password", initial)
    with SessionLocal() as db:
        existing = ensure_judge_account(db)
        assert existing is not None
        user_id = existing.user_id
        before = existing.password_hash
        db.merge(SystemSetting(setting_key="judge_login_password", setting_value="old-" + uuid4().hex))
        db.commit()
    monkeypatch.setattr(settings, "judge_login_password", "")
    main()
    main()
    with SessionLocal() as db:
        assert db.get(SystemSetting, "judge_login_password") is None
        assert db.get(User, user_id).password_hash == before
        assert verify_password(before, initial)


def test_non_admin_cannot_manage_judge(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    suffix = uuid4().hex[:8]
    email = f"user_{suffix}@example.org"
    with SessionLocal() as db:
        db.add(User(user_id=f"usr_u_{suffix}", email=email, password_hash=hash_password("User12345"), display_name="普通用户", role="user", status="active", email_verified=True))
        db.commit()
    client = TestClient(app)
    assert client.post("/api/v1/auth/login", json={"email": email, "password": "User12345"}).status_code == 200
    csrf = client.cookies.get(settings.csrf_cookie_name)
    assert client.patch("/api/v1/auth/admin/judge-config", headers={"X-CSRF-Token": csrf}, json={"enabled": False}).status_code == 403
