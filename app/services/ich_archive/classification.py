"""Deterministic classification and field/rule validation."""

from __future__ import annotations

import re
from typing import Any

from app.services.ich_archive.resource_loader import category_config, field_schema_for


def _norm(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _contains_any(text: str, terms: list[str]) -> bool:
    return any(term and term.casefold() in text for term in terms)


def _l1_name(config: dict[str, Any], code: str) -> str:
    row = next((item for item in config["一级门类"] if str(item.get("一级编码")) == str(code)), None)
    return str(row.get("一级分类名称", "")) if row else ""


def classify_resource(*, title: str, text: str = "", case_id: str | None = None, category_l1: str | None = None) -> dict[str, Any]:
    config = category_config()
    mappings = {str(row.get("案例ID")): row for row in config["案例映射"]}
    if case_id and case_id in mappings:
        mapping = mappings[case_id]
        l2_row = next((item for item in config["二级分类"] if str(item.get("二级编码")) == str(mapping.get("二级编码", ""))), None)
        return {
            "category_l1": str(mapping.get("一级编码", "")),
            "category_l2": str(mapping.get("二级编码", "")),
            "category_l1_name": _l1_name(config, str(mapping.get("一级编码", ""))),
            "category_l2_name": str((l2_row or {}).get("二级类别", "")),
            "source": "official_case_mapping",
            "basis": "按分类字典「案例映射」确定，与公共案例库编号一致",
            "matched_keywords": [],
            "review_status": str(mapping.get("review_status", "待核验")),
            "review_flags": [flag for flag in re.split(r"[;,；]+", str(mapping.get("review_flags", ""))) if flag],
            "matches": [],
        }

    haystack = _norm(f"{title}\n{text}")
    allowed_l1 = str(category_l1 or "")
    alias_flags: list[str] = []
    if not allowed_l1:
        for row in config["一级门类"]:
            aliases = [item for item in re.split(r"[;,；、|]+", str(row.get("历史名称与别称", ""))) if item and item not in {"无变更", "—", "-"}]
            if _contains_any(haystack, aliases):
                allowed_l1 = str(row.get("一级编码", ""))
                alias_flags.append("历史门类名称已按字典归一")
                break
    candidates: list[dict[str, Any]] = []
    for row in config["二级分类"]:
        l1 = str(row.get("一级编码", ""))
        code = str(row.get("二级编码", ""))
        if allowed_l1 and l1 != allowed_l1:
            continue
        if code.endswith("-99"):
            continue
        keywords = [item for item in re.split(r"[;,；、|]+", str(row.get("判定关键词", ""))) if item and item not in {"—", "-"}]
        if _contains_any(haystack, keywords):
            excluded = [item for item in re.split(r"[;,；、|]+", str(row.get("排除说明", ""))) if item and item not in {"—", "-"}]
            if _contains_any(haystack, excluded):
                continue
            try:
                priority = int(str(row.get("匹配优先级", "99")))
            except ValueError:
                priority = 99
            candidates.append({
                "category_l1": l1,
                "category_l2": code,
                "category_l1_name": _l1_name(config, l1),
                "category_l2_name": str(row.get("二级类别", "")),
                "priority": priority,
                "basis": str(row.get("依据说明", "")),
                "matched_keywords": [term for term in keywords if term.casefold() in haystack],
            })
    candidates.sort(key=lambda item: (item["priority"], item["category_l2"]))
    if candidates:
        best_priority = candidates[0]["priority"]
        best = [item for item in candidates if item["priority"] == best_priority]
        if len(best) == 1:
            return {**best[0], "source": "dictionary_keyword", "review_status": "待核验", "review_flags": ["AI分类建议", *alias_flags], "matches": candidates}
        return {
            "category_l1": allowed_l1 or None,
            "category_l2": None,
            "category_l1_name": _l1_name(config, allowed_l1) if allowed_l1 else "",
            "category_l2_name": "",
            "source": "dictionary_conflict",
            "basis": "多个二级分类命中同一优先级，需人工选择",
            "matched_keywords": [],
            "review_status": "待核验",
            "review_flags": ["二级分类多重命中且优先级相同", "转人工核验"],
            "matches": candidates,
        }

    if allowed_l1:
        fallback = next((row for row in config["二级分类"] if str(row.get("一级编码")) == allowed_l1 and str(row.get("二级编码", "")).endswith("-99")), None)
        if fallback:
            return {
                "category_l1": allowed_l1,
                "category_l2": str(fallback.get("二级编码")),
                "category_l1_name": _l1_name(config, allowed_l1),
                "category_l2_name": str(fallback.get("二级类别", "")),
                "source": "fallback_category",
                "basis": "未命中判定关键词，使用该门类的兜底类别（-99），需人工确认",
                "matched_keywords": [],
                "review_status": "待核验",
                "review_flags": ["未命中关键词，使用门类兜底类别", *alias_flags],
                "matches": [],
            }
    return {
        "category_l1": None,
        "category_l2": None,
        "category_l1_name": "",
        "category_l2_name": "",
        "source": "unclassified",
        "basis": "未在分类字典中找到可依据的判定关键词",
        "matched_keywords": [],
        "review_status": "待核验",
        "review_flags": ["未找到有效分类，需人工确认"],
        "matches": [],
    }


def field_permissions(category_l1: str | None = None) -> dict[str, dict[str, Any]]:
    return {str(row.get("字段标识")): row for row in field_schema_for(category_l1)["fields"] if row.get("字段标识")}


def validate_category_codes(category_l1: str | None, category_l2: str | None) -> None:
    if not category_l1 and category_l2:
        raise ValueError("已填写二级分类时必须同时填写一级门类")
    if category_l1:
        config = category_config()
        l1_codes = {str(row.get("一级编码")) for row in config["一级门类"]}
        if str(category_l1) not in l1_codes:
            raise ValueError("一级门类不在当前分类字典中")
        if category_l2:
            l2_rows = [row for row in config["二级分类"] if str(row.get("二级编码")) == str(category_l2)]
            if not l2_rows or str(l2_rows[0].get("一级编码")) != str(category_l1):
                raise ValueError("二级分类不属于所选一级门类")


def ai_write_policy(field_name: str, category_l1: str | None = None) -> str:
    row = field_permissions(category_l1).get(field_name, {})
    # The supplied workbook marks region fields as directly writable, but the
    # project rule explicitly keeps administrative codes out of model output.
    # Preserve the workbook while applying this conservative runtime override.
    if field_name == "region_code":
        return "禁止"
    if field_name == "region_name":
        return "仅建议"
    return str(row.get("AI写入权限", "禁止"))


def validate_archive_fields(fields: dict[str, Any], *, category_l1: str | None = None, final: bool = False) -> dict[str, Any]:
    schema = field_schema_for(category_l1)
    errors: list[str] = []
    warnings: list[str] = []
    allowed = {str(row.get("字段标识")): row for row in schema["fields"] if row.get("字段标识")}
    for field_name, value in fields.items():
        if str(field_name).startswith("_"):
            continue
        row = allowed.get(field_name)
        if row is None:
            errors.append(f"字段 {field_name} 不在当前配置中")
            continue
        policy = str(row.get("AI写入权限", ""))
        if policy == "禁止":
            # System-maintained fields are accepted in a manual form but not
            # through the AI extraction endpoint; the service enforces that
            # distinction separately.
            pass
        value_type = str(row.get("数据类型", "文本"))
        if value in (None, ""):
            if str(row.get("是否必填", "")) == "是" and final:
                errors.append(f"必填字段 {field_name} 为空")
            continue
        if "布尔" in value_type and not isinstance(value, bool):
            errors.append(f"字段 {field_name} 必须为布尔值")
        if "列表" in value_type and not isinstance(value, list):
            errors.append(f"字段 {field_name} 必须为列表")
        check_rule = str(row.get("校验规则", ""))
        if check_rule.startswith("^"):
            if not re.match(check_rule, str(value)):
                errors.append(f"字段 {field_name} 不符合校验规则")
    if category_l1:
        configured_special = {str(row.get("字段标识")) for row in schema["specialized"]}
        for field_name, value in fields.items():
            if field_name not in configured_special and field_name.startswith(tuple(["lit_", "music_", "dance_", "opera_", "quyi_", "sports_", "fine_", "craft_", "medicine_", "custom_"])) and value not in (None, "", []):
                warnings.append(f"字段 {field_name} 不属于当前门类，已从当前正式字段范围排除")
    return {"valid": not errors, "errors": errors, "warnings": warnings, "field_count": len(fields)}


def classification_basis(classification: dict[str, Any]) -> dict[str, Any]:
    """Build an auditable explanation for a dictionary-based recommendation."""

    labels = {
        "official_case_mapping": "按分类字典的案例映射确定",
        "dictionary_keyword": "分类字典关键词命中",
        "dictionary_conflict": "分类字典多重命中，需人工选择",
        "fallback_category": "未命中关键词，使用门类兜底类别",
        "unclassified": "未在字典中找到依据，需人工分类",
    }
    source = str(classification.get("source", ""))
    alternatives = [
        {
            "category_l1": item.get("category_l1"),
            "category_l1_name": item.get("category_l1_name"),
            "category_l2": item.get("category_l2"),
            "category_l2_name": item.get("category_l2_name"),
            "priority": item.get("priority"),
            "basis": item.get("basis", ""),
            "matched_keywords": item.get("matched_keywords", []),
        }
        for item in (classification.get("matches") or [])
    ]
    return {
        "source": source,
        "label": labels.get(source, "分类字典建议"),
        "category_l1": classification.get("category_l1"),
        "category_l1_name": classification.get("category_l1_name", ""),
        "category_l2": classification.get("category_l2"),
        "category_l2_name": classification.get("category_l2_name", ""),
        "basis": classification.get("basis", ""),
        "matched_keywords": classification.get("matched_keywords", []),
        "review_flags": [flag for flag in (classification.get("review_flags") or []) if flag],
        "alternatives": alternatives[:5],
        "needs_manual_review": source in {"dictionary_conflict", "fallback_category", "unclassified"},
    }


def filter_ai_output(values: dict[str, Any], *, category_l1: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    accepted: dict[str, Any] = {}
    candidates: list[dict[str, Any]] = []
    policies = field_permissions(category_l1)
    for field_name, value in values.items():
        row = policies.get(field_name)
        if row is None or value in (None, "", []):
            continue
        policy = ai_write_policy(field_name, category_l1)
        if policy == "直接写入":
            accepted[field_name] = value
        elif policy == "仅建议":
            candidates.append({"field_name": field_name, "candidate_value": value, "reason": "字段配置要求仅进入候选值队列"})
    return accepted, candidates
