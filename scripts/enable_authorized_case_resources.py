"""按来源索引的授权结论放开案例资源。

背景：案例页只统计 ``enabled=True`` 的条目。此前一批文档在清单里被标为
``authorization_required=true``（``ingest_status`` 为待接入/允许后接入），
但案例来源索引中的“云端使用许可 / 第三方模型处理许可 / 公开展示许可”
三项均记录为“允许”，两处状态互相矛盾，导致多个案例显示 0 资料。

本脚本只处理同时满足以下全部条件的资源，其余一律不动：

1. 属于 ``resource_scope=case``，当前 ``enabled=false``；
2. 权限与核验状态本身达标（published / PASSED 等白名单）；
3. 能在 ``case_source_index`` 中找到对应来源，且三项许可均为“允许”；
4. 资源文件在磁盘上真实存在。

默认 dry-run，只打印将改动的内容；加 ``--apply`` 才写回清单并备份。

用法（项目根目录）：
    python scripts/enable_authorized_case_resources.py
    python scripts/enable_authorized_case_resources.py --apply
"""

from __future__ import annotations

import argparse
import json
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from app.core.database import SessionLocal  # noqa: E402
from app.core.db_models import KnowledgeEntry  # noqa: E402
from app.knowledge.service import PUBLISHED_PERMISSION, VERIFIED_STATUS  # noqa: E402

MANIFEST = ROOT / "resources" / "manifest.json"
PERMISSION_KEYS = ("云端使用许可", "第三方模型处理许可", "公开展示许可")
CASE_MATERIAL_TYPES = {"case_literature_document", "case_interview_document"}


def source_index(db) -> dict[str, dict]:
    """来源索引的多种键形式 -> 索引行。"""

    index: dict[str, dict] = {}
    rows = db.query(KnowledgeEntry).filter(KnowledgeEntry.entry_type == "case_source_index").all()
    for row in rows:
        data = row.structured_json or {}
        full_id = str(data.get("来源ID") or "").strip()
        project_key = str(data.get("项目来源键") or "").strip()
        project = str(data.get("项目ID") or "").strip()
        for key in {full_id, project_key, f"{project}/{full_id}" if project and full_id else ""}:
            if key:
                index.setdefault(key, data)
        if full_id.startswith("TP") and "-" in full_id:
            index.setdefault(full_id.split("-", 1)[1], data)
    return index


def lookup(index: dict[str, dict], case_id: str, source_id: str) -> dict | None:
    if not source_id:
        return None
    for key in (source_id, f"{case_id}/{source_id}", source_id.split("/")[-1]):
        if key in index:
            return index[key]
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="按来源索引授权放开案例资源")
    parser.add_argument("--apply", action="store_true", help="写回 manifest.json（默认只预览）")
    parser.add_argument(
        "--basis",
        default="来源索引三项许可（云端使用/第三方模型处理/公开展示）均为允许，项目负责人确认",
        help="写入 verification_basis 的授权依据",
    )
    args = parser.parse_args()

    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    resources = payload["resources"]

    db = SessionLocal()
    try:
        index = source_index(db)
    finally:
        db.close()

    eligible: list[dict] = []
    blocked: list[tuple[dict, str]] = []
    for item in resources:
        if item.get("resource_scope") != "case" or item.get("enabled"):
            continue
        if item.get("resource_type") not in CASE_MATERIAL_TYPES:
            blocked.append((item, "非文献/访谈类资源"))
            continue
        if item.get("permission_status") not in PUBLISHED_PERMISSION:
            blocked.append((item, f"权限状态不达标：{item.get('permission_status')}"))
            continue
        if item.get("verification_status") not in VERIFIED_STATUS:
            blocked.append((item, f"核验状态不达标：{item.get('verification_status')}"))
            continue
        row = lookup(index, str(item.get("case_id") or ""), str(item.get("source_id") or ""))
        if not row:
            blocked.append((item, "来源索引中无对应记录"))
            continue
        missing = [key for key in PERMISSION_KEYS if str(row.get(key)).strip() != "允许"]
        if missing:
            blocked.append((item, f"许可未全部为允许：{'、'.join(missing)}"))
            continue
        if not (ROOT / "resources" / item["relative_path"]).is_file():
            blocked.append((item, "资源文件不存在"))
            continue
        eligible.append(item)

    counts = Counter(str(item.get("case_id")) for item in eligible)
    print(f"可放开 {len(eligible)} 份，涉及 {len(counts)} 个案例：")
    for case_id, count in sorted(counts.items()):
        print(f"  {case_id}: {count} 份")
    print(f"保持锁定 {len(blocked)} 份：")
    for item, reason in blocked:
        print(f"  - {item.get('case_id')} {item.get('relative_path')} —— {reason}")

    if not args.apply:
        print("\n预览模式，未修改文件。加 --apply 写回 manifest.json。")
        return

    if not eligible:
        print("\n没有需要改动的资源。")
        return

    backup_dir = ROOT / "backups"
    backup_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = backup_dir / f"manifest_{stamp}.json"
    shutil.copy2(MANIFEST, backup)
    print(f"\n已备份清单：{backup}")

    for item in eligible:
        item["enabled"] = True
        item["authorization_required"] = False
        item["verification_basis"] = args.basis
        meta = item.get("ingest_metadata") or {}
        meta["ingest_status"] = "已接入"
        meta["ingest_note"] = f"{stamp} 按来源索引授权结论放开"
        item["ingest_metadata"] = meta

    MANIFEST.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写回 {MANIFEST}，本次放开 {len(eligible)} 份。")


if __name__ == "__main__":
    main()
