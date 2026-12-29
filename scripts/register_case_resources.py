"""Register newly supplied case Markdown files as disabled manifest entries.

Registration is deliberately separate from import: discovering a file never
publishes it. A reviewer must update permission, verification and enabled
fields after the format and source relationships pass review.
"""

import argparse
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "resources"
MANIFEST = RESOURCES / "manifest.json"


def resource_id(path: str) -> str:
    return "res_" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:16]


def discover() -> list[dict[str, object]]:
    case_root = RESOURCES / "cases" / "baijiezhiyi"
    rows: list[dict[str, object]] = []
    for path in sorted((case_root / "literature").glob("TP*/*.md")):
        relative = path.relative_to(RESOURCES).as_posix()
        rows.append({"resource_id": resource_id(relative), "resource_scope": "case", "resource_type": "case_literature_document", "relative_path": relative, "collection_id": "baijiezhiyi", "case_id": path.parent.name.split("_", 1)[0], "source_id": "", "version": "v1", "permission_status": "待授权", "verification_status": "待审核", "enabled": False, "authorization_required": True})
    for path, kind in ((case_root / "indexes" / "资料来源索引.md", "case_source_index"), (case_root / "indexes" / "资料登记表.md", "case_material_registry")):
        if path.exists() and "待补充" not in path.read_text(encoding="utf-8"):
            relative = path.relative_to(RESOURCES).as_posix()
            rows.append({"resource_id": resource_id(relative), "resource_scope": "case", "resource_type": kind, "relative_path": relative, "collection_id": "baijiezhiyi", "source_id": "", "version": "v1", "permission_status": "待授权", "verification_status": "待审核", "enabled": False})
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    existing = {item.get("relative_path"): item for item in data.get("resources", [])}
    discovered = discover()
    added = []
    for item in discovered:
        if item["relative_path"] not in existing:
            added.append(item)
            if not args.dry_run:
                data.setdefault("resources", []).append(item)
    if not args.dry_run:
        MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"discovered": len(discovered), "new": len(added), "paths": [item["relative_path"] for item in added], "dry_run": args.dry_run}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
