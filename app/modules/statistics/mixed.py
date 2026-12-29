"""混合方法实证整合（阶段五）。

把两条链真正接起来，而不是把两份结果并排放着：

```
已审核质性主题（阶段四）+ 真实 StatResult（阶段五）
  → 设计类型/时序校验（解释性序列要求定量在前）
  → 模型生成候选联合展示与元推论（只引用真实 id）
  → 服务端逐条核对：质性引用必须已审核且证据有效；定量引用必须属于本次统计分析
  → 冲突原样保留，单侧证据只能进 single_method_findings
```

关键防线在 ``_validate_joint_display`` 与 ``_validate_meta_inferences``：
模型可以写得漂亮，但引用对不上就整条丢弃并记录原因，不让它进入正式成果。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.adapter import LLMAdapter, LLMError
from app.core.config import settings
from app.core.db_models import AnalysisRun, CodingSession, Project, StatResult, DatasetVersion, SourceVersion
from app.modules.statistics.cancellation import JobCancelled
from app.modules.qualitative_coding import service as qualitative_service
from app.modules.qualitative_coding.service import QualitativeError
from app.skills.errors import SkillError
from app.skills.executor import run_skill
from app.skills.loader import load_instructions
from app.skills.registry import enabled_version
from app.skills.schemas.statistical import MixedMethodsIntegrationOutput

SKILL_ID = "wenye-mixed-methods"
OUTPUT_CONTRACT = "mixed_methods_integration_output"
# 结构不合规时的最大调用次数（1 次首答 + 1 次纠正重试），用于钉住模型预算。
_MAX_CONTRACT_ATTEMPTS = 2

DESIGN_LABELS = {
    "convergent": "汇聚式（QUAL + QUAN）",
    "explanatory_sequential": "解释性序列（QUAN → qual）",
    "exploratory_sequential": "探索性序列（qual → QUAN）",
    "complex": "复杂/多阶段设计",
}
STRATEGY_LABELS = {"merging": "结果层并置（merging）", "connecting": "链间连接（connecting）", "embedding": "嵌入（embedding）"}

_SYSTEM = """
你是混合方法整合助手。你拿到的是两侧**已完成**的分析结果：
一侧是已通过人工审核的质性主题（带主题键、支撑编码、厚描与反例），
另一侧是真实计算的统计结果 StatResult（带 stat_result_id 与数值）。

硬性规则：
1. 只能引用给定清单里真实存在的 theme_key 与 stat_result_id，不得自造 id，也不得杜撰数值。
2. 每一行联合展示必须至少有一侧证据；判为 convergent 必须两侧都有证据。
3. relation 只能是 convergent / complementary / divergent / insufficient 之一。
   冲突就是 divergent，不得自动改写成「基本一致」，要写清可能的来源。
4. 元推论每条必须同时引用质性 theme_key 与定量 stat_result_id；只有一侧的写进
   single_method_findings，不要放进 meta_inferences。
5. 不得把质性编码出现次数解释为总体比例或人群支持率。
6. 不得声称「三角互证提高了效度」，除非写明在哪一环节如何互证。
7. 只输出一个 JSON 对象，不要 Markdown 代码块。
8. 严格按下面的 JSON 结构输出，字段名与枚举值原样照抄，不得增删字段、不得把枚举
   翻译成中文。

输出结构（字段名一律用英文，括号内是允许值）：

