"""Skill 运行底座的确定性错误码。

所有失败都必须落入固定错误码，便于管理后台定位和统计；不允许用自由文本
代替错误分类，也不允许把权限失败吞掉后继续执行。
"""

from __future__ import annotations

from typing import Any


class SkillError(Exception):
    """Skill 相关错误的基类。

    ``code`` 是写入 ``SkillRun.error_code`` 的稳定标识；``message`` 可以直接
    展示给研究者，但不得包含密钥、完整访谈原文等敏感内容。
    """

    code = "SKILL_ERROR"
    http_status = 400

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        return {"error_code": self.code, "message": self.message, "details": self.details}


class SkillDisabled(SkillError):
    """功能开关关闭，或该 Skill 没有处于启用状态的版本。"""

    code = "SKILL_NOT_ENABLED"
    http_status = 409


class ManifestInvalid(SkillError):
    """manifest.json 不合法，不允许登记或启用。"""

    code = "MANIFEST_INVALID"
    http_status = 422


class InvalidInput(SkillError):
    """输入不符合契约（缺字段、类型错误、超长）。"""

    code = "INVALID_INPUT"
    http_status = 422


class SchemaInvalid(SkillError):
    """输出不符合结构化契约。"""

    code = "SCHEMA_INVALID"
    http_status = 422


class EvidenceInvalid(SkillError):
    """引文无法定位、哈希不一致或时间戳越界。"""

    code = "EVIDENCE_INVALID"
    http_status = 422


class PermissionDenied(SkillError):
    """用户、项目或角色不允许执行该操作。"""

    code = "PERMISSION_DENIED"
    http_status = 403


class ToolNotAllowed(SkillError):
    """Skill 申请了工具目录之外或自身白名单之外的工具。"""

    code = "TOOL_NOT_ALLOWED"
    http_status = 403


class DomainNotAllowed(SkillError):
    """工具参数中的网络目标不在批准域名内。"""

    code = "DOMAIN_NOT_ALLOWED"
    http_status = 403


class PathNotAllowed(SkillError):
    """工具参数中的文件路径越出受控目录，或含目录遍历。"""

    code = "PATH_NOT_ALLOWED"
    http_status = 403


class SourceConsentRequired(SkillError):
    """资料未记录有效授权，禁止参与该处理。"""

    code = "SOURCE_CONSENT_REQUIRED"
    http_status = 403


class CloudNotAllowed(SkillError):
    """资料未授权出域到云服务，或全局外部调用开关关闭。"""

    code = "CLOUD_NOT_ALLOWED"
    http_status = 403


class LlmNotAllowed(SkillError):
    """资料未授权用于大模型处理。"""

    code = "LLM_NOT_ALLOWED"
    http_status = 403


class ProviderFailed(SkillError):
    """外部服务失败或结果不可解析。"""

    code = "PROVIDER_FAILED"
    http_status = 502


class BudgetExceeded(SkillError):
    """超出预算或额度。"""

    code = "BUDGET_EXCEEDED"
    http_status = 429


class SkillCancelled(SkillError):
    """用户取消。"""

    code = "CANCELLED"
    http_status = 409
