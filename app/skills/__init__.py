"""Skill 运行底座（阶段一）。

对外只暴露少量稳定入口；内部实现分布在 manifest / registry / loader /
tool_broker / executor / validators 各模块。
"""

from app.skills.errors import SkillError
from app.skills.executor import record_external_call, redact, run_skill
from app.skills.registry import (
    enabled_version,
    list_versions,
    manifest_for,
    register_package,
    set_status,
    sync_registry,
)

__all__ = [
    "SkillError",
    "run_skill",
    "record_external_call",
    "redact",
    "enabled_version",
    "list_versions",
    "manifest_for",
    "register_package",
    "set_status",
    "sync_registry",
]
