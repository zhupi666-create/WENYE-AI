"""Create the first administrator without a public default password.

Usage: python scripts/create_admin.py --email admin@example.org
The password is read interactively unless --password is supplied for a
controlled local test environment.
"""

import argparse
import getpass
from uuid import uuid4

from sqlalchemy import select

from app.core.database import SessionLocal, init_db
from app.core.db_models import User
from app.services.auth import hash_password, validate_email


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--email", required=True)
    parser.add_argument("--display-name", default="系统管理员")
    parser.add_argument("--password", default=None, help="仅适用于本地受控初始化；生产环境请省略并交互输入")
    args = parser.parse_args()
    init_db()
    email = validate_email(args.email)
    password = args.password or getpass.getpass("管理员密码：")
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == email)) is not None:
            raise SystemExit("该邮箱已存在，请使用管理员后台或其他邮箱。")
        user = User(user_id="usr_admin_" + uuid4().hex[:16], email=email, password_hash=hash_password(password), display_name=args.display_name, role="admin", status="active", email_verified=True, privacy_policy_version="v1.0")
        db.add(user); db.commit()
    print(f"admin created: {email}")


if __name__ == "__main__":
    main()
