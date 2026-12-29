"""Parsers for future per-document case literature and case indexes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.knowledge.service import _value, parse_tables


REQUIRED_LITERATURE_FIELDS = ("项目ID", "来源ID", "文献名称", "使用权限", "云端使用许可", "第三方模型处理许可", "核验状态")


def parse_literature_document(path: Path) -> list[dict[str, Any]]:
    """Return one structured row per ``### SOURCE-E01`` evidence block."""

    text = path.read_text(encoding="utf-8")
    tables = parse_tables(path)
    metadata: dict[str, str] = {}
    if tables:
        first = tables[0]
        if "字段" in first and "内容" in first:
            metadata = {str(row.get("字段", "")).strip(): str(row.get("内容", "")).strip() for row in tables}
    if not metadata:
        metadata = _metadata_from_lines(text)
    metadata = _normalize_document_metadata(metadata, path, text)
    missing = [field for field in REQUIRED_LITERATURE_FIELDS if not metadata.get(field)]
    if missing:
        raise ValueError(f"文献缺少必要元数据：{', '.join(missing)}")
    abstract = _section_body(text, "二、文献摘要")
    usage_notes = _section_body(text, "四、使用限制与核验说明")

    headings = list(re.finditer(r"^###\s+([^\n]+)$", text, flags=re.MULTILINE))
    entries: list[dict[str, Any]] = []
    for index, heading in enumerate(headings):
        heading_text = heading.group(1).strip()
        match = re.match(r"\[来源ID\]-E(\d+)\s*[｜|:-]\s*(.+)$", heading_text)
        if match:
            evidence_id, title = f"{metadata['来源ID']}-E{match.group(1)}", match.group(2).strip()
        else:
            match = re.match(r"([A-Za-z0-9][A-Za-z0-9_-]*)-E(\d+)\s*[｜|:-]\s*(.+)$", heading_text)
            if match:
                evidence_id, title = f"{match.group(1)}-E{match.group(2)}", match.group(3).strip()
            else:
                continue
        body = text[heading.end() : headings[index + 1].start() if index + 1 < len(headings) else len(text)].strip()
        fields = _bullet_fields(body)
        knowledge = _labeled_value(body, "知识内容")
        quote = _labeled_value(body, "原文摘录")
        if not knowledge:
            raise ValueError(f"文献证据 {evidence_id} 缺少知识内容")
        entry_permission = _normalized_permission(fields.get("使用权限") or metadata["使用权限"])
        entry_verification = _normalized_verification(fields.get("核验状态") or metadata["核验状态"])
        cloud_license = fields.get("云端使用许可") or metadata["云端使用许可"]
        model_license = fields.get("第三方模型处理许可") or metadata["第三方模型处理许可"]
        entries.append(
            {
                "original_id": evidence_id,
                "title": title,
                "content": knowledge,
                "permission": entry_permission,
                "verification": entry_verification,
                "enabled": _publishable(entry_permission, entry_verification, cloud_license, model_license),
                "structured": {
                    "document": metadata,
                    "abstract": abstract,
                    "usage_notes": usage_notes,
                    "evidence": fields,
                    "original_excerpt": quote,
                    "content_nature": fields.get("内容性质", "文献归纳"),
                    "source_location": fields.get("原文位置", ""),
                },
                "case_id": metadata.get("项目ID", ""),
                "source_id": metadata.get("来源ID", ""),
                "source_location": fields.get("原文位置", "") or f"{path.name}#{evidence_id}",
            }
        )
    if not entries:
        raise ValueError(f"文献未找到符合 SOURCE-E01 格式的三级证据标题：{path.name}")
    return entries


