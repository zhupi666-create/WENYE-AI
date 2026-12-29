"""混合方法契约：设计类型、双侧证据、联合展示与元推论。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.skills.schemas.base import ContractModel, InputContract, OutputContract

DESIGN_TYPES = (
    "convergent",
    "explanatory_sequential",
    "exploratory_sequential",
    "complex",
)
INTEGRATION_STRATEGIES = ("merging", "connecting", "embedding")
RELATION_TYPES = ("convergent", "complementary", "divergent", "insufficient")


class MixedMethodsInput(InputContract):
    design_type: Literal[
        "convergent",
        "explanatory_sequential",
        "exploratory_sequential",
        "complex",
    ] = "convergent"
    qualitative_analysis_run_id: str = ""
    quantitative_analysis_run_id: str = ""
    integration_strategy: Literal["merging", "connecting", "embedding"] = "merging"


class JointDisplayRow(ContractModel):
    """联合展示的一行：必须同时具备两侧证据或明确标注缺失。"""

    joint_key: str = Field(min_length=1)
    research_question: str = ""
    qualitative_evidence: list[str] = Field(default_factory=list)
    quantitative_evidence: list[str] = Field(default_factory=list)
    relation: Literal["convergent", "complementary", "divergent", "insufficient"] = "insufficient"
    comparison_note: str = ""


class MetaInference(ContractModel):
    statement: str = Field(min_length=1)
    qualitative_refs: list[str] = Field(default_factory=list)
    quantitative_refs: list[str] = Field(default_factory=list)
    confidence: Literal["low", "moderate", "high"] = "low"


class MixedMethodsOutput(OutputContract):
    design_type: Literal[
        "convergent",
        "explanatory_sequential",
        "exploratory_sequential",
        "complex",
    ] = "convergent"
    integration_strategy: Literal["merging", "connecting", "embedding"] = "merging"
    qualitative_analysis_run_id: str = ""
    quantitative_analysis_run_id: str = ""
    joint_display: list[JointDisplayRow] = Field(default_factory=list)
    meta_inferences: list[MetaInference] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_two_sided_evidence(self) -> "MixedMethodsOutput":
        # 元推论必须引用两侧证据，单侧证据不能包装成整合发现。
        for item in self.meta_inferences:
            if not item.qualitative_refs or not item.quantitative_refs:
                raise ValueError("元推论必须同时引用质性与定量证据；单侧证据请标为单方法发现")
        return self
