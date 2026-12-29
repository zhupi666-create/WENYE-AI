"""Authentication and ownership dependencies."""

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.db_models import User
from app.services.auth import session_user, token_hash


def ensure_user(db: Session, user_id: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        user = User(user_id=user_id, display_name=user_id, role="user", status="active", email_verified=True)
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
    x_user_id: str | None = Header(default=None),
    session_cookie: str | None = Cookie(default=None, alias=settings.session_cookie_name),
    csrf_cookie: str | None = Cookie(default=None, alias=settings.csrf_cookie_name),
    csrf_header: str | None = Header(default=None, alias="X-CSRF-Token"),
) -> User:
    user, session = session_user(db, session_cookie)
    if user is not None and session is not None:
        if request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            if not csrf_cookie or not csrf_header or csrf_header != csrf_cookie or token_hash(csrf_header) != session.csrf_token_hash:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF 校验失败，请刷新页面后重试")
        request.state.authenticated_user_id = user.user_id
        request.state.is_dev_identity = False
        return user
    if settings.production_auth_required:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录")
    if settings.dev_identity_enabled:
        user_id = x_user_id or settings.default_user_id
        user = ensure_user(db, user_id)
        request.state.authenticated_user_id = user.user_id
        request.state.is_dev_identity = True
        return user
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录")


def get_user_id(user: User = Depends(get_current_user)) -> str:
    return user.user_id


def require_user(user: User = Depends(get_current_user)) -> User:
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="需要管理员权限")
    return user
