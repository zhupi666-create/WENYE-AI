"""Skill 输入输出的结构化契约。

阶段一只定义契约与校验，不产生真实研究内容。契约采用 ``extra="forbid"``：
模型给出多余字段会被拒绝，避免前端或下游误读未声明字段。
"""

from __future__ import annotations

from app.skills.schemas.base import ContractModel, InputContract, OutputContract
from app.skills.schemas.design_studio import (
    InterviewDesignInput,
    InterviewDesignOutput,
    MixedMethodsDesignInput,
    MixedMethodsDesignOutput,
    SurveyDesignInput,
    SurveyDesignOutput,
)
from app.skills.schemas.interview_protocol import InterviewProtocolOutput
from app.skills.schemas.mixed_methods import MixedMethodsInput, MixedMethodsOutput
from app.skills.schemas.qualitative import (
    CodingSessionInput,
    QualitativeInput,
    QualitativeOutput,
)
from app.skills.schemas.quantitative import QuantitativeInput, QuantitativeOutput
from app.skills.schemas.research_design import (
    ResearchDesignInput,
    ResearchDesignOutput,
    VerificationReport,
)
from app.skills.schemas.statistical import (
    AnalysisStep,
    MixedMethodsIntegrationInput,
    MixedMethodsIntegrationOutput,
    StatPlanInput,
    StatPlanOutput,
    StatisticalAnalysisInput,
    StatisticalInterpretationOutput,
)

INPUT_CONTRACTS: dict[str, type[InputContract]] = {
    "research_design_input": ResearchDesignInput,
    "qualitative_input": QualitativeInput,
    "qualitative_coding_input": CodingSessionInput,
    "quantitative_input": QuantitativeInput,
    "mixed_methods_input": MixedMethodsInput,
    # 阶段二：设计工作室四类输入
    "interview_design_input": InterviewDesignInput,
    "survey_design_input": SurveyDesignInput,
    "mixed_methods_design_input": MixedMethodsDesignInput,
    # 阶段五：统计分析、统计解释与混合方法实证整合
    "statistical_analysis_input": StatisticalAnalysisInput,
    "statistical_interpretation_input": StatisticalAnalysisInput,
    "stat_plan_input": StatPlanInput,
    "mixed_methods_integration_input": MixedMethodsIntegrationInput,
}

OUTPUT_CONTRACTS: dict[str, type[OutputContract]] = {
    "research_design_output": ResearchDesignOutput,
    "qualitative_output": QualitativeOutput,
    "qualitative_coding_output": QualitativeOutput,
    "quantitative_output": QuantitativeOutput,
    "mixed_methods_output": MixedMethodsOutput,
    "verification_report": VerificationReport,
    # 阶段二：设计工作室三类输出（总体研究设计沿用 research_design_output）
    "interview_design_output": InterviewDesignOutput,
    "interview_protocol_output": InterviewProtocolOutput,
    "survey_design_output": SurveyDesignOutput,
    "mixed_methods_design_output": MixedMethodsDesignOutput,
    # 阶段五：统计解释 / 分析计划 / 混合方法实证整合
    "statistical_interpretation_output": StatisticalInterpretationOutput,
    "stat_plan_output": StatPlanOutput,
    "mixed_methods_integration_output": MixedMethodsIntegrationOutput,
}


def get_input_contract(name: str) -> type[InputContract] | None:
    return INPUT_CONTRACTS.get(name)


def get_output_contract(name: str) -> type[OutputContract] | None:
    return OUTPUT_CONTRACTS.get(name)


__all__ = [
    "ContractModel",
    "InputContract",
    "OutputContract",
    "INPUT_CONTRACTS",
    "OUTPUT_CONTRACTS",
    "get_input_contract",
    "get_output_contract",
    "ResearchDesignInput",
    "ResearchDesignOutput",
    "VerificationReport",
    "QualitativeInput",
    "QualitativeOutput",
    "CodingSessionInput",
    "QuantitativeInput",
    "QuantitativeOutput",
    "MixedMethodsInput",
    "MixedMethodsOutput",
    # 阶段二新增
    "InterviewDesignInput",
    "InterviewDesignOutput",
    "InterviewProtocolOutput",
    "SurveyDesignInput",
    "SurveyDesignOutput",
    "MixedMethodsDesignInput",
    "MixedMethodsDesignOutput",
    # 阶段五新增
    "AnalysisStep",
    "StatisticalAnalysisInput",
    "StatisticalInterpretationOutput",
    "StatPlanInput",
    "StatPlanOutput",
    "MixedMethodsIntegrationInput",
    "MixedMethodsIntegrationOutput",
]
