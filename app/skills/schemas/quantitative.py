"""定量分析契约：分析计划、诊断、数值与复现信息。

数值一律来自受控统计执行器的 ``StatResult``；契约只负责结构与边界，
不允许模型自填统计量。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.skills.schemas.base import ContractModel, InputContract, OutputContract


class QuantitativeInput(InputContract):
    dataset_version_id: str = Field(min_length=1)
    variable_roles: dict[str, str] = Field(default_factory=dict)
    analysis_unit: str = ""
    estimand: str = ""
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)
    planned_methods: list[str] = Field(default_factory=list)
    enable_efa: bool = False


class NumericResult(ContractModel):
    """单个统计量的数值与来源。"""

    name: str = Field(min_length=1)
    value: float
    stat_result_id: str = ""
    df: float | None = None
    p_value: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    effect_size: float | None = None
    effect_size_type: str = ""


class DiagnosticItem(ContractModel):
    check: str = Field(min_length=1)
    status: Literal["PASS", "WARN", "FAIL", "NOT_APPLICABLE"] = "PASS"
    detail: str = ""


class QuantitativeOutput(OutputContract):
    dataset_version_id: str = Field(min_length=1)
    effective_n: int = Field(default=0, ge=0)
    exclusions: list[str] = Field(default_factory=list)
    method: str = ""
    results: list[NumericResult] = Field(default_factory=list)
    diagnostics: list[DiagnosticItem] = Field(default_factory=list)
    software_versions: dict[str, str] = Field(default_factory=dict)
    random_seed: int | None = None
    interpretation_limits: list[str] = Field(default_factory=list)
    efa_status: Literal["not_requested", "not_eligible", "completed"] = "not_requested"