def parse_interview_document(path: Path) -> list[dict[str, Any]]:
    """Parse a de-identified interview as structured dialogue/观点 entries."""

    text = path.read_text(encoding="utf-8")
    table_blocks = _markdown_table_blocks(text)
    tables = [row for block in table_blocks for row in block]
    metadata: dict[str, str] = {}
    if table_blocks:
        first = table_blocks[0][0]
        if "字段" in first and "内容" in first:
            metadata = {str(row.get("字段", "")).strip(): str(row.get("内容", "")).strip() for row in table_blocks[0]}
    if not metadata:
        metadata = _metadata_from_lines(text)
    metadata = _normalize_document_metadata(metadata, path, text)
    missing = [field for field in ("项目ID", "来源ID", "文献名称", "使用权限", "云端使用许可", "第三方模型处理许可", "核验状态") if not metadata.get(field)]
    if missing:
        raise ValueError(f"访谈缺少必要元数据：{', '.join(missing)}")

    abstract = _section_body(text, "二、文献摘要") or _section_body(text, "二、访谈正文")
    usage_notes = _section_body(text, "四、使用限制与核验说明") or _section_body(text, "四、权限与核验说明")
    rows: list[dict[str, Any]] = []
    for block in table_blocks[1:]:
        for table in block:
            id_value = _value(table, "对话编号", "编号", "观点ID")
            if not id_value:
                continue
            role = _value(table, "说话人角色", "角色")
            title = f"{metadata['文献名称']}｜{id_value}" + (f" {role}" if role else "")
            content = "；".join(f"{key}：{value}" for key, value in table.items() if not str(key).startswith("_") and str(value).strip())
            rows.append(
                {
                    "original_id": f"{metadata['来源ID']}-{id_value}",
                    "title": title,
                    "content": content,
                    "permission": _normalized_permission(metadata["使用权限"]),
                    "verification": _normalized_verification(metadata["核验状态"]),
                    "enabled": _publishable(metadata["使用权限"], metadata["核验状态"], metadata["云端使用许可"], metadata["第三方模型处理许可"]),
                    "structured": {"document": metadata, "abstract": abstract, "usage_notes": usage_notes, "dialogue": table},
                    "case_id": metadata["项目ID"],
                    "source_id": metadata["来源ID"],
                    "source_location": _value(table, "时间戳", "时间戳/段落", "对应对话编号/位置") or f"{path.name}#{id_value}",
                }
            )
    if not rows:
        summary = abstract or text
        rows.append(
            {
                "original_id": metadata["来源ID"],
                "title": metadata["文献名称"],
                "content": summary,
                "permission": _normalized_permission(metadata["使用权限"]),
                "verification": _normalized_verification(metadata["核验状态"]),
                "enabled": _publishable(metadata["使用权限"], metadata["核验状态"], metadata["云端使用许可"], metadata["第三方模型处理许可"]),
                "structured": {"document": metadata, "abstract": abstract, "usage_notes": usage_notes},
                "case_id": metadata["项目ID"],
                "source_id": metadata["来源ID"],
                "source_location": path.name,
            }
        )
    return rows


def _publishable(permission: str, verification: str, cloud_license: str, model_license: str) -> bool:
    allowed = ("公开", "已授权", "已获准", "允许", "published", "是", "可")
    verified = ("已核验", "通过", "PASSED")
    return any(token in permission for token in allowed) and _strict_verified(verification) and any(token in cloud_license for token in allowed) and any(token in model_license for token in allowed)


def _strict_verified(value: str) -> bool:
    value = str(value or "")
    return any(token in value for token in ("已核验", "通过", "PASSED")) and "部分" not in value and "待" not in value


def _normalized_permission(value: str) -> str:
    value = str(value or "").strip()
    return "published" if any(token in value for token in ("公开", "已授权", "已获准", "允许", "是", "可")) and "待确认" not in value else value


def _normalized_verification(value: str) -> str:
    value = str(value or "").strip()
    return "PASSED" if _strict_verified(value) else value


def parse_source_index(path: Path) -> list[dict[str, Any]]:
    rows = parse_tables(path)
    if rows and "资料类型" not in rows[0] and "来源类型" not in rows[0]:
        raise ValueError("来源索引缺少必要字段：资料类型/来源类型")
    required = ("来源ID", "核验状态")
    return _index_rows(rows, required, "来源ID")


def parse_material_registry(path: Path) -> list[dict[str, Any]]:
    rows = parse_tables(path)
    required = ("资料ID", "项目ID", "来源ID", "资料名称", "接入状态")
    return _index_rows(rows, required, "资料ID")


def _index_rows(rows: list[dict[str, Any]], required: tuple[str, ...], identifier: str) -> list[dict[str, Any]]:
    if not rows:
        return []
    missing_headers = [field for field in required if field not in rows[0]]
    if missing_headers:
        raise ValueError(f"索引缺少必要字段：{', '.join(missing_headers)}")
    seen: set[str] = set()
    result = []
    for row in rows:
        original_id = _value(row, identifier)
        if not original_id:
            raise ValueError(f"索引存在空的 {identifier}")
        if original_id in seen:
            raise ValueError(f"索引存在重复 {identifier}：{original_id}")
        seen.add(original_id)
        result.append(
            {
                "original_id": original_id,
                "title": _value(row, "资料名称", "文献名称", "来源名称"),
                "content": "；".join(f"{key}：{value}" for key, value in row.items() if not str(key).startswith("_") and str(value).strip()),
                "permission": _value(row, "使用权限", "云端使用许可", "公开展示许可") or "待授权",
                "verification": _value(row, "核验状态"),
                "enabled": False,
                "structured": row,
                "case_id": _value(row, "项目ID"),
                "source_id": _value(row, "来源ID") or (original_id if identifier == "来源ID" else ""),
                "material_id": original_id if identifier == "资料ID" else "",
                "source_location": _value(row, "页码/位置", "知识文档相对路径"),
            }
        )
    return result


