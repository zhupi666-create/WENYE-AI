"""统计分析与混合方法契约（阶段五）。

分工是硬约束，不是提示词建议：

* **统计数值只能来自统计执行器**。``StatisticalInterpretationOutput`` 里没有
  「统计量」字段，只有对 ``stat_result_id`` 的解释；服务层还会对解释文本里出现
  的数字做 grounding 校验，凡是不在真实结果里的数值一律拒绝。
* **混合方法元推论必须引用两侧证据**。``MixedMethodsOutput`` 的校验器要求每条
  元推论同时有质性引用与定量引用；服务层再逐条核对引用是否真实存在、质性主题
  是否已审核，避免「单方法发现包装成整合结论」。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.skills.schemas.base import ContractModel, InputContract, OutputContract

# 首期明确支持的方法；CFA/SEM 等返回 not_supported，不假装支持。
SUPPORTED_METHODS = (
    "descriptive",
    "frequency",
    "crosstab",
    "ttest_ind",
    "ttest_paired",
    "mannwhitney",
    "wilcoxon",
    "kruskal",
    "anova",
    "welch_anova",
    "correlation",
    "linear_regression",
    "logistic_regression",
    "cronbach_alpha",
    "kmo_bartlett",
    "efa",
    "sample_size",
    "adjust_pvalues",
)

DEFERRED_METHODS = ("cfa", "sem", "multilevel", "irt", "measurement_invariance", "bayesian")


class AnalysisStep(ContractModel):
    """分析计划中的一步。参数只描述方法，不携带数据值。"""

    step_id: str = Field(min_length=1)
    method: Literal[
        "descriptive",
        "frequency",
        "crosstab",
        "ttest_ind",
        "ttest_paired",
        "mannwhitney",
        "wilcoxon",
        "kruskal",
        "anova",
        "welch_anova",
        "correlation",
        "linear_regression",
        "logistic_regression",
        "cronbach_alpha",
        "kmo_bartlett",
        "efa",
        "sample_size",
        "adjust_pvalues",
    ]
    purpose: str = ""
    params: dict = Field(default_factory=dict)


class StatisticalAnalysisInput(InputContract):
    dataset_version_id: str = Field(min_length=1)
    analysis_unit: str = ""
    estimand: str = ""
    design: Literal["confirmatory", "exploratory"] = "confirmatory"
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)
    missing_policy: str = "listwise"
    multiplicity_family: str = ""
    steps: list[AnalysisStep] = Field(default_factory=list)
    enable_efa: bool = False


class StepInterpretation(ContractModel):
    """对某一步真实结果的解释；不允许自带统计量。"""

    step_id: str = Field(min_length=1)
    stat_result_id: str = Field(min_length=1)
    interpretation: str = Field(min_length=1)
    caution: str = ""


class StatisticalInterpretationOutput(OutputContract):
    summary: str = ""
    step_interpretations: list[StepInterpretation] = Field(default_factory=list)
    method_notes: list[str] = Field(default_factory=list)
    conclusion_limits: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _no_duplicate_steps(self) -> "StatisticalInterpretationOutput":
        seen = [item.step_id for item in self.step_interpretations]
        if len(seen) != len(set(seen)):
            raise ValueError("同一步骤只能有一条解释")
        return self


class StatPlanInput(InputContract):
    dataset_version_id: str = Field(min_length=1)
    analysis_unit: str = ""
    estimand: str = ""
    design: Literal["confirmatory", "exploratory"] = "confirmatory"
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)
    steps: list[AnalysisStep] = Field(default_factory=list)


class StatPlanOutput(OutputContract):
    plan_summary: str = ""
    recommended_steps: list[AnalysisStep] = Field(default_factory=list)
    eligibility_warnings: list[str] = Field(default_factory=list)
    method_notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 混合方法（实证整合）
# ---------------------------------------------------------------------------


class MixedMethodsIntegrationInput(InputContract):
    design_type: Literal[
        "convergent",
        "explanatory_sequential",
        "exploratory_sequential",
        "complex",
    ] = "convergent"
    integration_strategy: Literal["merging", "connecting", "embedding"] = "merging"
    qualitative_session_id: str = ""
    quantitative_analysis_run_id: str = ""
    # 设计类型决定时序与整合点，服务层会据此检查先后关系是否成立。
    qual_priority: Literal["equal", "qualitative", "quantitative"] = "equal"


class IntegrationPoint(ContractModel):
    when: Literal["sampling", "analysis", "interpretation"] = "interpretation"
    strategy: Literal["merging", "connecting", "embedding"] = "merging"
    qualitative_element: str = ""
    quantitative_element: str = ""
    rationale: str = ""


class ValidatedJointRow(ContractModel):
    """联合展示行：两侧引用都必须是真实存在的 id。"""

    joint_key: str = Field(min_length=1)
    research_question: str = ""
    qualitative_refs: list[str] = Field(default_factory=list)
    quantitative_refs: list[str] = Field(default_factory=list)
    relation: Literal["convergent", "complementary", "divergent", "insufficient"] = "insufficient"
    comparison_note: str = ""
    sample_relation: str = ""
    numeric_anchor: str = ""


class MixedMethodsIntegrationOutput(OutputContract):
    design_type: Literal[
        "convergent",
        "explanatory_sequential",
        "exploratory_sequential",
        "complex",
    ] = "convergent"
    integration_strategy: Literal["merging", "connecting", "embedding"] = "merging"
    integration_points: list[IntegrationPoint] = Field(default_factory=list)
    joint_display: list[ValidatedJointRow] = Field(default_factory=list)
    meta_inferences: list[dict] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    single_method_findings: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    design_notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _every_row_has_a_side(self) -> "MixedMethodsIntegrationOutput":
        for row in self.joint_display:
            if not row.qualitative_refs and not row.quantitative_refs:
                raise ValueError("联合展示行至少需要一侧证据；双侧皆空请删除该行")
            if row.relation == "convergent" and not (row.qualitative_refs and row.quantitative_refs):
                raise ValueError("判为一致（convergent）的行必须同时具备质性与定量证据")
        return self
