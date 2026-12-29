"""Copy and register a completed knowledge-base folder without publishing everything.

The source folder is treated as evidence/data.  This command copies files into
the runtime resource tree, creates explicit manifest records, and leaves
interviews, raw questionnaires, indexes and binary attachments disabled.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from app.knowledge.service import parse_tables


ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "resources"
MANIFEST = RESOURCES / "manifest.json"
CASE_DIR_NAMES = {
    "TP01": "TP01_峡江号子",
    "TP02": "TP02_蜀锦织绣",
    "TP04": "TP04_楚香制作技艺",
    "TP05": "TP05_葛村榼子",
    "TP06": "TP06_湖北大鼓",
    "TP07": "TP07_冠县查拳",
    "TP08": "TP08_山东吕剧",
    "TP09": "TP09_汉绣",
    "TP10": "TP10_小金口麒麟舞",
    "TP11": "TP11_成都皮影",
    "TP12": "TP12_光明烙画",
}


def _resource_id(relative_path: str) -> str:
    return "res_" + hashlib.sha1(relative_path.encode("utf-8")).hexdigest()[:16]


def _case_id(value: str) -> str:
    match = re.search(r"TP\d{2}", value or "")
    return match.group(0) if match else ""


def _allowed(value: str) -> bool:
    return value.strip() in {"允许", "已获准", "公开", "公开资料", "published", "已授权"}


def _strict_verified(value: str) -> bool:
    value = value.strip()
    return "已核验" in value and "部分" not in value and "待" not in value


def _row_matches(row: dict[str, Any], *, case_id: str, name: str, stem: str) -> bool:
    if _case_id(str(row.get("项目ID", ""))) != case_id:
        return False
    values = [str(row.get(key, "")) for key in ("文件名称", "原始文件相对路径", "原始文件名称", "资料ID", "来源ID")]
    if any(value and (name == value or name in value or value in name) for value in values):
        return True
    ids = [value for value in values if value]
    return any(len(value) >= 5 and value.replace("‑", "-") in stem.replace("‑", "-") for value in ids)


def _metadata_for(path: Path, case_id: str, registry: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
    name = path.name
    stem = path.stem
    row = next((item for item in registry if _row_matches(item, case_id=case_id, name=name, stem=stem)), None)
    if row is None:
        row = next((item for item in sources if _row_matches(item, case_id=case_id, name=name, stem=stem)), None)
    row = row or {}
    permissions = [row.get("allow_cloud", ""), row.get("allow_llm", ""), row.get("allow_display", "")]
    if not any(permissions):
        permissions = [row.get("云端使用许可", ""), row.get("第三方模型处理许可", ""), row.get("公开展示许可", "")]
    all_allowed = bool(permissions) and all(_allowed(str(value)) for value in permissions)
    verification = str(row.get("核验状态", "")).strip()
    ingest_status = str(row.get("接入状态", "")).strip()
    return {
        "case_id": case_id,
        "source_id": str(row.get("来源ID", "") or row.get("资料ID", "")).strip(),
        "material_id": str(row.get("资料ID", "")).strip(),
        "permission_status": "published" if all_allowed else "case_restricted",
        "verification_status": "PASSED" if _strict_verified(verification) else "待审核",
        "registry_verification": verification,
        "ingest_status": ingest_status,
        "all_allowed": all_allowed,
        "registry_row": row,
    }


def _copy_one(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _destination_for(source_root: Path, path: Path) -> tuple[Path, str, str]:
    relative = path.relative_to(source_root)
    if relative.parts[0] == "资料登记表.md":
        return RESOURCES / "cases" / "baijiezhiyi" / "indexes" / "资料登记表.md", "case_material_registry", "baijiezhiyi"
    if relative.parts[0] == "资料来源索引.md":
        return RESOURCES / "cases" / "baijiezhiyi" / "indexes" / "资料来源索引.md", "case_source_index", "baijiezhiyi"
    if relative.parts[0].startswith("问卷录入_"):
        return RESOURCES / "cases" / "baijiezhiyi" / "questionnaires" / relative.parts[0], "case_questionnaire_data", "baijiezhiyi"
    if relative.parts[0] == "原始证据附件":
        return RESOURCES / "cases" / "baijiezhiyi" / "attachments" / Path(*relative.parts[1:]), "case_attachment", "baijiezhiyi"

    project = relative.parts[1]
    case_id = _case_id(project)
    project = CASE_DIR_NAMES.get(case_id, project)
    rest = list(relative.parts[2:])
    if rest and rest[0] == "literature":
        return RESOURCES / "cases" / "baijiezhiyi" / "literature" / project / Path(*rest[1:]), "case_literature_document", case_id
    if rest and rest[0] == "interviews":
        return RESOURCES / "cases" / "baijiezhiyi" / "interviews" / "restricted" / project / Path(*rest[1:]), "case_interview_document", case_id
    if rest and rest[0] == "comparative_references":
        return RESOURCES / "cases" / "baijiezhiyi" / "comparative_references" / project / Path(*rest[1:]), "case_literature_document", case_id
    if path.suffix.lower() in {".md", ".txt"} and ("访谈" in path.name or re.search(r"TP\d{2}[-‑]F\d+", path.name)):
        return RESOURCES / "cases" / "baijiezhiyi" / "interviews" / "restricted" / project / path.name, "case_interview_document", case_id
    return RESOURCES / "cases" / "baijiezhiyi" / "literature" / project / path.name, "case_literature_document", case_id


def build_manifest(source_root: Path) -> dict[str, Any]:
    registry = parse_tables(source_root / "资料登记表.md")
    sources = parse_tables(source_root / "资料来源索引.md")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    existing = {str(item.get("relative_path")): item for item in manifest.get("resources", [])}
    copied = 0
    added = 0
    by_type: dict[str, int] = {}

    files = [path for path in source_root.rglob("*") if path.is_file()]
    for source in sorted(files):
        destination, resource_type, collection_or_case = _destination_for(source_root, source)
        _copy_one(source, destination)
        copied += 1
        relative = destination.relative_to(RESOURCES).as_posix()
        case_id = collection_or_case if resource_type.startswith("case_") and collection_or_case != "baijiezhiyi" else ""
        meta = _metadata_for(source, case_id, registry, sources) if case_id else {}

        enabled = False
        if resource_type == "case_literature_document":
            enabled = bool(meta.get("ingest_status") == "可接入" and meta.get("all_allowed") and meta.get("verification_status") == "PASSED" and "comparative_references" not in source.parts)
        item = {
            "resource_id": _resource_id(relative),
            "resource_scope": "case",
            "resource_type": resource_type,
            "relative_path": relative,
            "collection_id": "baijiezhiyi",
            "case_id": case_id or None,
            "source_id": meta.get("source_id", ""),
            "version": "v1",
            "permission_status": meta.get("permission_status", "case_restricted") or "case_restricted",
            "verification_status": meta.get("verification_status", "待审核") or "待审核",
            "enabled": enabled,
            "authorization_required": not enabled,
            "ingest_metadata": {
                "material_id": meta.get("material_id", ""),
                "registry_verification": meta.get("registry_verification", ""),
                "ingest_status": meta.get("ingest_status", ""),
                "source_relative_path": source.relative_to(source_root).as_posix(),
            },
        }
        if relative not in existing:
            manifest.setdefault("resources", []).append(item)
            existing[relative] = item
            added += 1
        else:
            previous = existing[relative]
            previous_basis = str(previous.get("verification_basis", ""))
            previously_approved = previous.get("verification_status") in {"已核验", "通过", "PASSED", "published"} and previous_basis.startswith("项目负责人确认")
            previous_permission = previous.get("permission_status")
            previous_ingest = (previous.get("ingest_metadata") or {}).get("ingest_status")
            existing[relative].update({key: value for key, value in item.items() if key not in {"resource_id", "relative_path"}})
            # Preserve an explicit local approval when the source is re-copied;
            # otherwise a later registration run would silently reintroduce
            # the old registry's partial-verification state.
            if previously_approved:
                existing[relative]["verification_status"] = "PASSED"
                existing[relative]["verification_basis"] = previous_basis
                if previous.get("enabled") and previous_permission == item.get("permission_status") and previous_ingest == meta.get("ingest_status"):
                    existing[relative]["enabled"] = True
                    existing[relative]["authorization_required"] = False
        by_type[resource_type] = by_type.get(resource_type, 0) + 1

    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"source": str(source_root), "copied": copied, "manifest_added": added, "manifest_total": len(manifest.get("resources", [])), "by_type": by_type}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, help="整理完成版知识库目录")
    args = parser.parse_args()
    source_root = Path(args.source).resolve()
    if not source_root.is_dir():
        raise SystemExit(f"源目录不存在：{source_root}")
    print(json.dumps(build_manifest(source_root), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
