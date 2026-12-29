import json
from pathlib import Path

from app.core.config import settings


def case_root() -> Path:
    return settings.case_library_path


def list_cases() -> list[dict[str, object]]:
    root = case_root()
    catalog = root / "baijiezhiyi" / "project_profiles" / "case_catalog.json"
    if not catalog.exists():
        return []
    records = json.loads(catalog.read_text(encoding="utf-8"))
    return [
        {
            "case_id": item["case_id"],
            "title": item["title"],
            "root_path": "cases/baijiezhiyi/project_profiles",
            "status": "published" if item.get("enabled") else ("pending_authorization" if item.get("verification_status") in {"PASSED", "已核验"} else "pending_review"),
            "metadata": {
                "category": item.get("category", ""),
                "level": item.get("level", ""),
                "province": item.get("province", ""),
                "city": item.get("city", ""),
                "region": item.get("region", ""),
                "summary": item.get("summary", ""),
                "verification_status": item.get("verification_status", "待核验"),
                "verification_basis": item.get("verification_basis", ""),
                "permission_status": item.get("permission_status", "待授权"),
                "authorized": bool(item.get("authorized", False)),
                "resource_count": 0,
            },
        }
        for item in records
    ]


def get_case(case_id: str) -> dict[str, object] | None:
    if case_id == "baijiezhiyi":
        return {
            "case_id": "baijiezhiyi",
            "title": "百街知遗案例库",
            "root_path": "cases/baijiezhiyi",
            "status": "published",
            "metadata": {"collection": "baijiezhiyi", "resource_count": 0},
        }
    return next((case for case in list_cases() if case["case_id"] == case_id), None)
