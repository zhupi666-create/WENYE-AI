"""Idempotent database bootstrap for the current MVP schema.

The project currently uses SQLAlchemy metadata creation rather than versioned
Alembic revisions. Keeping this command explicit makes container startup and
manual initialization reproducible while the schema is still changing quickly.
"""

from app.core.config import settings
from app.core.database import SessionLocal, db_backend, init_db
from app.core.db_models import SystemSetting
from app.services.auth import ensure_judge_account


def main() -> None:
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    init_db()
    # 旧版同时保存了哈希和明文副本。保留用户表中的哈希，清除冗余明文。
    with SessionLocal() as db:
        legacy = db.get(SystemSetting, "judge_login_password")
        if legacy is not None:
            db.delete(legacy)
            db.commit()
    try:
        with SessionLocal() as db:
            ensure_judge_account(db)
    except Exception as exc:  # 体验账号仅用于演示，创建失败不影响启动。
        print(f"judge account seed skipped: {type(exc).__name__}", flush=True)
    print(f"database schema ready ({db_backend})", flush=True)


if __name__ == "__main__":
    main()
