"""Publish the currently restricted, verified case-library knowledge entries.

This is an explicit, auditable migration for the owner's request to publish
the 355 currently restricted case-library records. It only changes
KnowledgeEntry/KnowledgeResource rows whose entries are not already in the
published permission set; project uploads and raw storage files are never
selected. Run without ``--apply`` first to inspect the target count.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.database import SessionLocal, init_db
from app.core.db_models import KnowledgeEntry, KnowledgeResource


MANIFEST = ROOT / "resources" / "manifest.json"
PUBLISHED = {"公开资料", "公开", "published", "已授权"}
VERIFIED = {"已核验", "通过", "PASSED", "published"}
EXPECTED_COUNT = 355
APPROVAL_NOTE = "项目负责人确认：受限记录已全部批准公开（本地登记）"


def _targets(db):
    rows = list(
        db.scalars(
            select(KnowledgeEntry).where(
                KnowledgeEntry.resource_scope == "case",
                ~KnowledgeEntry.permission_status.in_(PUBLISHED),
            )
        ).all()
    )
    unverified = [row for row in rows if row.verification_status not in VERIFIED]
    if unverified:
        raise RuntimeError(
            "拒绝公开未核验条目：" + ", ".join(row.entry_id for row in unverified[:10])
        )
    resource_ids = {row.resource_id for row in rows if row.resource_id}
    resources = list(
        db.scalars(select(KnowledgeResource).where(KnowledgeResource.resource_id.in_(resource_ids))).all()
    )
    return rows, resources


def _manifest_targets(resource_ids: set[str]) -> tuple[dict, list[dict]]:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    items = [item for item in data.get("resources", []) if item.get("resource_id") in resource_ids]
    found = {item.get("resource_id") for item in items}
    missing = sorted(resource_ids - found)
    if missing:
        raise RuntimeError("manifest 缺少对应资源：" + ", ".join(missing))
    return data, items


def publish(*, apply: bool = False, expected_count: int = EXPECTED_COUNT) -> dict[str, object]:
    init_db()
    db = SessionLocal()
    try:
        rows, resources = _targets(db)
        if expected_count >= 0 and len(rows) not in {0, expected_count}:
            raise RuntimeError(f"受限条目数量为 {len(rows)}，与预期 {expected_count} 不一致；未执行修改")
        resource_ids = {resource.resource_id for resource in resources}
        manifest, manifest_items = _manifest_targets(resource_ids)
        result = {
            "entry_count": len(rows),
            "resource_count": len(resources),
            "manifest_count": len(manifest_items),
            "applied": bool(apply),
            "already_published": not rows,
            "resource_ids": sorted(resource_ids),
        }
        if not apply or not rows:
            return result

        for row in rows:
            row.permission_status = "published"
            row.enabled = True
        for resource in resources:
            resource.permission_status = "published"
            resource.enabled = True
        db.commit()

        for item in manifest_items:
            item["permission_status"] = "published"
            item["enabled"] = True
            item["authorization_required"] = False
            item["verification_basis"] = APPROVAL_NOTE
        MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return result
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="写入数据库和 resources/manifest.json")
    parser.add_argument("--expected-count", type=int, default=EXPECTED_COUNT)
    args = parser.parse_args()
    print(json.dumps(publish(apply=args.apply, expected_count=args.expected_count), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
