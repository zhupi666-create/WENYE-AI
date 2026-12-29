"""标准加载器：摘要拼接、预算裁剪、快照生成（改造方案 C3）。

注入规则：
- digest 模式：只取规范文件中"## 第〇章 加载摘要"一节，截断至该标准的 budget_chars；
- full 模式：整篇注入，截断至 budget_chars；
- 总预算默认 2400 字符，按 standard_id 顺序累加，超出即停并追加提示；
- 任一文件读取失败即跳过该份并告警，不影响其余标准。
"""

from __future__ import annotations

import logging
import re

from app.core.config import settings
from app.standards import registry
from app.standards.models import StandardDoc

logger = logging.getLogger(__name__)

_DIGEST_HEADING = re.compile(r"^##\s*第[〇0零]章\s*加载摘要.*?$", re.MULTILINE)

DEFAULT_TOTAL_BUDGET = 2400


def _extract_digest(text: str) -> str:
    """提取"第〇章 加载摘要"一节正文；找不到时返回空串。"""
    match = _DIGEST_HEADING.search(text)
    if not match:
        return ""
    rest = text[match.end():]
    next_heading = re.search(r"^##\s", rest, re.MULTILINE)
    body = rest[: next_heading.start()] if next_heading else rest
    return body.strip().strip("-").strip()


def _load_text(doc: StandardDoc) -> str:
    """按 load_mode 取一份标准的可注入文本，长度不超过其 budget_chars。"""
    file_path = settings.resources_path / doc.path
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("标准文件读取失败：%s（%s）", file_path, exc)
        return ""
    content = text if doc.load_mode == "full" else _extract_digest(text)
    if not content:
        logger.warning("标准 %s 未取到可注入内容（load_mode=%s）", doc.standard_id, doc.load_mode)
        return ""
    if doc.budget_chars > 0 and len(content) > doc.budget_chars:
        content = content[: doc.budget_chars].rstrip() + "……"
    return content


def digest_for(task: str, *, budget: int = DEFAULT_TOTAL_BUDGET) -> str:
    """为指定任务拼接适用标准的注入文本；无适用标准或全部失败时返回空串。"""
    docs = registry.resolve(task)
    if not docs:
        return ""
    header = f"【本次任务适用规范：{', '.join(f'{doc.standard_id} v{doc.version}' for doc in docs)}】"
    parts: list[str] = []
    used = len(header)
    truncated = False
    for doc in docs:
        content = _load_text(doc)
        if not content:
            continue
        block = f"〔{doc.standard_id} v{doc.version} {doc.title}〕\n{content}"
        if used + len(block) > budget:
            truncated = True
            break
        parts.append(block)
        used += len(block)
    if not parts:
        return ""
    suffix = "\n（其余适用规范未加载，完整清单见 GET /api/v1/standards）" if truncated else ""
    return header + "\n\n" + "\n\n".join(parts) + suffix


def snapshot(task: str) -> list[dict]:
    """本次任务实际适用的标准快照，用于落库与前端展示。"""
    return [
        {"standard_id": doc.standard_id, "version": doc.version, "checksum": doc.checksum}
        for doc in registry.resolve(task)
    ]