def _metadata_from_lines(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^\s*[-*]\s*([^：:]+)[：:](.*)$", line)
        if match:
            result[match.group(1).strip()] = match.group(2).strip()
    return result


def _markdown_table_blocks(text: str) -> list[list[dict[str, str]]]:
    """Parse separate pipe-table blocks, preserving metadata and dialogue tables."""

    lines = text.splitlines()
    blocks: list[list[dict[str, str]]] = []
    current: list[str] = []

    def flush() -> None:
        nonlocal current
        if len(current) < 2:
            current = []
            return
        header = [item.strip() for item in current[0].strip().strip("|").split("|")]
        separator = [item.strip() for item in current[1].strip().strip("|").split("|")]
        if not header or len(separator) != len(header) or not all(set(item) <= {"-", ":", " "} for item in separator):
            current = []
            return
        rows: list[dict[str, str]] = []
        for line in current[2:]:
            values = [item.strip() for item in line.strip().strip("|").split("|")]
            if len(values) != len(header):
                continue
            rows.append({header[index]: values[index] for index in range(len(header)) if header[index]})
        if rows:
            blocks.append(rows)
        current = []

    for line in lines + [""]:
        if line.strip().startswith("|") and line.strip().endswith("|"):
            current.append(line)
        else:
            flush()
    return blocks


def _normalize_document_metadata(metadata: dict[str, str], path: Path, text: str) -> dict[str, str]:
    """Fill stable IDs/titles for interviews and documents using placeholders."""

    normalized = {str(key).strip(): str(value or "").strip() for key, value in metadata.items()}
    project = normalized.get("项目ID", "")
    project_match = re.search(r"TP\d{2}", project)
    if project_match:
        normalized["项目ID"] = project_match.group(0)

    raw_source = normalized.get("来源ID", "")
    candidates = [raw_source, normalized.get("访谈ID", ""), normalized.get("原始资料ID/来源ID", ""), normalized.get("原始资料ID", ""), normalized.get("资料ID", ""), normalized.get("原始文件名称", ""), path.name]
    source = ""
    for candidate in candidates:
        candidate = str(candidate or "").strip()
        if not candidate or any(token in candidate for token in ("待主索引", "待核对", "待确认", "正式来源ID已核对", "来源ID已核对")):
            continue
        pieces = re.split(r"[／/、,，；;\s]+", candidate)
        for piece in pieces:
            match = re.search(r"(TP\d{2}(?:-[A-Za-z0-9]+)+|WX[-‑]\d+|TP\d{2}[-‑]F\d+)", piece)
            if match:
                source = match.group(1).replace("‑", "-")
                break
        if source:
            break
    if not source:
        match = re.search(r"(TP\d{2}(?:-[A-Za-z0-9]+)+)", path.name)
        source = match.group(1) if match else raw_source
    normalized["来源ID"] = source

    if not normalized.get("文献名称"):
        heading = re.search(r"^#\s+(.+)$", text, flags=re.MULTILINE)
        normalized["文献名称"] = heading.group(1).strip() if heading else path.stem
    return normalized


def _labeled_value(body: str, label: str) -> str:
    """Extract bold or list-style inline labels such as ``- 知识内容：...``."""

    pattern = re.compile(
        rf"(?ms)^\s*(?:[-*]\s*)?(?:\*\*)?{re.escape(label)}(?:\*\*)?\s*[:：]\s*(.*?)(?=^\s*(?:[-*]\s*)?(?:\*\*)?(?:原文摘录|原文位置|核验状态|知识类别|内容性质)\s*[:：]|^\s*#{1,3}\s|\Z)"
    )
    match = pattern.search(body)
    return match.group(1).strip() if match else ""


def _section_body(text: str, title: str) -> str:
    match = re.search(rf"^##\s+{re.escape(title)}\s*$", text, flags=re.MULTILINE)
    if not match:
        return ""
    remainder = text[match.end() :]
    next_heading = re.search(r"^##\s+", remainder, flags=re.MULTILINE)
    if next_heading:
        remainder = remainder[: next_heading.start()]
    return remainder.strip()


def _bullet_fields(body: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in body.splitlines():
        match = re.match(r"^\s*[-*]\s*([^：:]+)[：:](.*)$", line)
        if match:
            result[match.group(1).strip()] = match.group(2).strip()
    return result


def _between(body: str, start_marker: str, end_markers: tuple[str, ...]) -> str:
    start = body.find(start_marker)
    if start < 0:
        return ""
    value = body[start + len(start_marker) :]
    stops = [value.find(marker) for marker in end_markers if value.find(marker) >= 0]
    if stops:
        value = value[: min(stops)]
    return value.strip().lstrip(":：").strip()
