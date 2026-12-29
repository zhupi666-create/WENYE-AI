"""质性分析契约：编码手册、片段级编码、人工裁决、主题与质量状态。

阶段四把质性分析从「单次生成」扩展为「编码手册版本化 + 片段级多重编码 +
人工裁决 + 证据 grounding + 主题综合 + 反例 + 备忘录 + 分段/跨段汇总」。

方法术语严格区分（不混用）：
- ``thematic_analysis``（主题分析，默认）：编码「意义」，主题是「解释性主张」。
- ``constructivist_grounded_theory``（建构主义扎根理论）：编码「行动/过程」，惯用动名词码。
- ``framework_analysis``（框架分析）：把资料映射到预设框架矩阵。

一致性只在存在独立第二编码者时计算；饱和默认 ``not_assessed``。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.skills.schemas.base import ContractModel, EvidenceRef, InputContract, OutputContract

METHOD_ORIENTATIONS = ("thematic_analysis", "constructivist_grounded_theory", "framework_analysis")


class QualitativeInput(InputContract):
    """质性分析输入：方法取向、参与分析的资料版本、编码策略与是否双编码。"""

    method_orientation: Literal[
        "thematic_analysis",
        "constructivist_grounded_theory",
        "framework_analysis",
    ] = "thematic_analysis"
    # 参与分析的转写稿 SourceVersion（须为人工校订并审核通过的转写来源）。
    source_version_ids: list[str] = Field(min_length=1)
    # 编码手册版本：留空表示从零归纳；给出则按该版本手册做演绎/混合编码。
    codebook_version: str = ""
    coding_strategy: Literal["inductive", "deductive", "hybrid"] = "hybrid"
    second_coder_available: bool = False
    # 认识论立场与抽样/分析范围说明，随输出一起留痕。
    epistemological_stance: str = ""
    analysis_scope_note: str = ""


class CodeDefinition(ContractModel):
    """编码手册中的一条代码定义（版本化）。

    key 一经创建不变；name/definition/inclusion/exclusion 实质变化触发新版本。
    """

    code_key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    definition: str = Field(min_length=1)
    inclusion: str = ""
    exclusion: str = ""
    # 相近代码及其区别，防止代码混并（IRR 失效的主因之一）。
    related_codes: list[str] = Field(default_factory=list)
    distinguish_from: str = ""
    example_quote: str = ""
    # 是否为核心代码（直接回应研究问题）。
    is_key: bool = False


class CodeAssignment(ContractModel):
    """片段级编码建议/裁决：每条都带证据定位与人工裁决状态。"""

    code_key: str = Field(min_length=1)
    segment_id: str = Field(min_length=1)
    origin: Literal["ai", "human"] = "ai"
    rationale: str = ""
    review_status: Literal["PENDING", "ACCEPTED", "EDITED", "REJECTED"] = "PENDING"
    # 裁决人/时间由后端记录，模型不得伪造；这里仅承载可编辑的裁决后文案。
    evidence: EvidenceRef | None = None
    # 编码在该片段内的精确字符范围（可选，用于证据定位）。
    quote: str = ""


class Theme(ContractModel):
    """主题：编码之上的解释性主张，必须可回溯源证据。"""

    theme_key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    summary: str = ""
    # 支持代码（code_key 列表）。
    supporting_codes: list[str] = Field(default_factory=list)
    # 反例：与主题冲突的证据引用，须列出而非抹平。
    counter_examples: list[EvidenceRef] = Field(default_factory=list)
    # 覆盖的资料版本（SourceVersion id 列表）。
    coverage_source_ids: list[str] = Field(default_factory=list)
    # 厚描：解释性叙事，不是类别标签。
    thick_description: str = ""
    # 主题间关系：sequential / conditional / tension / co_occurrence。
    relations: list[str] = Field(default_factory=list)


class Memo(ContractModel):
    """分析备忘录：编码过程中的分析性记录（非事后补写）。"""

    memo_key: str = Field(min_length=1)
    content: str = Field(min_length=1)
    linked_codes: list[str] = Field(default_factory=list)
    linked_segments: list[str] = Field(default_factory=list)


class QualitativeOutput(OutputContract):
    """质性分析输出：编码手册 + 编码建议 + 主题 + 备忘录 + 质量状态。

    Grounding 硬约束：每条 ``CodeAssignment`` 与 ``Theme`` 的证据引文必须能在
    对应 SourceVersion 中定位、哈希一致、时间戳不越界；否则进入失败/待修正，
    不能由模型用相似语句替代。
    """

    method_orientation: Literal[
        "thematic_analysis",
        "constructivist_grounded_theory",
        "framework_analysis",
    ] = "thematic_analysis"
    coding_strategy: Literal["inductive", "deductive", "hybrid"] = "hybrid"
    epistemological_stance: str = ""
    codebook_version: str = ""
    code_definitions: list[CodeDefinition] = Field(default_factory=list)
    assignments: list[CodeAssignment] = Field(default_factory=list)
    themes: list[Theme] = Field(default_factory=list)
    memos: list[Memo] = Field(default_factory=list)
    # 饱和：只有用户明确采用饱和方法并记录「新增资料无新见解」的判定过程后才可作有限声明。
    saturation_status: Literal["not_assessed", "limited_claim", "assessed"] = "not_assessed"
    # 一致性：没有独立第二编码者时不允许 reported。
    agreement_status: Literal["not_assessed", "reported"] = "not_assessed"
    # 分段分析：长资料分段，汇总时记录实际覆盖与未覆盖范围。
    segment_windows: list[str] = Field(default_factory=list)
    uncovered_scope: str = ""

    @model_validator(mode="after")
    def _check_agreement(self) -> "QualitativeOutput":
        if self.agreement_status == "reported" and not self.memos:
            raise ValueError("声称已报告一致性时必须同时提供过程备忘录")
        return self


class CodingSessionInput(InputContract):
    """编码会话输入：对指定资料执行编码分析（可能分窗处理长资料）。"""

    method_orientation: Literal[
        "thematic_analysis",
        "constructivist_grounded_theory",
        "framework_analysis",
    ] = "thematic_analysis"
    source_version_ids: list[str] = Field(min_length=1)
    codebook_version: str = ""
    # 演绎/混合编码指定已存在的编码手册（CodingSession.codebook_id）。
    # engine.generate_coding 会把会话的 codebook_id 透传进来，契约须接收，
    # 否则 extra="forbid" 会在预检阶段拒绝真实模型调用。
    codebook_id: str = ""
    coding_strategy: Literal["inductive", "deductive", "hybrid"] = "hybrid"
    second_coder_available: bool = False
    epistemological_stance: str = ""
    analysis_scope_note: str = ""
    # 长资料分窗：每窗最大字符数（0 表示不分窗，但必须记录覆盖范围）。
    window_max_chars: int = Field(default=0, ge=0)
