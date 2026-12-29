"""Skill manifest 模型与强校验。

manifest 是 Skill 的“执行合同”：声明输入输出契约、可用工具、可访问域名与
路径、资源上限。这里做的是**登记期**校验，工具调用期的二次校验由
``tool_broker`` 完成，两者不可互相替代。
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.skills.errors import ManifestInvalid
from app.skills.tool_broker import TOOL_CATALOG

SKILL_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?$")

MANIFEST_STATUSES = ("draft", "active", "deprecated")
MEMORY_CLASSES = ("small", "medium", "large")

# 一个 Skill 版本可以承载多项能力（例如混合方法既有「研究设计」又有「实证整合」），
# 每项能力对应一组输入/输出契约。任务名由调用方显式指定，默认走主契约。
DEFAULT_CONTRACT_TASK = "primary"


class SkillContract(BaseModel):
    """一项能力对应的契约对。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    task: str = Field(min_length=1, max_length=60)
    input_contract: str = Field(min_length=1, max_length=120)
    output_contract: str = Field(min_length=1, max_length=120)


class SkillManifest(BaseModel):
    """单个 Skill 版本的 manifest。未知字段直接拒绝，避免悄悄放宽权限。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    skill_id: str
    version: str
    description: str = Field(min_length=1, max_length=2000)
    methodology: str = Field(default="", max_length=200)
    status: Literal["draft", "active", "deprecated"] = "draft"

    # 来源与许可：改编第三方内容时必须可追溯。
    source_url: str = ""
    source_commit: str = ""
    license: str = ""
    attribution: str = ""

    # 契约：指向 app/skills/schemas 中注册的契约名。
    input_contract: str
    output_contract: str
    # 可选：同一版本承载多项能力时的契约清单。主契约（input/output_contract）
    # 必须与清单中的 DEFAULT_CONTRACT_TASK 一致，避免出现两套互相矛盾的说法。
    contracts: list[SkillContract] = Field(default_factory=list)
    required_context: list[str] = Field(default_factory=list)

    # 权限
    allowed_tools: list[str] = Field(default_factory=list)
    allowed_domains: list[str] = Field(default_factory=list)
    allowed_paths: list[str] = Field(default_factory=list)
    requires_source_consent: bool = True
    allow_network: bool = False

    # 资源
    timeout_seconds: int = Field(default=120, ge=1, le=3600)
    max_input_chars: int = Field(default=20000, ge=1)
    max_output_tokens: int = Field(default=4096, ge=1)
    memory_class: Literal["small", "medium", "large"] = "small"

    # 依赖只用于部署前检查，运行时不得自动安装。
    python_packages: list[str] = Field(default_factory=list)
    system_binaries: list[str] = Field(default_factory=list)

    @field_validator("skill_id")
    @classmethod
    def _check_skill_id(cls, value: str) -> str:
        if not SKILL_ID_PATTERN.match(value):
            raise ValueError("skill_id 必须为小写字母、数字和连字符，且以字母开头")
        return value

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        if not VERSION_PATTERN.match(value):
            raise ValueError("version 必须形如 1.0.0，允许 -draft 之类后缀")
        return value

    @field_validator("allowed_domains")
    @classmethod
    def _check_domains(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in values:
            host = item.strip().lower()
            if not host:
                continue
            if "://" in host or "/" in host or "*" in host:
                raise ValueError(f"allowed_domains 只接受主机名，不接受协议、路径或通配符：{item}")
            cleaned.append(host)
        return cleaned

    @field_validator("allowed_paths")
    @classmethod
    def _check_paths(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in values:
            raw = item.strip().replace("\\", "/")
            if not raw:
                continue
            if raw.startswith("/") or re.match(r"^[a-zA-Z]:", raw) or ".." in raw.split("/"):
                raise ValueError(f"allowed_paths 只接受受控相对路径，禁止绝对路径和 ..：{item}")
            cleaned.append(raw)
        return cleaned

    @model_validator(mode="after")
    def _check_consistency(self) -> "SkillManifest":
        unknown = [name for name in self.allowed_tools if name not in TOOL_CATALOG]
        if unknown:
            raise ValueError(f"manifest 声明了工具目录之外的工具有：{', '.join(sorted(unknown))}")

        if self.allowed_domains and not self.allow_network:
            raise ValueError("声明 allowed_domains 时必须同时设置 allow_network=true")

        if not self.allow_network:
            egress_tools = [
                name
                for name in self.allowed_tools
                if TOOL_CATALOG[name].egress in ("cloud", "llm")
            ]
            if egress_tools:
                raise ValueError(
                    "申请外部服务工具但未开启 allow_network：" + ", ".join(sorted(egress_tools))
                )

        tasks = [item.task for item in self.contracts]
        duplicated = sorted({name for name in tasks if tasks.count(name) > 1})
        if duplicated:
            raise ValueError(f"contracts 里同一能力被声明了多次：{', '.join(duplicated)}")
        if DEFAULT_CONTRACT_TASK in tasks:
            raise ValueError(
                "contracts 不要重复声明 primary：主契约由 input_contract / output_contract 给出"
            )
        return self

    @property
    def contract_tasks(self) -> list[str]:
        """本版本可承载的全部能力名，primary 恒排在最前。"""

        return [DEFAULT_CONTRACT_TASK] + [item.task for item in self.contracts]

    def contract_for(self, task: str | None = None) -> SkillContract:
        """按能力名取契约对；未指定则取主契约。"""

        name = (task or DEFAULT_CONTRACT_TASK).strip() or DEFAULT_CONTRACT_TASK
        if name == DEFAULT_CONTRACT_TASK:
            return SkillContract(
                task=DEFAULT_CONTRACT_TASK,
                input_contract=self.input_contract,
                output_contract=self.output_contract,
            )
        for item in self.contracts:
            if item.task == name:
                return item
        raise ManifestInvalid(
            f"Skill {self.skill_id}@{self.version} 未声明能力「{name}」，可用能力："
            + "、".join(self.contract_tasks)
        )

    @property
    def tool_specs(self) -> list[Any]:
        return [TOOL_CATALOG[name] for name in self.allowed_tools]

    def requires_egress(self, egress: str) -> bool:
        return any(TOOL_CATALOG[name].egress == egress for name in self.allowed_tools)


def parse_manifest(raw: dict[str, Any]) -> SkillManifest:
    """把 manifest 字典转成模型；校验失败统一抛 ``ManifestInvalid``。"""

    try:
        return SkillManifest.model_validate(raw)
    except Exception as exc:  # pydantic.ValidationError 及自定义 ValueError
        raise ManifestInvalid(f"manifest 校验失败：{exc}") from exc
