import logging
import re
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from app.agent.adapter import LLMAdapter, LLMError
from app.agent.router import classify_intent
from app.modules.m1_research_design.service import design_research
from app.schemas.v2 import AgentResult, EvidenceItem
from app.tools.interview_analysis import (
    InterviewAnalysisUnavailable,
    ensure_evidence_records,
    load_interview_corpus,
    analyze_interview,
    normalize_citations,
)
from app.tools.retrieval import search_evidence
from app.knowledge.service import knowledge_entry_payload, load_rule_text, search_case_entries, search_dialect_terms, search_parallel_corpus, search_terminology
from app.services.quota import record_tokens

logger = logging.getLogger(__name__)

# Words that describe the *task*, not the subject matter.  If nothing remains
# after removing them, there is no basis for a knowledge-base lookup.
_KB_STOPWORDS = (
    "专业术语", "什么是", "是什么", "为什么", "解释一下", "介绍一下", "讲一下", "能不能", "可以吗",
    "方言", "转译", "释义", "术语", "定义", "含义", "意思", "解释", "请问", "帮我", "一下", "介绍",
    "说明", "请", "这个", "那个", "如何", "怎么", "规则", "规定",
)
_MATERIAL_CUES = ("资料", "访谈", "受访者", "上传", "附件", "问卷", "数据", "材料", "文献", "文本", "项目")
_QUESTION_CUES = ("?", "？", "吗", "什么", "怎么", "如何", "为什么")


def _specific_terms(text: str, stopwords: tuple[str, ...] = _KB_STOPWORDS) -> list[str]:
    cleaned = (text or "").lower()
    for word in sorted(stopwords, key=len, reverse=True):
        cleaned = cleaned.replace(word, " ")
    return re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9_]{2,}", cleaned)


def _history_text(history: list[dict[str, Any]] | None, max_turns: int = 6) -> str:
    if not history:
        return ""
    lines: list[str] = []
    for turn in history[-max_turns:]:
        role = "用户" if turn.get("role") == "user" else "助手"
        content = str(turn.get("content") or "").strip()
        if not content:
            continue
        if len(content) > 500:
            content = content[:500] + "…"
        lines.append(f"{role}：{content}")
    return "\n".join(lines)


def _with_history(prompt: str, history_text: str) -> str:
    if not history_text:
        return prompt
    return (
        prompt
        + "\n\n最近对话（仅用于理解本轮追问和指代，不等于证据，也不要强制沿用当前项目主题）：\n"
        + history_text
    )


