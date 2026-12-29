"""Fail-fast database connectivity check for deployment diagnostics."""

from sqlalchemy import text

from app.core.database import db_backend, engine


def main() -> None:
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    print(f"database connection ok ({db_backend})", flush=True)


if __name__ == "__main__":
    main()
