"""阶段二设计类契约：访谈设计、问卷设计、混合方法设计（仅设计）。

三条硬约束贯穿全部契约，用于防止「看起来专业但站不住」的输出：

1. **量表来源不得虚构**：``scale_source_type`` 只能是自编、公开可用的成熟量表
   或用户合法提供；声明为成熟量表时必须给出可核查的出处与使用许可说明。
2. **样本量不得伪装成计算结果**：``size_basis`` 逐档区分公式法、效力分析、
   配额经验、饱和判断与「未计算」，声明计算就必须给出代入过程。
3. **研究依据不得虚构**：文献条目沿用四档核验等级，只有 ``manually_verified``
   才能支撑「已有研究证明」这类断言。

**参考文本一律走资料授权**：阶段二收尾移除了 ``existing_protocol`` /
``existing_instrument`` / ``provided_scales`` / ``existing_inputs`` 这类自由文本
字段。它们曾经让正文绕开 ``SourcePolicy`` 直接进提示词——正文到了模型，却没有
任何 ``source_id`` 可供授权校验。现在参考文本必须先登记为项目资料（含版本与
授权策略），再由 ``authorized_source_ids`` 申报，由后端按 id 与版本取文。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.skills.schemas.base import ContractModel, InputContract, OutputContract
from app.skills.schemas.research_design import ReferenceItem, SamplingSpec

# --------------------------------------------------------------------------- #
# 访谈设计
# --------------------------------------------------------------------------- #

INTERVIEW_MODES = ("semi_structured", "structured", "unstructured", "group")
QUESTION_KINDS = ("opening", "warmup", "core", "probe", "closing", "demographic")


class InterviewDesignInput(InputContract):
    fieldwork_context: str = ""
    target_participants: list[str] = Field(default_factory=list)
    interview_mode: Literal[
        "semi_structured", "structured", "unstructured", "group"
    ] = "semi_structured"
    duration_minutes: int = Field(default=60, ge=10, le=480)
    language: str = "中文"
    sensitive_topics: list[str] = Field(default_factory=list)
    # 研究要求（不是参考资料）：只写「希望怎么改」，不承载任何他人文本。
    revision_note: str = ""
    # 参考资料：已登记并授权的项目资料 id（src_ / sv_），后端据此取原文。
    authorized_source_ids: list[str] = Field(default_factory=list)
    literature_ids: list[str] = Field(default_factory=list)


class InterviewQuestion(ContractModel):
    question_id: str = Field(min_length=1)
    module_id: str = Field(min_length=1)
    kind: Literal["opening", "warmup", "core", "probe", "closing", "demographic"] = "core"
    text: str = Field(min_length=1)
    probes: list[str] = Field(default_factory=list)
    # 每个主问题都要说明它服务哪个研究问题，避免「想到什么问什么」。
    linked_research_question: str = ""
    purpose: str = ""
    estimated_minutes: float | None = Field(default=None, ge=0)


class InterviewModule(ContractModel):
    module_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    objective: str = ""
    linked_research_question: str = ""
    questions: list[InterviewQuestion] = Field(default_factory=list)


class ConsentItem(ContractModel):
    item_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    mandatory: bool = True
    # 录音、二次引用、匿名引文等需要单独勾选的授权项。
    requires_explicit_consent: bool = False


class PretestStep(ContractModel):
    stage: Literal["expert_review", "cognitive_interview", "small_pilot"] = "small_pilot"
    participants: str = ""
    method: str = ""
    focus: list[str] = Field(default_factory=list)
    revision_trigger: str = ""


class RevisionEntry(ContractModel):
    version: str = Field(min_length=1)
    changed: list[str] = Field(default_factory=list)
    reason: str = ""
    based_on: str = ""


class InterviewDesignOutput(OutputContract):
    research_question: str = Field(min_length=1)
    design_rationale: str = ""
    modules: list[InterviewModule] = Field(default_factory=list)
    consent_items: list[ConsentItem] = Field(default_factory=list)
    ethics_notes: list[str] = Field(default_factory=list)
    pretest_plan: list[PretestStep] = Field(default_factory=list)
    revision_log: list[RevisionEntry] = Field(default_factory=list)
    field_note_template: list[str] = Field(default_factory=list)
    references: list[ReferenceItem] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _must_have_consent_and_core(self) -> "InterviewDesignOutput":
        if not self.consent_items:
            raise ValueError("访谈设计必须包含知情同意条目，不能用「已获同意」一句话代替")
        core = [
            question
            for module in self.modules
            for question in module.questions
            if question.kind == "core"
        ]
        if not core:
            raise ValueError("访谈设计至少需要 1 个 core 类主问题")
        unlinked = [q.question_id for q in core if not q.linked_research_question.strip()]
        if unlinked:
            raise ValueError(
                "核心问题必须标注 linked_research_question，以下问题缺失："
                + ", ".join(unlinked)
            )
        return self


# --------------------------------------------------------------------------- #
# 问卷设计
# --------------------------------------------------------------------------- #

SCALE_SOURCE_TYPES = ("self_developed", "published_validated", "user_provided", "not_used")
ITEM_TYPES = (
    "single_choice",
    "multiple_choice",
    "likert",
    "matrix",
    "ranking",
    "open_ended",
    "numeric",
    "semantic_differential",
)


class SurveyDesignInput(InputContract):
    fieldwork_context: str = ""
    target_population: str = ""
    constructs: list[str] = Field(default_factory=list)
    mode: Literal["online", "paper", "phone", "face_to_face", "mixed"] = "mixed"
    expected_sample_size: int | None = Field(default=None, ge=1)
    survey_length_target: int = Field(default=60, ge=5, le=300)
    # 已有量表/题项原文必须走资料授权：由 authorized_source_ids 指向已登记资料，
    # 不再接受自由文本，避免模型凭记忆「复原」成熟量表却无从核对许可。
    authorized_source_ids: list[str] = Field(default_factory=list)
    literature_ids: list[str] = Field(default_factory=list)


class ConstructSpec(ContractModel):
    construct_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    definition: str = ""
    dimensions: list[str] = Field(default_factory=list)
    indicators: list[str] = Field(default_factory=list)
    linked_research_question: str = ""
    # 与哪些构念应当区分（用于区分效度设计）
    distinct_from: list[str] = Field(default_factory=list)


class ScaleSpec(ContractModel):
    scale_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    source_type: Literal[
        "self_developed", "published_validated", "user_provided", "not_used"
    ] = "self_developed"
    citation: str = ""
    permission_note: str = ""
    points: int | None = Field(default=None, ge=2, le=11)
    labels: list[str] = Field(default_factory=list)
    reliability_reported: str = ""

    @model_validator(mode="after")
    def _published_scale_needs_citation(self) -> "ScaleSpec":
        if self.source_type == "published_validated":
            if not self.citation.strip():
                raise ValueError(
                    f"量表 {self.scale_id} 声明为公开可用成熟量表，必须给出 citation；"
                    "无法给出出处请改为 self_developed 或 user_provided"
                )
            if not self.permission_note.strip():
                raise ValueError(
                    f"量表 {self.scale_id} 必须写明 permission_note（使用许可/授权情况），"
                    "不得默认成熟量表可自由使用"
                )
        return self


class ItemSpec(ContractModel):
    item_id: str = Field(min_length=1)
    construct_id: str = ""
    dimension: str = ""
    text: str = Field(min_length=1)
    item_type: Literal[
        "single_choice",
        "multiple_choice",
        "likert",
        "matrix",
        "ranking",
        "open_ended",
        "numeric",
        "semantic_differential",
    ] = "single_choice"
    scale_id: str = ""
    options: list[str] = Field(default_factory=list)
    reversed: bool = False
    skip_logic: str = ""
    # 这一题进入哪个分析步骤；答不上来的题项应当删掉。
    analysis_use: str = ""
    source_note: str = ""


class SurveySection(ContractModel):
    section_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    purpose: str = ""
    item_ids: list[str] = Field(default_factory=list)


class PretestPlan(ContractModel):
    expert_review: str = ""
    cognitive_interview: str = ""
    quantitative_pilot: str = ""
    reliability_check: list[str] = Field(default_factory=list)
    revision_trigger: str = ""


class SurveyDesignOutput(OutputContract):
    research_question: str = Field(min_length=1)
    design_rationale: str = ""
    constructs: list[ConstructSpec] = Field(default_factory=list)
    scales: list[ScaleSpec] = Field(default_factory=list)
    items: list[ItemSpec] = Field(default_factory=list)
    sections: list[SurveySection] = Field(default_factory=list)
    sampling_spec: SamplingSpec = Field(default_factory=SamplingSpec)
    pretest_plan: PretestPlan = Field(default_factory=PretestPlan)
    bias_controls: list[str] = Field(default_factory=list)
    ethics_notes: list[str] = Field(default_factory=list)
    analysis_alignment: list[str] = Field(default_factory=list)
    references: list[ReferenceItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def _items_trace_to_constructs(self) -> "SurveyDesignOutput":
        known = {construct.construct_id for construct in self.constructs}
        unknown = [
            item.item_id for item in self.items if item.construct_id and item.construct_id not in known
        ]
        if unknown:
            raise ValueError("以下题项引用了未定义的构念：" + ", ".join(unknown))
        scale_ids = {scale.scale_id for scale in self.scales}
        orphan_scales = [
            item.item_id
            for item in self.items
            if item.item_type in {"likert", "matrix", "semantic_differential"}
            and item.scale_id
            and item.scale_id not in scale_ids
        ]
        if orphan_scales:
            raise ValueError("以下题项引用了未声明的量表：" + ", ".join(orphan_scales))
        return self


# --------------------------------------------------------------------------- #
# 混合方法设计（阶段二只做设计，不做多源综合分析）
# --------------------------------------------------------------------------- #

MIXED_DESIGN_TYPES = (
    "convergent",
    "explanatory_sequential",
    "exploratory_sequential",
    "embedded",
    "complex",
)


class MixedMethodsDesignInput(InputContract):
    fieldwork_context: str = ""
    target_population: str = ""
    qualitative_purpose: str = ""
    quantitative_purpose: str = ""
    preferred_design: Literal[
        "convergent",
        "explanatory_sequential",
        "exploratory_sequential",
        "embedded",
        "complex",
    ] = "convergent"
    constraints: list[str] = Field(default_factory=list)
    authorized_source_ids: list[str] = Field(default_factory=list)
    literature_ids: list[str] = Field(default_factory=list)


class StrandDesign(ContractModel):
    strand: Literal["qualitative", "quantitative"] = "qualitative"
    purpose: str = ""
    linked_research_question: str = ""
    methods: list[str] = Field(default_factory=list)
    sampling_spec: SamplingSpec = Field(default_factory=SamplingSpec)
    data_sources: list[str] = Field(default_factory=list)
    analysis_plan: list[str] = Field(default_factory=list)
    quality_criteria: list[str] = Field(default_factory=list)
    timing: Literal["before", "concurrent", "after"] = "concurrent"


class IntegrationPoint(ContractModel):
    """整合点：说明在哪一步、用什么策略、把什么与什么接起来。"""

    point_id: str = Field(min_length=1)
    strategy: Literal["merging", "connecting", "embedding"] = "merging"
    when: str = ""
    qualitative_element: str = ""
    quantitative_element: str = ""
    joint_display_plan: str = ""
    meta_inference_plan: str = ""
    risk_note: str = ""


class MixedMethodsDesignOutput(OutputContract):
    research_question: str = Field(min_length=1)
    design_type: Literal[
        "convergent",
        "explanatory_sequential",
        "exploratory_sequential",
        "embedded",
        "complex",
    ] = "convergent"
    notation: str = ""
    rationale: str = ""
    priority: Literal["qualitative", "quantitative", "equal"] = "equal"
    strands: list[StrandDesign] = Field(default_factory=list)
    integration_points: list[IntegrationPoint] = Field(default_factory=list)
    quality_criteria: list[str] = Field(default_factory=list)
    feasibility: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    references: list[ReferenceItem] = Field(default_factory=list)
    # 阶段五才做实际整合，这里必须明确「本阶段只交付设计」。
    execution_scope: Literal["design_only", "integration_ready"] = "design_only"

    @model_validator(mode="after")
    def _needs_two_strands_and_integration(self) -> "MixedMethodsDesignOutput":
        kinds = {strand.strand for strand in self.strands}
        if kinds != {"qualitative", "quantitative"}:
            raise ValueError("混合方法设计必须同时包含质性链与定量链，否则不构成混合方法")
        if not self.integration_points:
            raise ValueError("混合方法设计必须至少给出 1 个整合点，否则只是两套并行研究")
        return self