class AgentRuntime:
    def __init__(self, db: Session, user_id: str) -> None:
        self.db = db
        self.user_id = user_id
        usage_recorder = lambda count: record_tokens(self.db, self.user_id, "ai_request", count)
        try:
            self.llm = LLMAdapter(usage_recorder=usage_recorder)
        except TypeError:
            # Keep lightweight test/demonstration adapters compatible with the
            # historical no-argument constructor while the production adapter
            # records token usage server-side.
            self.llm = LLMAdapter()

    async def run(
        self,
        message: str,
        *,
        project_id: str | None = None,
        selected_source_ids: list[str] | None = None,
        case_id: str | None = None,
        requested_action: str | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> AgentResult:
        trace_id = f"trace_{uuid4().hex[:12]}"
        route = classify_intent(message, requested_action, history=history)
        intent = str(route["intent"])
        history_text = _history_text(history)
        limitations: list[str] = []
        evidence: list[EvidenceItem] = []
        analysis_scope: dict[str, object] = {}
        error_code: str | None = None
        error_message: str | None = None

        if bool(route["requires_project"]) and not project_id:
            return AgentResult(
                intent=intent,
                module=str(route["module"]),
                execution=str(route["execution"]),
                answer_mode="missing_context",
                answer="这项任务需要先选择一个研究项目，并明确要使用的资料范围。",
                limitations=["缺少 project_id"],
                missing_inputs=["project_id"],
                review_status="PENDING",
                trace_id=trace_id,
            )

        if intent == "research_design":
            design_input = message
            if history_text:
                design_input += "\n\n最近对话（仅用于理解追问，不是证据）：\n" + history_text
            try:
                answer = await design_research(
                    design_input,
                    usage_recorder=lambda count: record_tokens(self.db, self.user_id, "ai_request", count),
                )
            except Exception:
                logger.exception("research design generation failed")
                answer = await self._general_answer(message, intent, history_text)
            answer_mode = "research_design"
            limitations.append("研究设计为方法建议，需由研究者核验")
        elif intent == "dialect_translation":
            if not _specific_terms(message):
                answer_mode = "general_guidance"
                answer = await self._general_answer(message, intent, history_text)
            else:
                terms = search_dialect_terms(self.db, message, limit=6)
                corpus = search_parallel_corpus(self.db, message, limit=6)
                knowledge_rows = [*terms, *corpus]
                evidence = self._knowledge_evidence(knowledge_rows)
                if not knowledge_rows:
                    answer_mode = "knowledge_no_match"
                    answer = "方言知识库没有命中可核验条目。请补充具体地区、原文上下文或可靠出处；当前不生成确定性释义。"
                    limitations.append("未命中公开且已核验的方言知识条目")
                elif self.llm.enabled:
                    try:
                        context = "\n\n".join(f"[{item.citation_index}] {item.quote}" for item in evidence)
                        answer = await self.llm.generate(
                            system=("你是辅助田野调查的方言转译助手。只能依据提供的真实知识条目和上下文作解释，"
                                    "保留原文，不把转译冒充逐字原话；有歧义时列出候选并标记待核验。\n"
                                    "按需加载的固定转译规则：\n" + load_rule_text("dialect_translation")),
                            user=_with_history(f"用户请求：{message}\n公开已核验知识条目：\n{context}", history_text),
                        )
                        if not answer:
                            raise LLMError("模型服务没有返回方言处理结果")
                        answer_mode = "dialect_analysis"
                    except LLMError as exc:
                        answer_mode = "dialect_analysis_failed"
                        answer = f"方言转译未完成：{exc}"
                        error_code = "LLM_CALL_FAILED"
                        error_message = str(exc)
                        limitations.append("知识条目已检索，但未将原始条目直接伪装成模型转译结果")
                else:
                    answer_mode = "knowledge_lookup"
                    answer = "## 知识库命中\n" + "\n".join(f"[{item.citation_index}] {item.quote}" for item in evidence) + "\n\n当前未配置模型，以上为知识库原始条目，请人工核验后再确定转译。"
                    limitations.append("未调用 DeepSeek；仅展示公开且已核验知识条目")
        elif intent == "terminology_lookup":
            if not _specific_terms(message):
                answer_mode = "general_guidance"
                answer = await self._general_answer(message, intent, history_text)
            else:
                terms, _ = search_terminology(self.db, message, limit=8)
                evidence = self._knowledge_evidence(terms)
                if not terms:
                    answer_mode = "knowledge_no_match"
                    answer = "专业术语库没有命中已发布、已核验的术语。请换用术语名称、别名或所属领域搜索。"
                    limitations.append("未命中公开且已核验的专业术语条目")
                elif self.llm.enabled:
                    try:
                        context = "\n\n".join(f"[{item.citation_index}] {item.quote}" for item in evidence)
                        answer = await self.llm.generate(
                            system="你是田野调查专业术语助手。只能依据给定术语条目解释，不得补写术语定义或来源；回答中保留引用编号。",
                            user=_with_history(f"用户请求：{message}\n已发布术语条目：\n{context}", history_text),
                        )
                        if not answer:
                            raise LLMError("模型服务没有返回术语解释")
                        answer_mode = "terminology_lookup"
                    except LLMError as exc:
                        answer_mode = "knowledge_lookup"
                        answer = self._evidence_answer("专业术语库命中：", evidence)
                        limitations.append(f"模型解释未完成：{exc}")
                else:
                    answer_mode = "knowledge_lookup"
                    answer = self._evidence_answer("专业术语库命中：", evidence)
                    limitations.append("未调用模型；以上为公开且已核验的术语原文条目")
        elif intent == "case_query" and case_id:
            case_rows = search_case_entries(self.db, case_id=case_id, query=message, limit=8)
            if case_rows:
                evidence = self._knowledge_evidence(case_rows)
                answer_mode = "case_evidence"
                answer = self._evidence_answer("当前授权案例中检索到以下资料：", evidence)
            else:
                evidence = search_evidence(self.db, user_id=self.user_id, query=message, case_id=case_id, limit=8)
                answer_mode = "case_evidence"
                answer = self._evidence_answer("当前授权案例中检索到以下资料：", evidence)
            if not evidence:
                answer = "当前授权案例中没有检索到足够的直接证据。请确认案例范围或换用更具体的检索词。"
                limitations.append("case_no_match")
            evidence = [item.model_copy(update={"citation_index": index}) for index, item in enumerate(evidence, start=1)]
        elif intent == "case_query":
            answer_mode = "missing_context"
            answer = "请先指定要参考的案例 ID（例如 TP01），避免不同案例资料混用。"
            limitations.append("缺少 case_id")
        elif intent in {"interview_summary", "qualitative_analysis", "multi_source_analysis"} and project_id:
            corpus = load_interview_corpus(
                self.db,
                user_id=self.user_id,
                project_id=project_id,
                selected_source_ids=selected_source_ids,
            )
            analysis_scope = corpus.scope
            evidence_by_id = ensure_evidence_records(self.db, corpus.segments)
            if not corpus.segments:
                answer_mode = "analysis_no_data"
                answer = "当前选定范围没有可分析的已处理访谈文本。请检查资料处理状态，或选择其他项目资料。"
                limitations.extend(corpus.scope.get("limitations", []))
                limitations.append("未调用模型")
            else:
                try:
                    question = _with_history(message, history_text)
                    answer, analysis_scope = await analyze_interview(
                        self.llm,
                        question=question,
                        corpus=corpus,
                        multi_source=intent == "multi_source_analysis",
                    )
                    answer, cited_evidence, unresolved = normalize_citations(answer, evidence_by_id)
                    evidence = cited_evidence
                    answer_mode = "interview_analysis"
                    limitations.extend(analysis_scope.get("limitations", []))
                    if unresolved:
                        limitations.append("模型返回了无法定位的证据标记，已从正文移除。")
                    if not evidence:
                        limitations.append("模型未返回可定位的证据标记，研究者需回到资料详情核验原文。")
                except InterviewAnalysisUnavailable as exc:
                    answer_mode = "analysis_unavailable"
                    answer = str(exc)
                    error_code = "LLM_NOT_CONFIGURED"
                    error_message = str(exc)
                    limitations.extend(corpus.scope.get("limitations", []))
                    limitations.append("未将原始检索片段当作分析结论返回")
                except LLMError as exc:
                    answer_mode = "analysis_failed"
                    answer = f"访谈归纳未完成：{exc}"
                    error_code = "LLM_CALL_FAILED"
                    error_message = str(exc)
                    limitations.extend(corpus.scope.get("limitations", []))
                    limitations.append("未将原始检索片段当作分析结论返回")
        elif intent in {"qualitative_analysis", "artifact_generation", "source_processing"} and project_id:
            evidence = search_evidence(
                self.db,
                user_id=self.user_id,
                query=message,
                project_id=project_id,
                selected_source_ids=selected_source_ids,
                limit=8,
            )
            answer_mode = "project_evidence"
            answer = self._evidence_answer("当前项目资料检索结果：", evidence)
            evidence = [item.model_copy(update={"citation_index": index}) for index, item in enumerate(evidence, start=1)]
            limitations.append("AI 候选结果需要人工确认")
        elif intent == "quantitative_analysis":
            answer_mode = "deterministic_tool_required"
            answer = "统计问题需要绑定具体数据集和数据字典。请从项目分析页选择数据集后再执行统计。"
            limitations.append("未执行统计工具，因此没有返回任何数值")
        elif project_id and self._project_scope_requested(message, selected_source_ids):
            project_evidence = search_evidence(
                self.db,
                user_id=self.user_id,
                query=message,
                project_id=project_id,
                selected_source_ids=selected_source_ids,
                limit=8,
            )
            if project_evidence:
                evidence = project_evidence
                answer_mode = "project_evidence"
                answer = self._evidence_answer("当前项目资料检索结果：", evidence)
                evidence = [item.model_copy(update={"citation_index": index}) for index, item in enumerate(evidence, start=1)]
            else:
                answer_mode = "general_guidance"
                answer = await self._general_answer(message, intent, history_text)
        elif project_id:
            answer_mode = "general_guidance"
            answer = await self._general_answer(message, intent, history_text)
        else:
            answer_mode = "general_guidance"
            answer = await self._general_answer(message, intent, history_text)

        return AgentResult(
            intent=intent,
            module=str(route["module"]),
            execution=str(route["execution"]),
            answer_mode=answer_mode,
            answer=answer,
            evidence_ids=[item.evidence_id for item in evidence],
            evidence=evidence,
            limitations=limitations,
            review_status="PENDING" if bool(route["requires_review"]) else "NOT_REQUIRED",
            trace_id=trace_id,
            analysis_scope=analysis_scope,
            error_code=error_code,
            error_message=error_message,
        )

    @staticmethod
    def _project_scope_requested(message: str, selected_source_ids: list[str] | None) -> bool:
        """Do not force the selected project onto an unrelated question."""

        if selected_source_ids:
            return True
        text = (message or "").strip()
        if any(cue in text for cue in _MATERIAL_CUES):
            return True
        # A short keyword-style query (e.g. "青年传承") is treated as a
        # retrieval request; full questions are answered generally instead.
        return len(text) <= 16 and not any(cue in text for cue in _QUESTION_CUES)

    async def _general_answer(self, message: str, intent: str, history_text: str = "") -> str:
        prompt = (
            f"用户本轮问题：{message}\n任务类型：{intent}\n"
            "请优先、直接回答本轮问题；历史对话仅用于理解指代和追问，"
            "不要把当前项目主题或历史内容当作本轮问题的既定前提，也不要虚构来源或研究事实。"
        )
        prompt = _with_history(prompt, history_text)
        if self.llm.enabled:
            try:
                result = await self.llm.generate(
                    system="你是通用型助手，可回答田野调查方法问题，也可回答用户提出的其他一般问题；区分已知事实、设计建议和待验证假设。",
                    user=prompt,
                )
                if result:
                    return result
            except LLMError as exc:
                return f"回答生成未完成：{exc}"
            except Exception:
                logger.exception("general answer generation failed")
        return (
            "可以从问题目标、关键概念、所需证据和不确定之处几个方面展开。\n"
            "如果需要基于上传的资料作答，请明确指出资料范围或选择附件；"
            "当前回答属于通用建议，不代表已经获得了你的实证资料。"
        )

    @staticmethod
    def _evidence_answer(prefix: str, evidence: list[EvidenceItem]) -> str:
        if not evidence:
            return prefix + "没有找到可引用的资料片段。"
        lines = [prefix]
        for index, item in enumerate(evidence, start=1):
            locator = ", ".join(f"{key}={value}" for key, value in item.locator.items())
            source = item.source_title or "资料来源"
            lines.append(f"[{index}] {item.quote}（{source}；{locator or '位置未知'}）")
        return "\n".join(lines)

    @staticmethod
    def _knowledge_evidence(rows: list[object]) -> list[EvidenceItem]:
        result: list[EvidenceItem] = []
        for index, row in enumerate(rows, start=1):
            payload = knowledge_entry_payload(row)  # type: ignore[arg-type]
            result.append(EvidenceItem(evidence_id=f"kb_{payload['entry_id']}", resource_scope=payload["resource_scope"], locator={"source_location": payload["source_location"], "original_id": payload["original_id"]}, quote=payload["content"], review_status=payload["verification_status"], citation_index=index, source_title=payload["title"], file_name=payload["source_location"].split("#", 1)[0]))
        return result
