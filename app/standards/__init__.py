"""标准体系加载层：把规范文件变成运行时可注入、可溯源的约束。

设计见 docs/标准体系改造方案.md（C1—C4）。
本包只负责"注册—解析—加载"，业务模块不重复实现规则。
"""

from app.standards.registry import get_standard, list_standards, resolve
from app.standards.loader import digest_for, snapshot

__all__ = ["get_standard", "list_standards", "resolve", "digest_for", "snapshot"]
