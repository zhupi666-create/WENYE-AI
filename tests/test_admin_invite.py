from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import User
from app.main import app
from app.services.auth import hash_password


def test_admin_invite_creates_email_free_account_and_login_by_name(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    suffix = uuid4().hex[:8]
    admin_email = f"admin_{suffix}@example.org"
    with SessionLocal() as db:
        db.add(User(user_id=f"usr_adm_{suffix}", email=admin_email, password_hash=hash_password("Admin1234"), display_name="管理员", role="admin", status="active", email_verified=True))
        db.commit()

    admin = TestClient(app)
    assert admin.post("/api/v1/auth/login", json={"email": admin_email, "password": "Admin1234"}).status_code == 200
    csrf = admin.cookies.get(settings.csrf_cookie_name)

    login_name = f"reviewer_{suffix}"
    response = admin.post(
        "/api/v1/auth/admin/invite",
        headers={"X-CSRF-Token": csrf},
        json={"login_name": login_name, "display_name": "评委张三", "password": "Review1234"},
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["user"]["email"] == login_name
    assert payload["user"]["email_verified"] is True
    assert payload["login_name"] == login_name

    # 评委用登录名（非邮箱）直接登录，无需邮箱验证。
    reviewer = TestClient(app)
    logged = reviewer.post("/api/v1/auth/login", json={"email": login_name, "password": "Review1234"})
    assert logged.status_code == 200
    assert logged.json()["user"]["display_name"] == "评委张三"

    # 错误密码应拒绝。
    assert reviewer.post("/api/v1/auth/login", json={"email": login_name, "password": "WrongPass1"}).status_code == 401


def test_admin_invite_rejects_duplicate_login_name_and_non_admin(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    suffix = uuid4().hex[:8]
    admin_email = f"admin_{suffix}@example.org"
    login_name = f"dup_{suffix}"
    with SessionLocal() as db:
        db.add(User(user_id=f"usr_adm_{suffix}", email=admin_email, password_hash=hash_password("Admin1234"), display_name="管理员", role="admin", status="active", email_verified=True))
        db.add(User(user_id=f"usr_dup_{suffix}", email=login_name, password_hash=hash_password("Review1234"), display_name="已有账号", role="user", status="active", email_verified=True))
        db.commit()

    admin = TestClient(app)
    assert admin.post("/api/v1/auth/login", json={"email": admin_email, "password": "Admin1234"}).status_code == 200
    csrf = admin.cookies.get(settings.csrf_cookie_name)

    dup = admin.post(
        "/api/v1/auth/admin/invite",
        headers={"X-CSRF-Token": csrf},
        json={"login_name": login_name, "display_name": "重复", "password": "Review1234"},
    )
    assert dup.status_code == 409

    # 非法登录名（含中文/空格/大写）应被拒绝。
    bad = admin.post(
        "/api/v1/auth/admin/invite",
        headers={"X-CSRF-Token": csrf},
        json={"login_name": "非法 名字", "display_name": "非法", "password": "Review1234"},
    )
    assert bad.status_code == 400


def test_non_admin_cannot_invite(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)
    suffix = uuid4().hex[:8]
    user_email = f"user_{suffix}@example.org"
    with SessionLocal() as db:
        db.add(User(user_id=f"usr_u_{suffix}", email=user_email, password_hash=hash_password("User12345"), display_name="普通用户", role="user", status="active", email_verified=True))
        db.commit()

    client = TestClient(app)
    assert client.post("/api/v1/auth/login", json={"email": user_email, "password": "User12345"}).status_code == 200
    csrf = client.cookies.get(settings.csrf_cookie_name)
    response = client.post(
        "/api/v1/auth/admin/invite",
        headers={"X-CSRF-Token": csrf},
        json={"login_name": f"x_{suffix}", "display_name": "越权", "password": "Review1234"},
    )
    assert response.status_code == 403
