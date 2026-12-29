"""Import a cloud seed directory into the configured database and storage.

Run this inside the API container after ``scripts/migrate.py``::

    docker compose -p wenye_ai --env-file .env run --rm \
      -v "$PWD/seed:/app/seed:ro" api \
      python scripts/import_cloud_seed.py --seed-dir /app/seed

What it does
------------
1. Re-creates missing tables (``init_db()``) and inserts the seed rows in
   foreign-key order, decoding JSON columns and parsing timestamps.
2. K award: if an account with the same email already exists under a different
   user_id, every reference to the seed admin id is remapped to that account
   instead of creating a duplicate (existing password is kept).
3. Copies ``seed/files/storage/**`` into the deployment's ``STORAGE_ROOT`` and
   expands ``{{STORAGE_ROOT}}`` / ``{{APP_ROOT}}`` tokens in storage keys.
4. Never deletes or overwrites existing database rows or storage files unless
   ``--overwrite-files`` is given; existing primary keys are skipped, so the
   command is safe to run more than once.

Usage:
    python scripts/import_cloud_seed.py --seed-dir seed [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer  # noqa: E402

from app.core import db_models  # noqa: E402,F401
from app.core.config import settings  # noqa: E402
from app.core.database import Base, engine, init_db  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

EXCLUDED_FROM_IMPORT = {"auth_sessions", "auth_tokens", "usage_counters", "global_usage_counters", "system_settings"}


def _topo_order(tables: set[str]) -> list[str]:
    deps: dict[str, set[str]] = {name: set() for name in tables}
    for name in tables:
        for fk in Base.metadata.tables[name].foreign_keys:
            target = fk.column.table.name
            if target in tables and target != name:
                deps[name].add(target)
    ordered: list[str] = []
    remaining = {name: set(value) for name, value in deps.items()}
    while remaining:
        ready = sorted(name for name, value in remaining.items() if not value)
        if not ready:
            raise RuntimeError(f"cyclic foreign keys among: {sorted(remaining)}")
        for name in ready:
            ordered.append(name)
            remaining.pop(name)
        for value in remaining.values():
            value.difference_update(ready)
    return ordered


def _parse_datetime(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _convert_row(table_name: str, row: dict, *, user_map: dict[str, str], storage_root: str, app_root: str) -> dict:
    model = Base.metadata.tables[table_name]

    def fix(value):
        if isinstance(value, str):
            for old, new in user_map.items():
                value = value.replace(old, new)
            if "{{STORAGE_ROOT}}" in value:
                value = value.replace("\\", "/").replace("{{STORAGE_ROOT}}", storage_root)
            if "{{APP_ROOT}}" in value:
                value = value.replace("\\", "/").replace("{{APP_ROOT}}", app_root)
            return value
        if isinstance(value, list):
            return [fix(item) for item in value]
        if isinstance(value, dict):
            return {key: fix(item) for key, item in value.items()}
        return value

    converted: dict = {}
    for name, value in row.items():
        if name not in model.columns:
            raise RuntimeError(f"{table_name}.{name} is not part of the current schema; regenerate the seed with the same code version")
        column = model.columns[name]
        column_type = column.type
        if isinstance(column_type, JSON):
            converted[name] = fix(value)
        elif isinstance(column_type, DateTime):
            converted[name] = _parse_datetime(value)
        elif isinstance(column_type, Boolean):
            converted[name] = None if value is None else bool(value)
        elif isinstance(column_type, Integer) and isinstance(value, (str,)):
            converted[name] = int(value)
        elif isinstance(column_type, Float) and isinstance(value, str):
            converted[name] = float(value)
        else:
            converted[name] = fix(value) if hasattr(value, "replace") or isinstance(value, (list, dict)) else value
    return converted


def _copy_files(seed_dir: Path, storage_path: Path, *, dry_run: bool, overwrite: bool) -> dict:
    source_root = seed_dir / "files" / "storage"
    result = {"copied": 0, "skipped": 0, "replaced": 0, "missing": 0, "bytes": 0}
    if not source_root.is_dir():
        return result
    for path in sorted(source_root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(source_root)
        target = storage_path / relative
        size = path.stat().st_size
        if target.exists():
            if target.stat().st_size == size:
                result["skipped"] += 1
                continue
            if not overwrite:
                print(f"[文件] 已存在且大小不同，跳过（加 --overwrite-files 可覆盖）：{relative.as_posix()}", flush=True)
                result["skipped"] += 1
                continue
            result["replaced"] += 1
        else:
            result["copied"] += 1
        result["bytes"] += size
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    return result


def import_seed(seed_dir: Path, *, dry_run: bool = False, overwrite_files: bool = False) -> dict:
    payload_path = seed_dir / "cloud_seed.json"
    if not payload_path.is_file():
        raise SystemExit(f"cloud_seed.json not found under {seed_dir}")
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    if payload.get("format") != "wenye-cloud-seed/v1":
        raise SystemExit(f"unsupported seed format: {payload.get('format')}")

    init_db()

    storage_root = settings.storage_path.resolve()
    storage_root_text = storage_root.as_posix()
    app_root_text = ROOT.resolve().as_posix()
    tables: dict[str, list[dict]] = {
        name: rows for name, rows in (payload.get("tables") or {}).items()
        if name not in EXCLUDED_FROM_IMPORT and name in Base.metadata.tables
    }
    if "users" not in tables or "projects" not in tables:
        raise SystemExit("seed must contain users and projects tables")

    report: dict = {"dry_run": dry_run, "tables": {}, "user_mapping": {}, "files": {}}

    with engine.begin() as conn:
        # 1) Users: reuse an existing account when the email already exists.
        users_table = Base.metadata.tables["users"]
        user_map: dict[str, str] = {}
        user_rows_to_insert: list[dict] = []
        for row in tables["users"]:
            existing = conn.execute(
                users_table.select().where(users_table.c.user_id == row["user_id"])
            ).first()
            if existing is not None:
                report["user_mapping"][row["user_id"]] = row["user_id"] + "（已存在，保留原密码）"
                continue
            email = row.get("email")
            if email:
                by_email = conn.execute(
                    users_table.select().where(users_table.c.email == email)
                ).first()
                if by_email is not None and by_email.user_id != row["user_id"]:
                    user_map[row["user_id"]] = by_email.user_id
                    report["user_mapping"][row["user_id"]] = by_email.user_id + "（按邮箱复用现有账号）"
                    continue
            user_rows_to_insert.append(row)
        tables_without_users = {name: rows for name, rows in tables.items() if name != "users"}
        order = _topo_order(set(tables_without_users) | {"users"})

        # 2) Insert rows in foreign-key order.
        for table_name in order:
            if table_name == "users":
                rows = user_rows_to_insert
            else:
                rows = tables_without_users.get(table_name, [])
            model = Base.metadata.tables[table_name]
            pk_cols = [col.name for col in model.columns if col.primary_key]
            pk = pk_cols[0]
            existing_ids: set = set()
            if rows:
                existing_ids = {
                    row[0] for row in conn.execute(model.select().with_only_columns(model.columns[pk]))
                }
            to_insert: list[dict] = []
            skipped = 0
            for row in rows:
                if row.get(pk) in existing_ids:
                    skipped += 1
                    continue
                converted = _convert_row(table_name, row, user_map=user_map, storage_root=storage_root_text, app_root=app_root_text)
                to_insert.append(converted)
            if not dry_run and to_insert:
                for start in range(0, len(to_insert), 50):
                    conn.execute(model.insert(), to_insert[start:start + 50])
            report["tables"][table_name] = {"seed": len(rows), "inserted": len(to_insert), "skipped_existing": skipped}

    report["files"] = _copy_files(seed_dir, storage_root, dry_run=dry_run, overwrite=overwrite_files)

    # 3) Verify in a fresh connection.
    with engine.connect() as conn:
        users_table = Base.metadata.tables["users"]
        projects_table = Base.metadata.tables["projects"]
        chat_sessions = Base.metadata.tables["chat_sessions"]
        chat_messages = Base.metadata.tables["chat_messages"]
        seed_admin = next((row for row in tables["users"] if row.get("role") == "admin"), None)
        admin_found = None
        if seed_admin:
            target_id = user_map.get(seed_admin["user_id"], seed_admin["user_id"])
            admin_found = conn.execute(users_table.select().where(users_table.c.user_id == target_id)).first()
        project_id = payload["project_id"]
        project_found = conn.execute(projects_table.select().where(projects_table.c.project_id == project_id)).first() is not None
        session_count = conn.execute(chat_sessions.select().with_only_columns(chat_sessions.c.session_id).where(chat_sessions.c.project_id == project_id)).all()
        session_ids = [row[0] for row in session_count]
        message_count = 0
        if session_ids:
            message_count = conn.execute(
                chat_messages.select().with_only_columns(chat_messages.c.message_id).where(chat_messages.c.session_id.in_(session_ids))
            ).all()
        report["verify"] = {
            "admin_found": bool(admin_found),
            "admin_email": seed_admin.get("email") if seed_admin else None,
            "project_found": project_found,
            "project_id": project_id,
            "chat_sessions": len(session_ids),
            "chat_messages": len(message_count),
        }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Import a cloud seed directory into the configured database")
    parser.add_argument("--seed-dir", default=str(Path("/app/seed") if Path("/app/seed").is_dir() else ROOT / "seed"))
    parser.add_argument("--dry-run", action="store_true", help="只检查与统计，不写入数据库和文件")
    parser.add_argument("--overwrite-files", action="store_true", help="目标文件存在且大小不同时覆盖")
    args = parser.parse_args()

    seed_dir = Path(args.seed_dir)
    report = import_seed(seed_dir, dry_run=args.dry_run, overwrite_files=args.overwrite_files)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    verify = report.get("verify") or {}
    ok = verify.get("admin_found") and verify.get("project_found")
    if args.dry_run:
        return 0
    if not ok:
        print("[失败] 校验未通过：管理员或项目不存在", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
