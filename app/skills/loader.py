"""Skill 内容按需加载。

加载层只读取受信任包目录内的文件，并按字符预算截断；截断时必须显式标注，
避免模型误以为拿到了完整规范。
"""

from __future__ import annotations

from app.core.config import settings
from app.core.db_models import SkillVersion
from app.skills.errors import ManifestInvalid
from app.skills.registry import package_dir


def _truncate(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + f"\n\n【已截断：原文 {len(text)} 字符，本次只加载前 {limit} 字符】"


def load_instructions(record: SkillVersion, *, budget: int | None = None) -> str:
    """加载 SKILL.md 正文。"""

    path = package_dir(record) / "SKILL.md"
    if not path.is_file():
        return ""
    return _truncate(path.read_text(encoding="utf-8"), budget if budget is not None else settings.skill_loader_char_budget)


def load_reference(record: SkillVersion, relative_name: str, *, budget: int | None = None) -> str:
    """加载 references 下的单个文件，拒绝目录遍历与越界路径。"""

    raw = relative_name.replace("\\", "/")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ManifestInvalid(f"非法的参考文件路径：{relative_name}")

    base = package_dir(record).resolve()
    target = base.joinpath("references", *parts).resolve()
    if target != base and base not in target.parents:
        raise ManifestInvalid(f"参考文件越出 Skill 包目录：{relative_name}")
    if not target.is_file():
        return ""
    return _truncate(
        target.read_text(encoding="utf-8"),
        budget if budget is not None else settings.skill_loader_char_budget,
    )


def load_context(record: SkillVersion, names: list[str], *, budget: int | None = None) -> dict[str, str]:
    """按 manifest.required_context 批量加载参考文件。"""

    remaining = budget if budget is not None else settings.skill_loader_char_budget
    loaded: dict[str, str] = {}
    for name in names:
        if remaining <= 0:
            loaded[name] = ""
            continue
        text = load_reference(record, name, budget=remaining)
        loaded[name] = text
        remaining -= len(text)
    return loaded
