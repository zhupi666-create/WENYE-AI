"""Intent routing for the AI workbench.

The current turn always takes priority.  Conversation history is only used to
resolve short follow-up questions ("它有什么局限？"), and an explicit UI action
is a fallback hint rather than a forced override of what the user just asked.
"""

from typing import Any

# Ordered most specific first: a single message can contain several keywords.
_INTENT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("multi_source_analysis", ("多份访谈", "多名受访者", "不同受访者", "访谈对照", "对照分析", "跨访谈", "比较访谈")),
    ("interview_summary", ("归纳", "总结", "概括全文", "主要观点", "核心观点", "观点提取", "受访者观点", "访谈归纳")),
    ("research_design", ("访谈提纲", "调查方案", "研究方案", "研究框架", "研究问题", "研究设计", "调查方法")),
    ("dialect_translation", ("方言", "转译", "释义")),
    ("terminology_lookup", ("专业术语", "术语表", "术语", "专业定义")),
    ("source_processing", ("清洗文本", "标准化", "整理资料", "提取信息")),
    ("quantitative_analysis", ("统计", "数量", "人数", "比例", "均值", "问卷")),
    ("qualitative_analysis", ("编码", "主题分析", "质性", "典型引语", "主题归纳")),
    ("artifact_generation", ("报告", "纪要", "成果", "导出")),
    ("case_query", ("案例库", "百街知遗", "项目档案", "查看案例", "参考案例", "这个案例", "案例资料")),
)

MODULE_BY_INTENT = {
    "research_design": "M1",
    "source_processing": "M2",
    "dialect_translation": "M2",
    "terminology_lookup": "M2",
    "interview_summary": "M3",
    "qualitative_analysis": "M3",
    "multi_source_analysis": "M3",
    "quantitative_analysis": "M3",
    "artifact_generation": "M3",
    "case_query": "M4",
    "general_guidance": "S0",
}

PROJECT_INTENTS = {
    "source_processing",
    "interview_summary",
    "qualitative_analysis",
    "multi_source_analysis",
    "quantitative_analysis",
    "artifact_generation",
}
ASYNC_INTENTS = PROJECT_INTENTS | {"artifact_generation"}

_DEFINITION_CUES = ("什么是", "是什么", "什么叫", "定义", "含义", "意思是", "解释一下", "讲一下", "介绍一下")
_MATERIAL_CUES = ("资料", "访谈", "项目", "上传", "附件", "文本", "问卷", "数据", "受访者", "案例")
_FOLLOW_UP_CUES = ("它", "他", "她", "这个", "那个", "这", "那", "上面", "刚才", "继续", "还有", "然后", "具体点", "展开", "为什么", "怎么", "如何", "再")


def _intent_from_text(text: str) -> str | None:
    for intent, words in _INTENT_KEYWORDS:
        if any(word in text for word in words):
            # "什么是研究设计？" is a conceptual question, not a request to
            # generate a design for the currently selected project.
            conceptual = any(cue in text for cue in _DEFINITION_CUES) and not any(cue in text for cue in _MATERIAL_CUES)
            if conceptual and intent in PROJECT_INTENTS | {"research_design", "artifact_generation"}:
                return "general_guidance"
            return intent
    return None


def _intent_from_history(history: list[dict[str, Any]] | None) -> str | None:
    for turn in reversed(history or []):
        if turn.get("role") != "assistant":
            continue
        intent = turn.get("intent")
        if isinstance(intent, str) and intent in MODULE_BY_INTENT:
            return intent
    return None


def _is_follow_up(text: str) -> bool:
    stripped = text.strip()
    return len(stripped) <= 40 and any(cue in stripped for cue in _FOLLOW_UP_CUES)


def classify_intent(message: str, requested_action: str | None = None, history: list[dict[str, Any]] | None = None) -> dict[str, object]:
    text = (message or "").strip().lower()

    intent = _intent_from_text(text)
    if intent is None and _is_follow_up(text):
        intent = _intent_from_history(history)
    if intent is None and isinstance(requested_action, str) and requested_action in MODULE_BY_INTENT:
        intent = requested_action
    if intent is None:
        intent = "general_guidance"

    return {
        "intent": intent,
        "module": MODULE_BY_INTENT[intent],
        "requires_project": intent in PROJECT_INTENTS,
        "execution": "async" if intent in ASYNC_INTENTS else "sync",
        "steps": _steps(intent),
        "missing_inputs": [],
        "requires_review": intent in PROJECT_INTENTS,
    }


def _steps(intent: str) -> list[str]:
    return {
        "research_design": ["collect_research_constraints", "generate_design", "validate_structure"],
        "source_processing": ["parse_source", "normalize_records", "save_evidence"],
        "dialect_translation": ["identify_region", "search_dialect_terms", "search_parallel_corpus", "load_translation_rules", "compose_with_model", "validate_sources"],
        "terminology_lookup": ["search_terminology", "show_definition", "cite_source"],
        "interview_summary": ["load_selected_interviews", "identify_speakers", "summarize_respondent_views", "validate_citations"],
        "qualitative_analysis": ["read_selected_sources", "generate_theme_candidates", "validate_citations"],
        "multi_source_analysis": ["load_selected_interviews", "compare_sources", "generate_cross_source_themes", "validate_citations"],
        "quantitative_analysis": ["match_dictionary", "run_stat_query", "explain_result"],
        "artifact_generation": ["read_confirmed_results", "render_artifact", "verify_artifact"],
        "case_query": ["search_authorized_case", "build_evidence_pack"],
        "general_guidance": ["answer_general_question"],
    }[intent]
