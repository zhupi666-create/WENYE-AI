"""Load the supplied ICH Excel/Markdown resources without rewriting them.

The two workbooks remain the source of truth. This module normalizes cell
values only for JSON/API use and reports missing attachments explicitly.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from app.core.config import settings


RESOURCE_RELATIVE_PATHS = {
    "category_dictionary": "knowledge/ich_archive/configs/01_非遗资源分类与编码字典.xlsx",
    "field_schema": "knowledge/ich_archive/configs/02_非遗资源录入字段规范.xlsx",
    "archive_rules": "knowledge/ich_archive/rules/03_非遗资源分类与建档规则.md",
    "standards_reference": "knowledge/ich_archive/references/04_非遗分类与著录标准依据.md",
}


def ich_root() -> Path:
    return settings.resources_path / "knowledge" / "ich_archive"


def _json_value(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if value is None:
        return ""
    return value


def _clean_header(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).strip()


def read_sheet(path: Path, sheet_name: str) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    workbook = load_workbook(path, read_only=True, data_only=True)
    if sheet_name not in workbook.sheetnames:
        return []
    sheet = workbook[sheet_name]
    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [_clean_header(value) for value in rows[0]]
    result: list[dict[str, Any]] = []
    for row_number, row in enumerate(rows[1:], start=2):
        values = list(row) + [None] * max(0, len(headers) - len(row))
        item = {headers[index]: _json_value(values[index]) for index in range(len(headers)) if headers[index]}
        if any(str(value).strip() for value in item.values() if value is not None):
            item["_row"] = row_number
            result.append(item)
    return result


def _split_values(value: Any) -> list[str]:
    text = str(value or "").strip()
    if not text or text in {"—", "-", "无", "无变更"}:
        return []
    return [part.strip() for part in re.split(r"[;,；、|]+", text) if part.strip()]


def _attachment_name(value: Any) -> str:
    """Resolve workbook paths relative to the module attachment directory."""

    text = str(value or "").strip().replace("\\", "/")
    if not text or text in {"—", "-"}:
        return ""
    prefix = "evidence/attachments/"
    return text[len(prefix):] if text.startswith(prefix) else text


def attachment_directories() -> list[Path]:
    """Directories that may legitimately hold registered evidence files.

    The ICH rule pack keeps its own ``evidence/attachments`` directory.  The
    demonstration evidence files that were added later were registered in the
    public case library's ``attachments`` directory instead, so the report must
    check both places rather than claim they are missing.
    """

    return [
        ich_root() / "evidence" / "attachments",
        settings.case_library_path / "baijiezhiyi" / "attachments",
    ]


def _relative_to_resources(path: Path) -> str:
    try:
        return path.relative_to(settings.resources_path).as_posix()
    except ValueError:
        return path.as_posix()


def _date_free_stem(name: str) -> str:
    return re.sub(r"_20\d{6}(?=\.[A-Za-z0-9]+$)", "", name)


def resolve_attachment(name: str) -> dict[str, Any]:
    """Locate a registered attachment in the known directories.

    Returns an explicit resolution record so the configuration report can
    distinguish "truly missing" from "present in another registered path".
    Near matches (same evidence ID, different date suffix) are reported for
    manual confirmation but are never treated as verified evidence.
    """

    registered = name.replace("\\", "/").removeprefix("evidence/attachments/")
    if not registered or registered in {"—", "-"}:
        return {"name": "", "found": False, "resolved_path": "", "checked_dirs": [], "near_matches": []}
    checked: list[str] = []
    for directory in attachment_directories():
        candidate = directory / registered
        checked.append(_relative_to_resources(directory))
        if candidate.exists():
            return {
                "name": registered,
                "found": True,
                "resolved_path": _relative_to_resources(candidate),
                "checked_dirs": checked,
                "near_matches": [],
            }
    near: list[str] = []
    stem = _date_free_stem(registered)
    for directory in attachment_directories():
        if not directory.exists():
            continue
        for item in directory.iterdir():
            if item.is_file() and _date_free_stem(item.name) == stem and item.name != registered:
                near.append(_relative_to_resources(item))
    return {
        "name": registered,
        "found": False,
        "resolved_path": "",
        "checked_dirs": checked,
        "near_matches": sorted(near),
    }


def _attachment_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    resolution: list[dict[str, Any]] = []
    found: list[str] = []
    missing: list[str] = []
    near: dict[str, list[str]] = {}
    for row in rows:
        evidence_id = str(row.get("证据ID", ""))
        file_names = [_attachment_name(name) for name in [*_split_values(row.get("本地文件")), *_split_values(row.get("截图文件"))]]
        for name in dict.fromkeys(item for item in file_names if item):
            record = resolve_attachment(name)
            resolution.append({"evidence_id": evidence_id, **record})
            if record["found"]:
                found.append(record["resolved_path"])
            else:
                missing.append(name)
                if record["near_matches"]:
                    near[name] = record["near_matches"]
    return {
        "attachment_dirs": [_relative_to_resources(path) for path in attachment_directories()],
        "attachment_resolution": resolution,
        "resolved_attachments": sorted(set(found)),
        "missing_attachments": sorted(set(missing)),
        "near_match_attachments": near,
    }


def config_report_attachment_details() -> dict[str, Any]:
    return _attachment_report(category_config()["证据清单"])


def category_config() -> dict[str, Any]:
    path = ich_root() / "configs" / "01_非遗资源分类与编码字典.xlsx"
    l1 = read_sheet(path, "一级门类")
    l2 = read_sheet(path, "二级分类")
    official = read_sheet(path, "官方认定记录")
    mappings = read_sheet(path, "案例映射")
    evidence = read_sheet(path, "证据清单")
    return {
        "一级门类": l1,
        "二级分类": l2,
        "官方认定记录": official,
        "案例映射": mappings,
        "证据清单": evidence,
        "version": "source-file",
    }


def case_catalog() -> list[dict[str, Any]]:
    """Read the existing public case directory only for ID association."""

    path = settings.case_library_path / "baijiezhiyi" / "project_profiles" / "case_catalog.json"
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return payload if isinstance(payload, list) else []


def field_config() -> dict[str, Any]:
    path = ich_root() / "configs" / "02_非遗资源录入字段规范.xlsx"
    common = read_sheet(path, "通用字段")
    special = read_sheet(path, "门类专用字段")
    enums = read_sheet(path, "枚举值")
    evidence = read_sheet(path, "证据结构")
    candidates = read_sheet(path, "字段候选值")
    code_history = read_sheet(path, "编码变更记录")
    by_category: dict[str, list[dict[str, Any]]] = {}
    for row in special:
        by_category.setdefault(str(row.get("一级编码", "")), []).append(row)
    enum_map: dict[str, list[dict[str, Any]]] = {}
    for row in enums:
        enum_map.setdefault(str(row.get("枚举名", "")), []).append(row)
    return {
        "通用字段": common,
        "门类专用字段": special,
        "门类专用字段_by_category": by_category,
        "枚举值": enums,
        "枚举值_by_name": enum_map,
        "证据结构": evidence,
        "字段候选值": candidates,
        "编码变更记录": code_history,
        "version": "source-file",
    }


def _file_metadata(path: Path, key: str) -> dict[str, Any]:
    if not path.exists():
        return {"key": key, "relative_path": RESOURCE_RELATIVE_PATHS[key], "exists": False}
    content = path.read_bytes()
    return {
        "key": key,
        "relative_path": RESOURCE_RELATIVE_PATHS[key],
        "exists": True,
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "modified_at": datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
    }


def resource_metadata() -> list[dict[str, Any]]:
    paths = {
        "category_dictionary": ich_root() / "configs" / "01_非遗资源分类与编码字典.xlsx",
        "field_schema": ich_root() / "configs" / "02_非遗资源录入字段规范.xlsx",
        "archive_rules": ich_root() / "rules" / "03_非遗资源分类与建档规则.md",
        "standards_reference": ich_root() / "references" / "04_非遗分类与著录标准依据.md",
    }
    return [_file_metadata(paths[key], key) for key in paths]


def _expected_counts(config: dict[str, Any]) -> dict[str, int]:
    return {
        "一级门类": 10,
        "二级分类": 34,
        "官方认定记录": 15,
        "案例映射": 12,
        "证据清单": 30,
    }


def validate_configs() -> dict[str, Any]:
    category = category_config()
    fields = field_config()
    errors: list[str] = []
    warnings: list[str] = []
    counts = {key: len(value) for key, value in category.items() if isinstance(value, list)}
    counts.update({
        "通用字段": len(fields["通用字段"]),
        "门类专用字段": len(fields["门类专用字段"]),
        "枚举值": len(fields["枚举值"]),
        "证据结构": len(fields["证据结构"]),
        "字段候选值": len(fields["字段候选值"]),
        "编码变更记录": len(fields["编码变更记录"]),
    })
    expected = _expected_counts(category)
    for key, value in expected.items():
        if counts.get(key) != value:
            errors.append(f"{key}数量为{counts.get(key, 0)}，预期{value}")

    l1_codes = [str(row.get("一级编码", "")) for row in category["一级门类"]]
    if len(l1_codes) != len(set(l1_codes)):
        errors.append("一级编码存在重复")
    l2_codes = [str(row.get("二级编码", "")) for row in category["二级分类"]]
    if len(l2_codes) != len(set(l2_codes)):
        errors.append("二级编码存在重复")
    l1_set = set(l1_codes)
    for row in category["二级分类"]:
        if str(row.get("一级编码", "")) not in l1_set:
            errors.append(f"二级分类 {row.get('二级编码')} 所属一级门类不存在")
    for code in l1_codes:
        fallbacks = [row for row in category["二级分类"] if str(row.get("一级编码")) == code and str(row.get("二级编码", "")).endswith("-99")]
        if len(fallbacks) != 1:
            errors.append(f"一级门类 {code} 的兜底类别不是唯一一个")

    case_ids = [str(row.get("案例ID", "")) for row in category["案例映射"]]
    if len(case_ids) != len(set(case_ids)):
        errors.append("案例映射案例ID存在重复")
    mapping_uids = [str(row.get("uid", "")) for row in category["案例映射"]]
    mapping_codes = [str(row.get("resource_code", "")) for row in category["案例映射"]]
    if len(mapping_uids) != len(set(mapping_uids)):
        errors.append("案例映射uid存在重复")
    if len(mapping_codes) != len(set(mapping_codes)):
        errors.append("案例映射resource_code存在重复")
    if set(case_ids) != {f"TP{index:02d}" for index in range(1, 13)}:
        errors.append("案例映射未完整覆盖TP01—TP12")
    catalog_ids = {str(row.get("case_id", "")) for row in case_catalog()}
    if catalog_ids and not set(case_ids).issubset(catalog_ids):
        warnings.append("部分专项案例映射未在现有case_catalog.json中找到")
    mapping_ids = set(case_ids)
    for row in category["官方认定记录"]:
        if str(row.get("案例ID", "")) not in mapping_ids:
            errors.append(f"官方认定记录 {row.get('认定ID')} 关联了不存在的案例")
    official_counts: dict[str, int] = {}
    for row in category["官方认定记录"]:
        official_counts[str(row.get("案例ID", ""))] = official_counts.get(str(row.get("案例ID", "")), 0) + 1
    for row in category["案例映射"]:
        expected_count = str(row.get("认定记录数", ""))
        if expected_count.isdigit() and int(expected_count) != official_counts.get(str(row.get("案例ID", "")), 0):
            warnings.append(f"{row.get('案例ID')}认定记录数登记为{expected_count}，实际为{official_counts.get(str(row.get('案例ID', '')), 0)}")

    common_ids = [str(row.get("字段标识", "")) for row in fields["通用字段"]]
    special_ids = [str(row.get("字段标识", "")) for row in fields["门类专用字段"]]
    if len(common_ids) != len(set(common_ids)):
        errors.append("通用字段标识存在重复")
    if len(special_ids) != len(set(special_ids)):
        errors.append("门类专用字段标识存在重复")
    duplicate_ids = set(common_ids) & set(special_ids)
    if duplicate_ids:
        errors.append(f"通用字段和门类专用字段重复：{sorted(duplicate_ids)}")
    enum_pairs = [(str(row.get("枚举名", "")), str(row.get("枚举值", ""))) for row in fields["枚举值"] if str(row.get("枚举值", "")).strip()]
    if len(enum_pairs) != len(set(enum_pairs)):
        errors.append("枚举名与枚举值组合存在重复")
    evidence_ids = [str(row.get("证据ID", "")) for row in category["证据清单"]]
    if len(evidence_ids) != len(set(evidence_ids)):
        errors.append("证据ID存在重复")

    attachment_report = _attachment_report(category["证据清单"])
    missing_attachments = attachment_report["missing_attachments"]
    if missing_attachments:
        warnings.append(
            f"登记但未找到的附件：{len(missing_attachments)} 个（已解析 {len(attachment_report['resolved_attachments'])} 个）"
        )
    near_matches = attachment_report["near_match_attachments"]
    if near_matches:
        warnings.append(f"文件名与登记不一致、待人工核对：{len(near_matches)} 个")

    return {
        "resources": resource_metadata(),
        "counts": counts,
        "expected": expected,
        "errors": sorted(set(errors)),
        "warnings": sorted(set(warnings)),
        **attachment_report,
        "example_rows_excluded": True,
        "rules_version": "v2.0 (source file; updated 2026-11-29)",
        "compatibility_notes": [
            "region_code不由AI生成；地区名称可作为候选，行政区划代码需人工或权威表确认。",
            "project_level在草稿阶段可为空；未查到正式级别时保持待核验，不补写级别。",
            "review_status、review_flags分开保存；原始‘已核验/未查到’标记不在导入时重写。",
            "权限等级按三项许可计算：全开为公开，允许云端与模型但不展示为内部，其余为受限。",
            "编码变更记录工作表中的示例行不执行；仅由正式档案确认建档或人工变更产生历史。",
        ],
    }


def field_schema_for(category_l1: str | None = None) -> dict[str, Any]:
    config = field_config()
    common = list(config["通用字段"])
    special = list(config["门类专用字段_by_category"].get(str(category_l1 or ""), []))
    return {
        "common": common,
        "specialized": special,
        "fields": common + special,
        "enums": config["枚举值_by_name"],
        "evidence_structure": config["证据结构"],
        "version": config["version"],
    }


def public_category_payload() -> dict[str, Any]:
    config = category_config()
    return {
        "l1": config["一级门类"],
        "l2": config["二级分类"],
        "case_mappings": [row for row in config["案例映射"] if str(row.get("review_status", "")) in {"已核验", "已发布"}],
        # Official rows are imported as structured data for admin/reviewer use.
        # They are not exposed through the public configuration endpoint until
        # an explicit row-level verification status exists in the source file.
        "official_records": [row for row in config["官方认定记录"] if str(row.get("核验状态", "")) in {"已核验", "已发布"}],
        "evidence": [row for row in config["证据清单"] if str(row.get("状态", "")) in {"已取证", "已核验"}],
        "config_report": validate_configs(),
    }