```
{
  "design_type": "convergent | explanatory_sequential | exploratory_sequential | complex",
  "integration_strategy": "merging | connecting | embedding",
  "integration_points": [
    {
      "when": "sampling | analysis | interpretation",
      "strategy": "merging | connecting | embedding",
      "qualitative_element": "文字",
      "quantitative_element": "文字",
      "rationale": "文字"
    }
  ],
  "joint_display": [
    {
      "joint_key": "共同问题（简短）",
      "research_question": "文字",
      "qualitative_refs": ["theme_key"],
      "quantitative_refs": ["stat_result_id"],
      "relation": "convergent | complementary | divergent | insufficient",
      "comparison_note": "文字",
      "sample_relation": "文字",
      "numeric_anchor": "只能引用给定结果里出现过的数字"
    }
  ],
  "meta_inferences": [
    {
      "statement": "文字",
      "qualitative_refs": ["theme_key"],
      "quantitative_refs": ["stat_result_id"],
      "confidence": "low | moderate | high"
    }
  ],
  "conflicts": ["文字"],
  "single_method_findings": ["文字"],
  "gaps": ["文字"],
  "design_notes": ["文字"]
}
```
""".strip()


class MixedError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 400, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.detail = detail or {}


def _owned_project(db: Session, project_id: str, user_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise MixedError("PROJECT_FORBIDDEN", "项目不存在或无权访问", status_code=404)
    return project


def _qualitative_payload(db: Session, *, session_id: str, user_id: str) -> dict[str, Any]:
    run = db.get(AnalysisRun, session_id)
    if run:
        from app.modules.qualitative_coding.conversation import checked_codes
        _owned_project(db, run.project_id, user_id)
        out = run.output_json or {}
        if (run.analysis_type != "qualitative" or not run.skill_run_id or run.review_status != "APPROVED"
                or out.get("needs_integration") or not out.get("skill_output")):
            raise MixedError("QUAL_REVIEW", "请先完成访谈编码、整合与人工审核。", status_code=409)
        try:
            codes = {c["code_id"]: c for c in checked_codes(db, run) if c.get("review_status") != "REJECTED"}
        except (ValueError, KeyError) as exc:
            raise MixedError("QUAL_INVALID", "编码原文已变化或证据缺失，请重新核验。") from exc
        approved, excluded = [], []
        for index, finding in enumerate(out.get("core_findings") or [], 1):
            refs = finding.get("open_code_ids") or []
            if not refs or not set(refs) <= codes.keys() or not finding.get("title"):
                excluded.append(dict(theme_key=f"T{index}", reason="缺少有效编码"))
                continue
            evidence = [{k: codes[key].get(k) for k in (
                "file_name", "locator", "segment_id", "source_version_id", "raw_quote", "code_id", "initial_concept"
            )} for key in refs]
            approved.append(dict(theme_key=f"T{index}", name=finding["title"], summary=finding.get("detail"),
                                 review_status="APPROVED", evidence=evidence))
        return dict(session=run, session_payload={"source_version_ids": run.input_versions},
                    themes=approved, excluded_themes=excluded)
    try:
        session = qualitative_service.get_session(db, session_id, user_id)
    except QualitativeError as exc:
        raise MixedError(exc.code, exc.message, status_code=exc.status_code) from exc
    themes = qualitative_service.list_themes(db, session_id, user_id)
    valid_codes = qualitative_service.valid_supporting_entry_keys(db, session)
    approved: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    entries = qualitative_service.list_entries(db, session_id, user_id)
    for theme in themes:
        if theme.get("review_status") != "APPROVED":
            excluded.append({"theme_key": theme.get("theme_key"), "reason": f"主题未审核通过（{theme.get('review_status')}）"})
            continue
        issues = qualitative_service.theme_evidence_issues(db, theme, session, valid_codes)
        if issues:
            excluded.append({"theme_key": theme.get("theme_key"), "reason": "；".join(issues)})
            continue
        theme["evidence"] = [
            dict(raw_quote=e["edited_quote"] or e["quote"], initial_concept=e["edited_code_key"] or e["code_key"],
                 segment_id=e["segment_id"], source_version_id=e["source_version_id"],
                 file_name=db.get(SourceVersion, e["source_version_id"]).file_name)
            for e in entries if e["review_status"] in {"ACCEPTED", "EDITED"}
            and (e["edited_code_key"] or e["code_key"]) in theme.get("supporting_codes", [])
        ]
        approved.append(theme)
    return {
        "session": session,
        "session_payload": qualitative_service.session_payload(db, session),
        "themes": approved,
        "excluded_themes": excluded,
        "valid_codes": sorted(valid_codes),
    }


def _statistical_payload(db: Session, *, run_id: str, user_id: str) -> tuple[AnalysisRun, list[dict[str, Any]]]:
    run = db.get(AnalysisRun, run_id)
    if run is None or run.analysis_type != "statistical":
        raise MixedError("STAT_ANALYSIS_NOT_FOUND", "统计分析运行不存在", status_code=404)
    project = db.get(Project, run.project_id)
    if project is None or project.owner_user_id != user_id:
        raise MixedError("STAT_ANALYSIS_FORBIDDEN", "无权访问该统计分析", status_code=403)
    if run.review_status != "ACCEPTED":
        raise MixedError("STAT_ANALYSIS_NOT_REVIEWED", "统计分析尚未人工审核，不能作为混合方法证据", status_code=409)
    rows = db.scalars(select(StatResult).where(StatResult.analysis_run_id == run_id).order_by(StatResult.stat_result_id)).all()
    from .questionnaire import _step_sentence
    facts: list[dict[str, Any]] = []
    for row in rows:
        values = row.values or {}
        dataset = db.get(DatasetVersion, row.dataset_version_id)
        if (not dataset or dataset.project_id != run.project_id or
                (row.dataset_hash and dataset.data_hash and row.dataset_hash != dataset.data_hash)):
            raise MixedError("STAT_SOURCE", "统计数据集与项目不匹配。")
        if values.get("status", "completed") != "completed" or not values.get("result"):
            continue
        source = db.get(SourceVersion, dataset.source_version_id)
        if not source:
            raise MixedError("STAT_SOURCE", "问卷来源版本已失效，请重新选择统计成果。")
        facts.append({
            "source_version_id": dataset.source_version_id,
            "file_name": source.file_name,
            "variables": (row.query_params or {}).get("variables") or [
                v for k, v in (row.query_params or {}).items()
                if k in {"group", "outcome", "x", "y", "dependent", "independent"} and isinstance(v, str)
            ] + list((row.query_params or {}).get("predictors") or []),
            "summary": _step_sentence({"method": row.method, "result": values}),
            "denominator": row.denominator_definition,
            "stat_result_id": row.stat_result_id,
            "method": row.method,
            "label": values.get("label"),
            "step_id": (row.query_params or {}).get("step_id"),
            "effective_n": row.effective_n,
            "result": values.get("result"),
            "effect_sizes": values.get("effect_sizes"),
        })
    return run, facts


def _check_design_timing(design_type: str, session: CodingSession, stat_run: AnalysisRun) -> list[str]:
    """时序硬校验：解释性序列必须定量在前，探索性序列必须质性在前。"""

    notes: list[str] = []
    qual_time = session.created_at
    stat_time = stat_run.created_at
    if qual_time is None or stat_time is None:
        return ["无法读取两侧创建时间，时序未校验"]
    if design_type == "explanatory_sequential":
        if stat_time > qual_time:
            raise MixedError(
                "DESIGN_TIMING_CONFLICT",
                "解释性序列要求先完成定量分析、再以质性解释；当前质性会话早于统计分析，时序不成立。",
                status_code=409,
                detail={"qual_created_at": qual_time.isoformat(), "stat_created_at": stat_time.isoformat()},
            )
        notes.append("时序校验通过：定量分析早于质性会话，符合解释性序列。")
    elif design_type == "exploratory_sequential":
        if qual_time > stat_time:
            raise MixedError(
                "DESIGN_TIMING_CONFLICT",
                "探索性序列要求先完成质性探索、再用定量检验；当前统计分析早于质性会话，时序不成立。",
                status_code=409,
                detail={"qual_created_at": qual_time.isoformat(), "stat_created_at": stat_time.isoformat()},
            )
        notes.append("时序校验通过：质性会话早于统计分析，符合探索性序列。")
    else:
        notes.append("汇聚式/复杂设计不要求严格先后，但仍要求两侧各自完成。")
    return notes


def _build_prompt(
    *,
    instructions: str,
    design_type: str,
    strategy: str,
    research_question: str,
    themes: list[dict[str, Any]],
    excluded: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    session_summary: dict[str, Any],
) -> tuple[str, str]:
    theme_block = [
        {
            "theme_key": t.get("theme_key"),
            "name": t.get("name"),
            "summary": t.get("summary"),
            "thick_description": t.get("thick_description"),
            "supporting_codes": t.get("supporting_codes"),
            "coverage_source_ids": t.get("coverage_source_ids"),
            "counter_examples": [{"quote": c.get("quote", "")[:200]} for c in (t.get("counter_examples") or [])][:2],
            "review_status": t.get("review_status"),
        }
        for t in themes
    ]
    user = json.dumps(
        {
            "research_question": research_question,
            "design_type": design_type,
            "integration_strategy": strategy,
            "qualitative_scope": {
                "source_count": len(session_summary.get("source_version_ids") or []),
                "theme_count": len(themes),
                "approved_only": True,
            },
            "qualitative_themes": theme_block,
            "excluded_themes": excluded,
            "quantitative_results": facts,
            "output_contract": OUTPUT_CONTRACT,
        },
        ensure_ascii=False,
        indent=2,
    )
    instructions = instructions.split("# 第二部分：实证整合")[-1]
    return f"{_SYSTEM}\n\n方法学指令（Skill 正文）：\n{instructions[:8000]}", user


def _validate_joint_display(
    payload: MixedMethodsIntegrationOutput,
    *,
    theme_keys: set[str],
    stat_ids: set[str],
    allowed_numbers: list[float],
) -> tuple[list[dict[str, Any]], list[str]]:
    from app.modules.statistics.service import _ground_interpretation

    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    for row in payload.joint_display:
        qual = [key for key in row.qualitative_refs if key in theme_keys]
        quant = [key for key in row.quantitative_refs if key in stat_ids]
        unknown_qual = [key for key in row.qualitative_refs if key not in theme_keys]
        unknown_quant = [key for key in row.quantitative_refs if key not in stat_ids]
        if unknown_qual:
            problems.append(f"行 {row.joint_key} 引用了不存在的主题：{', '.join(unknown_qual)}")
        if unknown_quant:
            problems.append(f"行 {row.joint_key} 引用了不存在的 StatResult：{', '.join(unknown_quant)}")
        if not qual and not quant:
            problems.append(f"行 {row.joint_key} 两侧证据都无效，已丢弃")
            continue
        relation = row.relation
        if relation == "convergent" and not (qual and quant):
            relation = "insufficient"
            problems.append(f"行 {row.joint_key} 缺一侧证据，convergent 已降为 insufficient")
        numeric_issues = _ground_interpretation(row.numeric_anchor, allowed_numbers) if row.numeric_anchor else []
        if numeric_issues:
            problems.append(f"行 {row.joint_key} 的数值锚点无依据：{numeric_issues[0]}")
        rows.append({
            "joint_key": row.joint_key,
            "research_question": row.research_question,
            "qualitative_refs": qual,
            "quantitative_refs": quant,
            "relation": relation,
            "comparison_note": row.comparison_note,
            "sample_relation": row.sample_relation,
            "numeric_anchor": row.numeric_anchor,
        })
    return rows, problems


def _validate_meta_inferences(
    meta_inferences: list[dict[str, Any]],
    *,
    theme_keys: set[str],
    stat_ids: set[str],
    allowed_numbers: list[float],
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    from app.modules.statistics.service import _ground_interpretation

    valid: list[dict[str, Any]] = []
    problems: list[str] = []
    single_sided: list[dict[str, Any]] = []
    for item in meta_inferences:
        statement = str(item.get("statement") or "").strip()
        qual = [str(key) for key in (item.get("qualitative_refs") or []) if str(key) in theme_keys]
        quant = [str(key) for key in (item.get("quantitative_refs") or []) if str(key) in stat_ids]
        if not statement:
            problems.append("元推论缺少陈述，已丢弃")
            continue
        if qual and not quant:
            single_sided.append({"statement": statement, "side": "qualitative", "refs": qual})
            problems.append("仅含质性证据的推论已移入单方法发现")
            continue
        if quant and not qual:
            single_sided.append({"statement": statement, "side": "quantitative", "refs": quant})
            problems.append("仅含定量证据的推论已移入单方法发现")
            continue
        if not qual and not quant:
            problems.append("元推论未引用任何有效证据，已丢弃")
            continue
        numeric_issues = _ground_interpretation(statement, allowed_numbers)
        if numeric_issues:
            problems.append(f"元推论含无依据数值（{numeric_issues[0]}），已丢弃")
            continue
        confidence = str(item.get("confidence") or "low")
        if confidence not in {"low", "moderate", "high"}:
            confidence = "low"
        valid.append({"statement": statement, "qualitative_refs": qual, "quantitative_refs": quant, "confidence": confidence})
    return valid, problems, single_sided


def _collect_numbers(value: Any, out: list[float]) -> None:
    import math

    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        number = float(value)
        if math.isfinite(number):
            out.append(number)
        return
    if isinstance(value, dict):
        for item in value.values():
            _collect_numbers(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_numbers(item, out)


async def integrate(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    payload: dict[str, Any],
    usage_recorder: Any = None,
    progress: Any = None,
    is_cancelled: Any = None,
) -> AnalysisRun:
    """把已审核质性主题与真实统计结果整合成联合展示与元推论。

    ``progress`` / ``is_cancelled`` 供异步任务使用：模型调用是最贵的一步，取消
    必须在调用前、以及拿到结果落库前各查一次，避免「用户已取消仍在烧额度」。
    """

    def _phase(name: str, percent: int) -> None:
        if progress is not None:
            progress(name, percent)

    def _ensure_alive() -> None:
        if is_cancelled is not None and is_cancelled():
            raise JobCancelled("任务已被取消")

    _phase("loading_sources", 10)
    project = _owned_project(db, project_id, user_id)
    design_type = str(payload.get("design_type") or "convergent")
    strategy = str(payload.get("integration_strategy") or "merging")
    session_id = str(payload.get("qualitative_session_id") or "")
    stat_run_id = str(payload.get("quantitative_analysis_run_id") or "")
    if not session_id or not stat_run_id:
        raise MixedError("MIXED_INPUT_INCOMPLETE", "混合方法整合需要质性会话与统计分析各一个")

    qual = _qualitative_payload(db, session_id=session_id, user_id=user_id)
    session = qual["session"]
    if not qual["themes"]:
        raise MixedError(
            "NO_APPROVED_THEMES",
            "该质性会话没有通过审核且证据有效的主题；混合方法整合只能使用已审核主题。",
            status_code=409,
            detail={"excluded": qual["excluded_themes"][:10]},
        )
    stat_run, facts = _statistical_payload(db, run_id=stat_run_id, user_id=user_id)
    if session.project_id != project_id or stat_run.project_id != project_id:
        raise MixedError("PROJECT_MISMATCH", "两侧成果必须来自当前项目。")
    if not facts:
        raise MixedError("NO_STAT_RESULTS", "该统计分析没有可用的 StatResult", status_code=409)
    timing_notes = _check_design_timing(design_type, session, stat_run)

    try:
        record = enabled_version(db, SKILL_ID)
    except SkillError as exc:
        # 不写死版本号：同一 Skill 会持续升级（1.0 → 1.1 → 1.2），提示语跟着版本
        # 走只会过期，反而误导管理员去找一个已经下架的版本。
        raise MixedError(
            "SKILL_NOT_ENABLED",
            f"混合方法 Skill（{SKILL_ID}）尚未启用，请由管理员在后台启用当前版本后再整合",
            status_code=409,
        ) from exc
    from . import mixed_chat
    context = None
    if payload.get("plan_id") or isinstance(session, AnalysisRun):
        context = mixed_chat.prepare(db, user_id, project_id, payload, qual, stat_run, facts, executing=True)
    else:
        # The original coding-session API also sends derived evidence to a model.
        if payload.get("supplements"):
            raise MixedError("PLAN_REQUIRED", "添加补充资料后请先确认综合分析计划。")
        access = mixed_chat.selection(db, project_id, payload, qual, stat_run, facts)
        mixed_chat.require_access(access)
        if not settings.external_calls_enabled:
            raise MixedError("MIXED_PERMISSION", "外部模型调用未开启，请联系管理员。", status_code=409)
    _phase("calling_model", 40)
    _ensure_alive()
    instructions = load_instructions(record)
    adapter = LLMAdapter(usage_recorder=usage_recorder)
    if not adapter.enabled:
        raise MixedError("LLM_NOT_CONFIGURED", "未配置模型服务，暂时无法生成混合方法整合", status_code=503)

    system, user_prompt = _build_prompt(
        instructions=instructions,
        design_type=design_type,
        strategy=strategy,
        research_question=str(payload.get("research_question") or project.topic or project.name or ""),
        themes=qual["themes"],
        excluded=qual["excluded_themes"],
        facts=facts,
        session_summary={"source_version_ids": mixed_chat.theme_versions(qual["themes"])},
    )
    if context:
        system += mixed_chat.RULES
        user_prompt += mixed_chat.instructions(context)
    # 契约失败允许一次纠正重试：把校验错误原样回喂，要求按结构重写。
    # 上限固定为 2 次调用，避免模型反复试错把额度耗光；调用次数写进结果便于追溯。
    parsed: MixedMethodsIntegrationOutput | None = None
    contract_errors: list[str] = []
    attempts = 0
    prompt = user_prompt
    while attempts < _MAX_CONTRACT_ATTEMPTS and parsed is None:
        attempts += 1
        _ensure_alive()
        if attempts > 1:
            db.expire_all()
            mixed_chat.require_access(mixed_chat.permissions(db, user_id, project_id, payload))
        try:
            raw = await adapter.generate(system=system, user=prompt, response_format="json_object", max_tokens=settings.llm_extraction_max_tokens)
        except LLMError as exc:
            raise MixedError("LLM_CALL_FAILED", str(exc), status_code=503) from exc
        if not raw:
            raise MixedError("LLM_EMPTY", "模型未返回内容", status_code=503)
        if getattr(adapter, "last_finish_reason", "") == "length":
            raise MixedError("LLM_OUTPUT_TRUNCATED", "模型输出被截断，本次整合作废", status_code=503)
        try:
            candidate = MixedMethodsIntegrationOutput(**json.loads(raw))
            if context:
                mixed_chat.verify(candidate, payload, qual["themes"], facts)
            parsed = candidate
        except Exception as exc:  # noqa: BLE001
            contract_errors.append(str(exc)[:800])
            if attempts >= _MAX_CONTRACT_ATTEMPTS:
                break
            prompt = (
                f"{user_prompt}\n\n上一次输出未通过结构校验，请严格按 schema 重写，"
                f"保留内容但修正字段与枚举值：\n{contract_errors[-1]}"
            )
    if parsed is None:
        raise MixedError(
            "LLM_CONTRACT_INVALID",
            f"模型输出未通过契约（已尝试 {attempts} 次）：{contract_errors[-1] if contract_errors else ''}",
            status_code=503,
            detail={"attempts": attempts, "issues": contract_errors},
        )

    _ensure_alive()
    _phase("verifying", 80)
    theme_keys = {str(t.get("theme_key")) for t in qual["themes"]}
    stat_ids = {str(f.get("stat_result_id")) for f in facts}
    allowed: list[float] = []
    _collect_numbers(facts, allowed)
    allowed.extend([0.05, 0.01, 0.001, 0.95, 95, 1.0, 0.0])

    rows, row_problems = _validate_joint_display(parsed, theme_keys=theme_keys, stat_ids=stat_ids, allowed_numbers=allowed)
    meta, meta_problems, single_sided = _validate_meta_inferences(parsed.meta_inferences, theme_keys=theme_keys, stat_ids=stat_ids, allowed_numbers=allowed)
    if not rows and not meta:
        raise MixedError(
            "INTEGRATION_UNGROUNDED",
            "模型给出的联合展示与元推论都没有通过证据核对，本次整合未保存。",
            status_code=503,
            detail={"issues": (row_problems + meta_problems)[:12]},
        )

    conflicts = [str(item) for item in parsed.conflicts if str(item).strip()]
    gap_items = [str(item) for item in parsed.gaps if str(item).strip()]
    single_findings = [{"statement": item["statement"], "side": item["side"], "refs": item["refs"]} for item in single_sided]
    for item in ([] if context else parsed.single_method_findings):
        if str(item).strip():
            single_findings.append({"statement": str(item).strip(), "side": "unspecified", "refs": []})
    divergent_rows = [row for row in rows if row["relation"] == "divergent"]
    if divergent_rows and not conflicts:
        conflicts = [f"行 {row['joint_key']} 两侧方向不一致，原因待查" for row in divergent_rows]
    # 冲突行的元推论不能标 high
    for item in meta:
        if item["confidence"] == "high" and any(
            set(item["qualitative_refs"]) & set(row["qualitative_refs"]) for row in divergent_rows
        ):
            item["confidence"] = "moderate"
            meta_problems.append("存在未消解冲突的行，相关元推论置信度已下调为 moderate")

    execution = None
    if not context:
        mixed_chat.require_access(mixed_chat.permissions(db, user_id, project_id, payload))
    if context:
        db.expire_all()
        latest = mixed_chat.inputs(db, user_id, payload)
        context = mixed_chat.prepare(db, user_id, project_id, payload, *latest, executing=True)
        execution = mixed_chat.authorize(db, context, raw)
    output = {
        **(context["metadata"] if context else {}),
        "status": "completed",
        "analysis_mode": "mixed_methods",
        "research_question": str(payload.get("research_question") or ""),
        "design_type": design_type,
        "design_label": DESIGN_LABELS.get(design_type, design_type),
        "integration_strategy": strategy,
        "strategy_label": STRATEGY_LABELS.get(strategy, strategy),
        "qualitative": {
            "session_id": session_id,
            "theme_count": len(qual["themes"]),
            "themes": [
                {"theme_key": t.get("theme_key"), "name": t.get("name"), "summary": t.get("summary"), "review_status": t.get("review_status"), "evidence": t.get("evidence", [])}
                for t in qual["themes"]
            ],
            "excluded_themes": qual["excluded_themes"],
        },
        "quantitative": {
            "analysis_run_id": stat_run_id,
            "stat_result_ids": [f["stat_result_id"] for f in facts],
            "results": facts,
        },
        "integration_points": [item.model_dump() for item in parsed.integration_points],
        "joint_display": rows,
        "meta_inferences": meta,
        "conflicts": conflicts,
        "single_method_findings": single_findings,
        "gaps": gap_items,
        "design_notes": [*timing_notes, *[str(n) for n in parsed.design_notes]],
        "verification": {
            "theme_refs_checked": len(theme_keys),
            "stat_refs_checked": len(stat_ids),
            "row_problems": row_problems,
            "meta_problems": meta_problems,
            "relation_counts": {
                "convergent": sum(1 for r in rows if r["relation"] == "convergent"),
                "complementary": sum(1 for r in rows if r["relation"] == "complementary"),
                "divergent": len(divergent_rows),
                "insufficient": sum(1 for r in rows if r["relation"] == "insufficient"),
            },
        },
        "limitations": [
            "质性编码频次只描述本批资料，不能当作总体比例。",
            "只有被引用且在两侧都成立的推论才列为元推论；单侧证据已单列。",
            "冲突未被自动消解，需研究者判断原因。",
        ],
        "skill": {"skill_id": SKILL_ID, "skill_version": record.version, "contract_attempts": attempts},
        "review_status": "PENDING",
    }
    run = AnalysisRun(
        analysis_run_id=f"ar_{uuid4().hex[:12]}",
        project_id=project_id,
        analysis_type="mixed_methods",
        parent_analysis_id=payload.get("parent_id") or None,
        input_versions=[session_id, stat_run_id, *(context["versions"] if context else [])],
        method=f"{design_type}/{strategy}",
        parameters={"design_type": design_type, "integration_strategy": strategy, "qualitative_session_id": session_id, "quantitative_analysis_run_id": stat_run_id},
        output_json=output,
        review_status="PENDING",
        skill_run_id=execution.skill_run_id if execution else None,
    )
    db.add(run)
    if execution:
        db.flush()
        execution.analysis_run_id = run.analysis_run_id
    if context:
        mixed_chat.complete(db, context, run)
    db.commit()
    db.refresh(run)
    _phase("completed", 100)
    return run


def list_integrations(db: Session, *, user_id: str, project_id: str) -> list[dict[str, Any]]:
    _owned_project(db, project_id, user_id)
    rows = db.scalars(
        select(AnalysisRun).where(AnalysisRun.project_id == project_id, AnalysisRun.analysis_type == "mixed_methods").order_by(AnalysisRun.created_at.desc())
    ).all()
    return [_payload(row) for row in rows]


def _payload(run: AnalysisRun) -> dict[str, Any]:
    return {
        "analysis_run_id": run.analysis_run_id,
        "project_id": run.project_id,
        "analysis_type": run.analysis_type,
        "review_status": run.review_status,
        "method": run.method,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "output": run.output_json,
    }


def review_integration(db: Session, *, user_id: str, run_id: str, decision: str, note: str = "") -> dict[str, Any]:
    run = db.get(AnalysisRun, run_id)
    if run is None or run.analysis_type != "mixed_methods":
        raise MixedError("INTEGRATION_NOT_FOUND", "整合结果不存在", status_code=404)
    _owned_project(db, run.project_id, user_id)
    if decision not in {"ACCEPTED", "REJECTED", "NEEDS_REVISION"}:
        raise MixedError("REVIEW_DECISION_INVALID", "审核结论只支持 ACCEPTED / REJECTED / NEEDS_REVISION")
    output = dict(run.output_json or {})
    if decision == "ACCEPTED" and output.get("integration_version"):
        from .mixed_chat import check_run
        check_run(db, user_id, run)
    output["review_status"] = decision
    output["review"] = {"decision": decision, "note": note, "reviewed_at": datetime.utcnow().isoformat(), "reviewed_by": user_id}
    output["review_log"] = [*output.get("review_log", []), output["review"]]
    run.output_json = output
    run.review_status = decision
    db.commit()
    db.refresh(run)
    return _payload(run)


def export_markdown(db: Session, *, user_id: str, run_id: str, draft: bool = False) -> tuple[str, str]:
    run = db.get(AnalysisRun, run_id)
    if run is None or run.analysis_type != "mixed_methods":
        raise MixedError("INTEGRATION_NOT_FOUND", "整合结果不存在", status_code=404)
    project = _owned_project(db, run.project_id, user_id)
    if not draft and run.review_status != "ACCEPTED":
        raise MixedError("EXPORT_REQUIRES_REVIEW", "正式导出前需人工审核", status_code=409)
    if not draft:
        from .mixed_chat import check_export
        check_export(db, run)
    output = run.output_json or {}
    def cell(value):
        return str(value or "—").replace("|", r"\|").replace("\n", " ").replace("\r", "")

    themes = {t["theme_key"]: t for t in output["qualitative"]["themes"]}
    stats = {f["stat_result_id"]: f for f in output["quantitative"]["results"]}
    relations = dict(convergent="一致", complementary="互补", divergent="矛盾", insufficient="不可比较或不足")
    confidence = dict(high="高", moderate="中", low="低")

    def references(item):
        qualitative = "、".join(themes[k]["name"] for k in item["qualitative_refs"] if k in themes)
        quantitative = "；".join(stats[k].get("summary") or stats[k].get("label") or "统计结果"
                                 for k in item["quantitative_refs"] if k in stats)
        return cell(qualitative), cell(quantitative)

    lines = [
        f"# 混合方法整合报告：{project.name}",
        "",
        f"> 设计：{output.get('design_label')}｜整合策略：{output.get('strategy_label')}",
        f"> 研究问题：{cell(output.get('research_question'))}",
        f"> 质性主题 {len(themes)} 个，统计结果 {len(stats)} 项。分析{'已审核' if run.review_status == 'ACCEPTED' else '尚未审核通过'}。",
        *(["> 本文是成果中心归档的**草稿快照**，报告须另行审核。", ""] if draft else []),
        "",
        "## 联合展示",
        "",
        "| 共同问题 | 质性证据 | 定量证据 | 关系 | 说明 |",
        "|---|---|---|---|---|",
    ]
    used = set()
    for row in output.get("joint_display") or []:
        q, n = references(row)
        used.update(row["qualitative_refs"])
        lines.append(f"| {cell(row['joint_key'])} | {q} | {n} | {relations.get(row['relation'], '待核验')} | "
                     f"{cell(row['comparison_note'])} {cell(row.get('sample_relation'))} |")
    lines += ["", "## 元推论", ""]
    if not output.get("meta_inferences"):
        lines.append("本次没有通过双侧核验的综合发现。")
    for item in output.get("meta_inferences") or []:
        q, n = references(item)
        lines.append(f"- {item['statement']}（质性依据：{q}；统计依据：{n}；置信度：{confidence.get(item['confidence'], '待核验')}）")
    lines += ["", "## 来源与核验", ""]
    for key, theme in themes.items():
        if key not in used:
            continue
        lines.append(f"- {theme['name']}")
        seen = set()
        for ref in theme.get("evidence", []):
            loc = ref.get("locator") or {}
            source = " ".join(str(v) for v in (ref.get("file_name"), loc.get("page"), loc.get("row_id")) if v)
            if source and source not in seen:
                lines.append(f"  - {source}")
                seen.add(source)
    for fact in stats.values():
        if fact.get("summary"):
            lines.append(f"- {fact['file_name']} · {fact['summary']}。{fact.get('denominator') or ''}")
    for item in output.get("supplements", []):
        lines.append(f"- {item['file_name']}（背景资料）")
    if output.get("conflicts"):
        lines += ["", "## 冲突（未自动消解）", ""]
        for item in output["conflicts"]:
            lines.append(f"- {item}")
    if output.get("single_method_findings"):
        lines += ["", "## 单方法发现（不作为整合结论）", ""]
        for item in output["single_method_findings"]:
            side = {"qualitative": "质性", "quantitative": "定量"}.get(item.get("side"), "未指定")
            lines.append(f"- [{side}] {item.get('statement')}")
    if output.get("gaps"):
        lines += ["", "## 缺口", ""]
        for item in output["gaps"]:
            lines.append(f"- {item}")
    lines += ["", "## 限制", ""]
    for item in output.get("limitations") or []:
        lines.append(f"- {item}")
    lines += ["", "> 编码频次不得当作总体比例；冲突保留原样，需研究者判断。"]
    return "\n".join(lines), f"{project.name}_混合方法整合_{run.analysis_run_id}.md"
