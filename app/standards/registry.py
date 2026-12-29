"""标准注册表读取与任务解析（改造方案 C2）。

唯一事实源：resources/knowledge/standards/registry.json。
任何异常（注册表缺失、JSON 损坏、条目缺字段）都降级为空结果并记录 warning，
不抛异常——避免一个坏文件拖垮全站。
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from app.core.config import settings
from app.standards.models import StandardDoc

logger = logging.getLogger(__name__)

# 只有这两种状态的规范允许进入提示词；草案/废止一律不加载
ACTIVE_STATUS = {"试行", "生效"}

_REQUIRED_FIELDS = ("standard_id", "title", "version", "status", "path")


def _registry_path() -> Path:
    return settings.resources_path / "knowledge" / "standards" / "registry.json"


def _file_checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def load_registry() -> dict:
    """读取注册表原文；缺失或损坏时返回空结构并告警。"""
    path = _registry_path()
    if not path.exists():
        logger.warning("标准注册表不存在：%s（标准体系降级为空）", path)
        return {"registry_version": "", "standards": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("标准注册表读取失败：%s（%s）", path, exc)
        return {"registry_version": "", "standards": []}
    if not isinstance(data.get("standards"), list):
        logger.warning("标准注册表格式错误：standards 字段缺失或不是列表")
        return {"registry_version": "", "standards": []}
    return data


def _build_doc(entry: dict) -> StandardDoc | None:
    if not isinstance(entry, dict) or any(not entry.get(key) for key in _REQUIRED_FIELDS):
        logger.warning("标准条目缺必填字段，已跳过：%r", {k: entry.get(k) for k in _REQUIRED_FIELDS} if isinstance(entry, dict) else entry)
        return None
    file_path = settings.resources_path / entry["path"]
    exists = file_path.is_file()
    if not exists:
        logger.warning("标准文件缺失：%s（条目 %s 保留登记但不可加载）", file_path, entry.get("standard_id"))
    checksum = ""
    if exists:
        try:
            checksum = _file_checksum(file_path)
        except OSError as exc:
            logger.warning("标准文件读取失败：%s（%s）", file_path, exc)
            exists = False
    return StandardDoc(
        standard_id=str(entry["standard_id"]),
        title=str(entry["title"]),
        version=str(entry["version"]),
        status=str(entry["status"]),
        path=str(entry["path"]),
        applies_to=[str(item) for item in entry.get("applies_to") or []],
        load_mode=str(entry.get("load_mode") or "digest"),
        budget_chars=int(entry.get("budget_chars") or 0),
        checks=[str(item) for item in entry.get("checks") or []],
        effective_from=str(entry.get("effective_from") or ""),
        checksum=checksum,
        file_exists=exists,
    )


def list_standards(*, active_only: bool = False) -> list[StandardDoc]:
    """全部已登记标准（默认含非生效状态，供管理界面展示）。"""
    docs: list[StandardDoc] = []
    for entry in load_registry()["standards"]:
        doc = _build_doc(entry)
        if doc is None:
            continue
        if active_only and doc.status not in ACTIVE_STATUS:
            continue
        docs.append(doc)
    docs.sort(key=lambda doc: doc.standard_id)
    return docs


def get_standard(standard_id: str) -> StandardDoc | None:
    for doc in list_standards():
        if doc.standard_id == standard_id:
            return doc
    return None


def resolve(task: str) -> list[StandardDoc]:
    """按任务类型解析适用标准：状态须为试行/生效、文件存在、load_mode 非 none。"""
    matched = [
        doc
        for doc in list_standards(active_only=True)
        if task in doc.applies_to and doc.file_exists and doc.load_mode in {"digest", "full"}
    ]
    matched.sort(key=lambda doc: doc.standard_id)
    return matched
