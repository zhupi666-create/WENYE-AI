"""Validate and import the supplied non-heritage archive resources.

This command is intentionally additive and idempotent. It creates the module's
tables through the existing ``init_db`` path and upserts the official-record,
case-mapping, and evidence indexes. It never removes user data or attachments.
"""

from __future__ import annotations

import argparse
import json

from app.core.database import SessionLocal, init_db
from app.services.ich_archive.resource_loader import validate_configs
from app.services.ich_archive.service import sync_reference_records


def main() -> int:
    parser = argparse.ArgumentParser(description="导入非遗资源分类与建档配置")
    parser.add_argument("--dry-run", action="store_true", help="只校验四份资源，不写入数据库")
    args = parser.parse_args()

    report = validate_configs()
    if not args.dry_run and not report["errors"]:
        init_db()
        with SessionLocal() as db:
            report["import"] = sync_reference_records(db)
    report["dry_run"] = args.dry_run
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
