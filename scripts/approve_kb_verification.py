"""Record the owner's verification approval without bypassing access controls.

This is intentionally separate from ``import_knowledge.py``: it changes the
publication manifest, while the importer remains responsible for rebuilding
the database entries.  It promotes only verification state.  A case document
is made active only when its existing ingest metadata already says ``可接入``;
permissions, cloud/model licences, restricted interviews and raw data are not
expanded by this command.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "resources" / "manifest.json"
VERIFIED = {"已核验", "通过", "PASSED", "published"}
PUBLISHED = {"公开资料", "公开", "published", "已授权"}
APPROVABLE_TYPES = {
    "terminology",
    "case_literature_document",
    "case_source_index",
    "case_material_registry",
    "case_questionnaire_data",
}


def approve(manifest_path: Path = MANIFEST) -> dict[str, int]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    changed = 0
    activated = 0
    kept_restricted = 0
    for item in data.get("resources", []):
        resource_type = str(item.get("resource_type", ""))
        if resource_type not in APPROVABLE_TYPES:
            continue
        if item.get("verification_status") not in VERIFIED:
            item["verification_status"] = "PASSED"
            changed += 1
        item["verification_basis"] = "项目负责人确认：当前待核验记录已完成核验（本地登记）"

        # Only activate a case document whose existing registry explicitly
        # permits ingestion.  This does not authorize restricted data.
        metadata = item.get("ingest_metadata") or {}
        can_activate = (
            resource_type == "case_literature_document"
            and item.get("permission_status") in PUBLISHED
            and metadata.get("ingest_status") == "可接入"
            and "comparative_references" not in str(item.get("relative_path", ""))
        )
        if can_activate and not item.get("enabled", False):
            item["enabled"] = True
            item["authorization_required"] = False
            activated += 1
        elif resource_type != "terminology" and not item.get("enabled", False):
            kept_restricted += 1

    manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"verification_updated": changed, "resources_activated": activated, "resources_kept_disabled": kept_restricted}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    args = parser.parse_args()
    print(json.dumps(approve(args.manifest), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
