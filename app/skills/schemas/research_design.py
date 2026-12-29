"""研究设计与文献核验契约。

阶段二强化了「研究问题 → 理论依据 → 研究方法 → 抽样方案 → 研究伦理 →
分析计划」六要素之间的**显式对应关系**：不再只要求每节有内容，而要求每一
行对齐关系都能指回具体问题编号与方法编号，无法对应时必须写明缺口。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.skills.schemas.base import ContractModel, EvidenceRef, InputContract, OutputContract, VerificationItem

VERIFICATION_LEVELS = (
    "metadata_only",
    "fulltext_imported",
    "manually_verified",
    "unverified",
)

ALIGNMENT_STAGES = (
    "research_question",
    "theory",
    "method",
    "sampling",
    "ethics",
    "analysis",
)

ALIGNMENT_STATUS = ("aligned", "partial", "gap")


class ResearchDesignInput(InputContract):
    """研究设计输入。

    ``constraints`` 承接团队、周期、语言等现实约束。用户已有的提纲/问卷/资料
    说明不再通过自由文本传入：必须先登记为项目资料并确认模型处理授权，再由
    ``authorized_source_ids`` 申报，后端按资料 id 与版本取原文。
    """

    fieldwork_context: str = ""
    target_population: str = ""
    available_methods: list[str] = Field(default_factory=list)
    authorized_source_ids: list[str] = Field(default_factory=list)
    literature_ids: list[str] = Field(default_factory=list)
    # 阶段二新增（均有默认值，旧调用不受影响）
    theoretical_candidates: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    ethics_requirements: list[str] = Field(default_factory=list)
    analysis_preferences: list[str] = Field(default_factory=list)


class ReferenceItem(ContractModel):
    title: str = Field(min_length=1)
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    source: str = ""
    doi: str = ""
    # 只允许四档；不允许把「导入」写成「已读全文」。
    verification_level: Literal[
        "metadata_only",
        "fulltext_imported",
        "manually_verified",
        "unverified",
    ] = "unverified"
    claim_supported: str = ""


class AlignmentRow(ContractModel):
    """六要素对齐表中的一行。

    每行必须回答「这一环如何支撑上一环」，并给出可核查的载体（章节、题号、
    抽样单元或分析步骤）。无法建立对应时 ``status`` 必须是 ``gap``，且
    ``gap_note`` 不得为空——不允许用空话把缺口填平。
    """

    stage: Literal[
        "research_question",
        "theory",
        "method",
        "sampling",
        "ethics",
        "analysis",
    ]
    element: str = Field(min_length=1)
    supports: str = ""
    carrier: str = ""
    status: Literal["aligned", "partial", "gap"] = "aligned"
    gap_note: str = ""

    @model_validator(mode="after")
    def _gap_needs_note(self) -> "AlignmentRow":
        if self.status == "gap" and not self.gap_note.strip():
            raise ValueError("status=gap 时必须用 gap_note 说明缺什么、下一步怎么补")
        return self


class SamplingSpec(ContractModel):
    """抽样方案：样本量必须说明依据，未计算就如实标注。"""

    target_population: str = ""
    sampling_unit: str = ""
    strategy: str = ""
    planned_size: int | None = Field(default=None, ge=0)
    # 明确区分「算了」与「没算」，禁止把经验数字包装成计算结果。
    size_basis: Literal[
        "formula",
        "power_analysis",
        "quota_practical",
        "saturation_judgement",
        "not_calculated",
    ] = "not_calculated"
    size_calculation: str = ""
    access_and_entry: str = ""
    refusal_handling: str = ""
    recruitment_channels: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _calculation_required_when_claimed(self) -> "SamplingSpec":
        if self.size_basis in {"formula", "power_analysis"} and not self.size_calculation.strip():
            raise ValueError(
                "size_basis 声明为 formula/power_analysis 时必须给出 size_calculation，"
                "写明公式、参数与代入值；无法给出请改为 not_calculated"
            )
        return self


class AnalysisStep(ContractModel):
    """分析计划中的一步，必须绑定对应的资料类型与分析单位。"""

    step_id: str = Field(min_length=1)
    linked_research_question: str = ""
    data_type: Literal["qualitative", "quantitative", "document", "mixed"] = "qualitative"
    method: str = Field(min_length=1)
    unit_of_analysis: str = ""
    software: str = ""
    quality_criteria: str = ""


class ResearchDesignOutput(OutputContract):
    research_question: str = Field(min_length=1)
    theoretical_framework: str = ""
    methodology: str = ""
    design_type: str = ""
    sampling: str = ""
    data_collection: str = ""
    ethics: list[str] = Field(default_factory=list)
    analysis_plan: list[str] = Field(default_factory=list)
    feasibility: list[str] = Field(default_factory=list)
    references: list[ReferenceItem] = Field(default_factory=list)
    method_rationale: str = ""
    rejected_alternatives: list[str] = Field(default_factory=list)

    # 阶段二：结构化对应关系（新增字段均有默认值，保持 v1 兼容）
    sub_questions: list[str] = Field(default_factory=list)
    alignment_matrix: list[AlignmentRow] = Field(default_factory=list)
    sampling_spec: SamplingSpec = Field(default_factory=SamplingSpec)
    analysis_steps: list[AnalysisStep] = Field(default_factory=list)
    assumption_log: list[str] = Field(default_factory=list)
    literature_gaps: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _alignment_covers_six_stages(self) -> "ResearchDesignOutput":
        # 允许模型分多行描述同一环节，但六环节一个都不能缺，否则对应关系不成立。
        covered = {row.stage for row in self.alignment_matrix}
        missing = [stage for stage in ALIGNMENT_STAGES if stage not in covered]
        if missing:
            raise ValueError(
                "alignment_matrix 必须覆盖六个环节，缺少：" + ", ".join(missing)
            )
        return self


class VerificationReport(ContractModel):
    """成果核验报告：只给确定性结论，不制造综合质量分。"""

    skill_id: str = ""
    skill_version: str = ""
    schema_ok: bool = False
    evidence_coverage: float = Field(default=0.0, ge=0.0, le=1.0)
    quote_checks: list[VerificationItem] = Field(default_factory=list)
    numeric_checks: list[VerificationItem] = Field(default_factory=list)
    version_consistency: list[VerificationItem] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)
    overall: Literal["PASS", "WARN", "FAIL"] = "WARN"
    manual_review_required: bool = True
