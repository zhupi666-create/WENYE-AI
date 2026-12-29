"""契约基类与公共字段。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

CONTRACT_VERSION = "v1"


class ContractModel(BaseModel):
    """所有契约的公共行为：禁止未知字段，便于早期发现字段漂移。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    contract_version: str = CONTRACT_VERSION


class InputContract(ContractModel):
    """Skill 输入契约的基类。"""

    project_id: str = Field(min_length=1)
    research_question: str = Field(min_length=1)


class OutputContract(ContractModel):
    """Skill 输出契约的基类。

    ``skill_id`` / ``skill_version`` 由执行器回填，模型输出可以留空，用于事后
    核对“这份结果究竟由哪一版 Skill 产生”。
    """

    skill_id: str = ""
    skill_version: str = ""
    review_status: str = "PENDING"
    limitations: list[str] = Field(default_factory=list)
    notes: dict[str, Any] = Field(default_factory=dict)


class EvidenceRef(ContractModel):
    """输出中引用证据的最小结构。

    时间字段用于媒体资料，文档资料可只给 locator 与 quote。
    """

    source_version_id: str = Field(min_length=1)
    segment_id: str | None = None
    quote: str = ""
    content_hash: str = ""
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)
    locator: dict[str, Any] = Field(default_factory=dict)


class VerificationItem(ContractModel):
    """单条核验结论。"""

    check: str
    status: str = "PASS"
    detail: str = ""
    checked_at: datetime | None = None
