"""质性编码的模型生成引擎（阶段四）。

复用设计工作室的同一套链路：``run_skill``（validate → execute）+ ``LLMAdapter``
+ 契约自检/自修复 + 证据 grounding。与 ``studio.generate_design`` 的区别在于：

- 输入是**已授权转写文本**（优先人工校订审核通过的转写稿），不是自由文本；
- 输出先做 grounding 校验：每条编码的 quote 必须在对应 segment 中定位；
- 长资料分窗处理，记录实际分析窗口与未覆盖范围，不截断原文冒充全文分析。
"""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session
from pydantic import ValidationError

from app.agent.adapter import LLMAdapter, LLMError
from app.core.config import settings
from app.modules.m1_research_design.studio import (
    _contract_schema,
    _pretty_json,
    _raw_contract_problems,
)
from app.modules.qualitative_coding.service import (
    QualitativeError,
    get_or_create_codebook,
    get_session,
    list_entries,
    list_memos,
    list_themes,
    merge_codebook_definitions,
    persist_generated,
    record_analysis_scope,
    resolve_transcript_versions,
    transcript_text_for_llm,
)
from app.skills.errors import SkillError
from app.skills.executor import run_skill
from app.skills.loader import load_instructions
from app.skills.registry import enabled_version

SKILL_ID = "wenye-qualitative-coding"
OUTPUT_CONTRACT = "qualitative_coding_output"

_SYSTEM_SUFFIX = """
【输出要求】
1. 只返回一个 JSON 对象，不要 Markdown 代码块、不要任何解释文字。
2. 严格使用下述输出契约的字段名，不要新增字段，不要省略必填字段。
3. 每条编码建议（assignments）必须带 segment_id、quote、理由；转写稿必须有时间定位，文档仅按原文位置定位。quote 必须
   逐字来自下面的转写文本，不得改写、不得拼凑、不得虚构。
4. 无独立第二编码者时 agreement_status 必须为 "not_assessed"，不得计算编码者间一致性。
5. saturation_status 默认 "not_assessed"，不要宣称理论饱和。
6. review_status 固定填 "PENDING"。
7. 主题是解释性主张而非类别标签；每个主题记录支持代码、覆盖资料、反例与厚描。
8. 提问、提纲、整理说明、研究者摘要、纯脱敏占位不作为回答。无法确认说话人时须注明身份未核实，不得归为受访者。
""".strip()

# 三种方法取向的差异化执行流程。仅切换 method_orientation 名称是不够的：
# 每种方法在「编码对象、代码形态、分析步骤、结论形态、memos 必记内容」上有实际
# 不同的流程，模型须按对应流程执行，不得混用方法术语。
METHOD_PROTOCOLS: dict[str, dict[str, str]] = {
    "thematic_analysis": {
        "name": "主题分析（默认）",
        "object": "编码资料中的意义与反复出现的模式（semantic / latent）",
        "code_form": "名词性或短语句义码，贴合受访者表达",
        "steps": (
            "①通读全文并做initial coding（开放、贴近原文）；"
            "②在 code_definitions 中给出每码的定义/纳入/排除与相近码区别；"
            "③归并为候选主题，写 clear 的 summary 与 thick_description；"
            "④为每个主题主动检索反例写入 counter_examples；"
            "⑤记录主题间 relations 与 coverage_source_ids。"
        ),
        "conclusion": "解释性主张（主题），保留语义丰富度与反例张力",
        "memo": "主题分析备忘录：编码归纳与主题命名/合并的判断依据",
    },
    "constructivist_grounded_theory": {
        "name": "建构主义扎根理论",
        "object": "编码行动、过程与互动（gerunds / 过程性），关注『人们在做什么、如何应对』",
        "code_form": "动名词短语（如『权衡选择』『寻求帮助』），突出过程与行动",
        "steps": (
            "②focused coding：持续比较初始行动码，发展聚焦码、属性与维度；"
            "③比较过程条件、互动与后果，形成有边界的暂定解释；"
            "③selective coding：围绕一个核心过程线索统领，形成过程性理论线索；"
            "④在 memos 中记录理论抽样与概念发展的决定；"
            "⑤反例用于界定概念的边界条件。"
        ),
        "conclusion": "过程性理论线索（概念间关系与条件），不是静态主题清单",
        "memo": "记录初始编码、聚焦编码、持续比较与理论抽样决定",
    },
    "framework_analysis": {
        "name": "框架分析",
        "object": "把资料系统映射到预先设定的分析框架（矩阵单元格）",
        "code_form": "框架维度的单元格标签，须对应预设框架的轴/维度",
        "steps": (
            "①先确认已提供预设框架（来自 codebook/研究问题）；若未提供则在 memos 注明"
            "『框架未给定』，不得以演绎之名自造框架；"
            "②按框架逐维度对每段资料做索引（indexing），code_key 对应框架单元格；"
            "③整理框架矩阵：每个单元格汇总支持证据与反例；"
            "④在 thick_description 中说明单元格内/单元格间的模式；"
            "⑤coverage_source_ids 标明框架覆盖的资料。"
        ),
        "conclusion": "框架矩阵结论（维度×单元格的系统对比），不宣称涌现理论",
        "memo": "框架分析备忘录：预设框架来源、索引规则与矩阵归并决定",
    },
}


def _method_protocol_block(method_orientation: str) -> str:
    """按方法取向生成专属执行流程块，保证三种方法流程实际不同。"""
    proto = METHOD_PROTOCOLS.get(method_orientation, METHOD_PROTOCOLS["thematic_analysis"])
    return (
        f"【本次方法取向的专属执行流程：{proto['name']}】\n"
        f"- 编码对象：{proto['object']}\n"
        f"- 代码形态：{proto['code_form']}\n"
        f"- 执行步骤：{proto['steps']}\n"
        f"- 结论形态：{proto['conclusion']}\n"
        f"- 备忘录必记：{proto['memo']}\n"
        f"严格按上述流程执行，不要把其它方法的术语或结论形态混入本次输出。"
    )


def _require_enabled(db: Session) -> Any:
    try:
        return enabled_version(db, SKILL_ID)
    except SkillError as exc:
        raise QualitativeError(
            exc.code,
            "质性编码 Skill 尚未启用，请由管理员启用后再分析",
            status_code=409,
        ) from exc


def _build_prompt(
    *,
    instructions: str,
    payload: dict[str, Any],
    transcript_block: str,
    codes_block: str,
    stage_note: str = "",
) -> tuple[str, str]:
    schema_text = _contract_schema(OUTPUT_CONTRACT)
    system = (
        "你是问野 WENYE AI 的质性编码助手，严格按照下面的方法规范与输出契约工作。\n\n"
        f"===== 方法规范（SKILL.md）=====\n{instructions}\n\n"
        f"===== 本次方法取向的专属执行流程 =====\n"
        f"{_method_protocol_block(str(payload.get('method_orientation') or 'thematic_analysis'))}\n\n"
        f"===== 输出契约字段定义（JSON Schema，必须严格遵守）=====\n{schema_text}\n\n"
        "字段名、层级与类型必须与上面的 Schema 完全一致：\n"
        "- 不要自造字段；不要漏掉 required 字段；枚举字段只能取 Schema 中的值。\n\n"
        f"{_SYSTEM_SUFFIX}"
        + (f"\n\n【本次生成阶段要求】\n{stage_note}" if stage_note else "")
    )
    lines = ["【本次编码输入（方法取向与策略）】", _pretty_json(payload)]
    if stage_note:
        lines.append("\n" + stage_note)
    # 方法差异化：注入本取向的专属执行流程，使三方法实际按不同步骤处理。
    lines.append("\n" + _method_protocol_block(str(payload.get("method_orientation") or "thematic_analysis")))
    lines.append("\n【已授权转写文本（逐字，编码必须引用其中原文）】\n" + transcript_block)
    if codes_block:
        lines.append("\n【已有编码手册（演绎/混合编码时作为代码来源）】\n" + codes_block)
    elif payload.get("method_orientation") == "framework_analysis":
        lines.append("\n仅按研究问题中已给出的框架建立索引。缺少框架时说明缺项。")
    else:
        lines.append("\n【无已有编码手册】请自下而上归纳初始代码。")
    return system, "\n".join(lines)


async def generate_coding(
    db: Session,
    *,
    project_id: str,
    user_id: str,
    payload: dict[str, Any],
    usage_recorder: Any = None,
) -> dict[str, Any]:
    """执行一次质性编码生成：返回编码建议 + 主题 + 备忘录（契约结构）。"""
    record = _require_enabled(db)
    instructions = load_instructions(record)
    if not instructions.strip():
        raise QualitativeError("SKILL_INSTRUCTIONS_MISSING", "Skill 缺少 SKILL.md", status_code=500)

    source_version_ids = list(payload.get("source_version_ids") or [])
    if not source_version_ids:
        raise QualitativeError("NO_SOURCE", "请至少选择一份访谈转写稿参与分析")

    # 读取已授权转写文本（优先人工校订审核通过的转写稿）。
    transcript_block, meta = transcript_text_for_llm(db, source_version_ids=source_version_ids)
    if not transcript_block.strip():
        raise QualitativeError(
            "NO_AUTHORIZED_TEXT",
            "所选资料均未授权模型处理，或无可编码文本",
            status_code=403,
        )

    # 已有编码手册（演绎/混合编码时）。
    codes_block = ""
    from app.core.db_models import Codebook

    if payload.get("codebook_id"):
        book = db.get(Codebook, payload["codebook_id"])
        if book is not None:
            from app.modules.qualitative_coding.service import current_codes

            codes = current_codes(db, book.codebook_id)
            if codes:
                codes_block = _pretty_json(codes)

    enriched = dict(payload)
    enriched.setdefault("project_id", project_id)
    enriched.setdefault("research_question", payload.get("research_question") or "")

    # 预检：validate 模式，不产生外部调用。
    precheck = run_skill(
        db,
        skill_id=SKILL_ID,
        user_id=user_id,
        payload=enriched,
        project_id=project_id,
        mode="validate",
        raise_on_error=False,
    )
    if precheck.status != "VALIDATED":
        raise QualitativeError(
            precheck.error_code or "CODING_INPUT_INVALID",
            precheck.error_message or "输入校验未通过",
        )
    blocked = (precheck.validation_json or {}).get("blocked_egress_tools") or []
    if blocked:
        detail = "；".join(f"{item['tool']}：{item['message']}" for item in blocked)
        raise QualitativeError(
            "EXTERNAL_CALLS_DISABLED",
            "当前部署未允许调用模型服务。" + detail,
            status_code=503,
        )

    adapter = LLMAdapter(usage_recorder=usage_recorder)
    if not adapter.enabled:
        raise QualitativeError(
            "LLM_NOT_CONFIGURED",
            "服务器未配置模型服务，暂时无法生成编码",
            status_code=503,
        )

    system, user_prompt = _build_prompt(
        instructions=instructions,
        payload=enriched,
        transcript_block=transcript_block,
        codes_block=codes_block,
    )

    try:
        raw = await adapter.generate(
            system=system,
            user=user_prompt,
            response_format="json_object",
            max_tokens=settings.llm_extraction_max_tokens,
        )
    except LLMError as exc:
        raise QualitativeError("LLM_CALL_FAILED", str(exc), status_code=503) from exc
    if not raw:
        raise QualitativeError("LLM_EMPTY", "模型未返回内容，请稍后重试", status_code=503)
    if getattr(adapter, "last_finish_reason", "") == "length":
        raise QualitativeError(
            "LLM_OUTPUT_TRUNCATED",
            "模型输出达到长度上限而被截断，本次结果已作废、未保存。请减少资料或分窗处理后重试。",
            status_code=503,
        )

    from app.skills.schemas import get_output_contract

    output_contract = get_output_contract(OUTPUT_CONTRACT)
    problems = _raw_contract_problems(raw, output_contract)
    if problems:
        repair_user = (
            user_prompt
            + "\n\n【上一轮输出未通过契约校验。请只修正下列问题，重新输出完整 JSON；"
            "不要改动未出错的字段内容，也不要添加 Schema 之外的字段】\n"
            + problems
        )
        try:
            raw = await adapter.generate(
                system=system,
                user=repair_user,
                response_format="json_object",
                max_tokens=settings.llm_extraction_max_tokens,
            )
        except LLMError as exc:
            raise QualitativeError("LLM_CALL_FAILED", str(exc), status_code=503) from exc
        problems = _raw_contract_problems(raw or "", output_contract)
        if problems:
            raise QualitativeError(
                "SCHEMA_INVALID",
                "生成结果连续两次未通过契约校验：\n" + problems,
                status_code=422,
            )

    # execute：落 SkillRun + 证据结构校验。
    # 质性编码的证据单位是阶段三的 TranscriptSegment（tseg_*），由本模块
    # verify_quote 逐条 grounding；执行器通用校验只认阶段一 Segment（seg_*），
    # 若把 CodeAssignment.evidence 交给它会全部误判"片段不存在"。因此在 execute
    # 前剥离 evidence 字段，证据仍以 segment_id + quote 承载并由 verify_quote 校验。
    execute_raw = _strip_executor_evidence(raw)
    try:
        skill_run = run_skill(
            db,
            skill_id=SKILL_ID,
            user_id=user_id,
            payload=enriched,
            project_id=project_id,
            mode="execute",
            llm_callable=lambda _context: execute_raw,
            raise_on_error=True,
        )
    except SkillError as exc:
        raise QualitativeError(exc.code, f"生成结果未通过校验：{exc.message}") from exc

    content = dict(skill_run.output_json or {})
    validation = dict(skill_run.validation_json or {})
    validation["transcript_meta"] = meta

    # 一致性硬边界：无独立第二编码者时，无论模型输出什么都强制降级为
    # not_assessed；输出契约本身没有 kappa 等数值字段，模型无法生成数值。
    # 一致性计算功能尚未实现，明确提示而非编造数值。
    agreement_boundary = {
        "second_coder_available": bool(enriched.get("second_coder_available")),
        "agreement_status": "not_assessed",
        "agreement_computation": "not_implemented",
        "agreement_note": "本系统尚未实现编码者间一致性计算；无独立第二编码者时不计算，也不由模型生成任何一致性数值。",
    }
    content["agreement_status"] = "not_assessed"
    content["agreement_boundary"] = agreement_boundary
    validation["agreement_boundary"] = agreement_boundary
    skill_run.validation_json = validation
    db.commit()
    return {
        "skill_run_id": skill_run.skill_run_id,
        "output": content,
        "transcript_meta": meta,
    }


def _strip_executor_evidence(raw: str) -> str:
    """剥离 assignments[].evidence，避免执行器按阶段一 Segment 误校验阶段三转写片段。

    质性证据由 ``segment_id`` + ``quote`` 承载，落库时用 ``service.verify_quote``
    针对 TranscriptSegment 做 grounding；此处仅调整交给通用执行器的 JSON。
    """
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return raw
    assignments = data.get("assignments")
    if isinstance(assignments, list):
        for item in assignments:
            if isinstance(item, dict):
                item.pop("evidence", None)
    return json.dumps(data, ensure_ascii=False)


def parse_generated(content: dict[str, Any]) -> dict[str, Any]:
    """把模型输出的契约结构拆成可落库的三类：代码、编码条目、主题、备忘录。"""
    return {
        "code_definitions": content.get("code_definitions") or [],
        "assignments": content.get("assignments") or [],
        "themes": content.get("themes") or [],
        "memos": content.get("memos") or [],
        "saturation_status": content.get("saturation_status") or "not_assessed",
        "agreement_status": content.get("agreement_status") or "not_assessed",
    }


# --------------------------------------------------------------------------- #
# 会话级逐窗生成 + 跨窗汇总（r-stage4.3）
# --------------------------------------------------------------------------- #

_STAGE_CODING_NOTE = """【阶段一：逐窗初始编码】
本阶段只输出 code_definitions（最多 6 条）与 assignments（最多 15 条），themes 与 memos 留空数组。
每条 assignment 的 evidence 必须写明 source_version_id、segment_id、quote（逐字来自本窗文本）；
quote 不得改写或跨段拼凑；review_status 固定 PENDING。不要输出本窗之外的任何引文。"""

_STAGE_SYNTHESIS_NOTE = """【阶段二：跨窗主题综合】
本阶段只输出 themes 与 memos，code_definitions 与 assignments 留空数组。
themes.supporting_codes 只能使用下方「跨窗去重后的原文证据」中实际出现的 code_key，
不得使用只在统一手册里、但本会话没有编码证据支撑的代码；一个主题至少要列一个支撑码。
counter_examples 的 quote 必须逐字来自下方证据清单，并写明 source_version_id / segment_id。
每条主题给出 summary、thick_description、relations、coverage_source_ids；不要虚构饱和或一致性数值。"""


def _window_text(svid: str, info: dict[str, Any], segment_ids: list[str]) -> str:
    wanted = set(segment_ids)
    lines = [f"--- {info.get('title') or svid} ｜ 版本 {svid} ｜ {info.get('transcript_kind') or ''} ｜ {info.get('review_status') or ''} ---"]
    for seg in info.get("segments") or []:
        if seg.get("segment_id") in wanted:
            lines.append(
                f"[{seg['segment_id']} @ {seg['start_ms']}-{seg['end_ms']}ms {seg.get('speaker_display') or ''}] {seg['text']}"
            )
    return "\n".join(lines)


def _result_from_db(db: Session, session_id: str, user_id: str, *, method: str) -> dict[str, Any]:
    """重复提交/失败重试时，用已落库结果重建契约结构的输出。"""
    return {
        "method_orientation": method,
        "code_definitions": [],
        "assignments": list_entries(db, session_id, user_id),
        "themes": list_themes(db, session_id, user_id),
        "memos": list_memos(db, session_id, user_id),
        "saturation_status": "not_assessed",
        "agreement_status": "not_assessed",
        "agreement_boundary": {
            "agreement_status": "not_assessed",
            "agreement_computation": "not_implemented",
            "agreement_note": "本系统尚未实现编码者间一致性计算，也不由模型生成数值。",
        },
    }


async def _call_stage(
    db: Session,
    *,
    instructions: str,
    payload: dict[str, Any],
    transcript_block: str,
    codes_block: str,
    stage_note: str,
    user_id: str,
    project_id: str,
    usage_recorder: Any = None,
    remaining_calls: int | None = None,
    document_segments: bool = False,
) -> dict[str, Any]:
    """一次受契约约束的模型阶段调用：validate → generate → repair → execute。

    ``remaining_calls`` 是本阶段可用的真实模型调用次数（含契约修复重发）；预算
    用尽时直接抛错，不静默突破上限。返回值带 ``calls_used``，由会话编排累加。
    """
    calls_used = 0

    def _need_call() -> None:
        if remaining_calls is not None and calls_used >= remaining_calls:
            raise QualitativeError(
                "MODEL_CALL_BUDGET_EXCEEDED",
                "本次生成的模型调用预算已用尽，请调低资料量或提高单次预算后重试",
                status_code=503,
            )

    precheck = run_skill(
        db, skill_id=SKILL_ID, user_id=user_id, payload=payload,
        project_id=project_id, mode="validate", raise_on_error=False,
    )
    if precheck.status != "VALIDATED":
        raise QualitativeError(
            precheck.error_code or "CODING_INPUT_INVALID",
            precheck.error_message or "输入校验未通过",
        )
    blocked = (precheck.validation_json or {}).get("blocked_egress_tools") or []
    if blocked:
        detail = "；".join(f"{item['tool']}：{item['message']}" for item in blocked)
        raise QualitativeError("EXTERNAL_CALLS_DISABLED", "当前部署未允许调用模型服务。" + detail, status_code=503)

    adapter = LLMAdapter(usage_recorder=usage_recorder)
    if not adapter.enabled:
        raise QualitativeError("LLM_NOT_CONFIGURED", "服务器未配置模型服务，暂时无法生成编码", status_code=503)
    system, user_prompt = _build_prompt(
        instructions=instructions, payload=payload, transcript_block=transcript_block,
        codes_block=codes_block, stage_note=stage_note,
    )
    _need_call()
    try:
        raw = await adapter.generate(
            system=system, user=user_prompt, response_format="json_object",
            max_tokens=settings.llm_extraction_max_tokens,
        )
        calls_used += 1
    except LLMError as exc:
        raise QualitativeError("LLM_CALL_FAILED", str(exc), status_code=503) from exc
    if not raw:
        raise QualitativeError("LLM_EMPTY", "模型未返回内容，请稍后重试", status_code=503)
    if getattr(adapter, "last_finish_reason", "") == "length":
        raise QualitativeError("LLM_OUTPUT_TRUNCATED", "模型输出被截断，本次阶段结果作废", status_code=503)

    from app.skills.schemas import get_output_contract

    contract = get_output_contract(OUTPUT_CONTRACT)
    problems = _raw_contract_problems(raw, contract)
    if problems:
        repair_user = (
            user_prompt
            + "\n\n【上一轮输出未通过契约校验。只修正下列问题并重新输出完整 JSON；"
            "不要改动未出错字段，也不要添加 Schema 之外的字段】\n" + problems
        )
        _need_call()
        try:
            raw = await adapter.generate(
                system=system, user=repair_user, response_format="json_object",
                max_tokens=settings.llm_extraction_max_tokens,
            )
            calls_used += 1
        except LLMError as exc:
            raise QualitativeError("LLM_CALL_FAILED", str(exc), status_code=503) from exc
        problems = _raw_contract_problems(raw or "", contract)
        if problems:
            raise QualitativeError("SCHEMA_INVALID", "生成结果连续两次未通过契约校验：\n" + problems, status_code=422)

    original = json.loads(raw)
    execute_raw = raw if document_segments else _strip_executor_evidence(raw)
    try:
        skill_run = run_skill(
            db, skill_id=SKILL_ID, user_id=user_id, payload=payload,
            project_id=project_id, mode="execute",
            llm_callable=lambda _context: execute_raw, raise_on_error=True,
        )
    except SkillError as exc:
        raise QualitativeError(exc.code, f"生成结果未通过校验：{exc.message}") from exc
    return {
        "content": original,
        "skill_run_id": skill_run.skill_run_id,
        "calls_used": calls_used,
    }


async def generate_session_coding(
    db: Session,
    *,
    session_id: str,
    user_id: str,
    research_question: str = "",
    usage_recorder: Any = None,
    retry_failed: bool = False,
    max_model_calls: int = 30,
) -> dict[str, Any]:
    """会话级真实逐窗生成：逐窗落库 → 统一手册 → 跨窗汇总主题 → 进度留痕。

    不许把分窗规划当成全文完成：只有所有窗口 SUCCEEDED 且主题综合 SUCCEEDED
    才标记 ``completed``；失败窗口可单独重试，重复提交不重复落库、不覆盖人工裁决。
    """
    from app.modules.qualitative_coding import windows as window_utils

    session = get_session(db, session_id, user_id)
    from app.modules.qualitative_coding.interviews import resolve_method

    try:
        resolve_method(session.method_orientation, research_question or session.analysis_scope_note or "")
    except ValueError as exc:
        raise QualitativeError("METHOD_CONFLICT", "请核对会话方法。程序化三级编码请使用上方访谈文本分析入口。") from exc
    if not session.codebook_id:
        # 无预置手册时自动创建项目级当前手册，AI 生成的统一手册才有落点。
        book = get_or_create_codebook(
            db, project_id=session.project_id, user_id=user_id,
            method_orientation=session.method_orientation,
        )
        session.codebook_id = book.codebook_id
        db.flush()
    record = _require_enabled(db)
    instructions = load_instructions(record)
    if not instructions.strip():
        raise QualitativeError("SKILL_INSTRUCTIONS_MISSING", "Skill 缺少 SKILL.md", status_code=500)

    svids = list(session.source_version_ids_json or [])
    if not svids:
        raise QualitativeError("NO_SOURCE", "请至少选择一份访谈转写稿参与分析")
    resolved = resolve_transcript_versions(db, source_version_ids=svids)
    if any(info["is_mock"] or info["review_status"] != "APPROVED" or not info["segments"]
           for info in resolved.values()):
        raise QualitativeError("TRANSCRIPT_REQUIRED", "请先转写，人工校订并审核所选资料。模拟稿不可用于正式编码。")
    segments_by_source = {svid: info["segments"] for svid, info in resolved.items()}
    if not any(segments_by_source.values()):
        raise QualitativeError("NO_AUTHORIZED_TEXT", "所选资料无可编码文本", status_code=403)

    scope = record_analysis_scope(
        db, session_id=session_id, user_id=user_id,
        window_max_chars=session.window_max_chars, segments_by_source=segments_by_source,
    )
    fingerprint = hashlib.sha256(
        json.dumps({
            "session_id": session_id,
            "svids": svids,
            "method": session.method_orientation,
            "strategy": session.coding_strategy,
            "question": research_question,
            "window": session.window_max_chars,
            "planned": scope["windows"],
        }, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:24]
    run_id = f"gen_{fingerprint}"
    progress = dict(session.generation_progress or {})
    if progress.get("run_id") != run_id:
        progress = {
            "run_id": run_id, "status": "planned", "calls_used": 0,
            "windows": [], "synthesis": {"status": "planned"}, "persistence": {},
        }
    planned = progress["windows"]

    # 已完成且非显式重试：幂等返回，不重复调用模型、不重复落库。
    if progress.get("status") == "completed" and not retry_failed:
        return {
            "skill_run_id": progress.get("last_skill_run_id") or "",
            "output": _result_from_db(db, session_id, user_id, method=session.method_orientation),
            "analysis_scope": scope,
            "analysis_progress": progress,
            "persistence": progress.get("persistence", {}),
            "idempotent_hit": True,
        }

    if not planned:
        for w in scope["windows"]:
            planned.append({
                "window_key": f"{w['source_version_id']}#{w['window_index']}",
                "source_version_id": w["source_version_id"],
                "window_index": w["window_index"],
                "segment_ids": list(w["segment_ids"]),
                "char_count": w["char_count"],
                "status": "PLANNED", "attempts": 0, "error_code": "",
            })

    all_definitions: list[dict[str, Any]] = []
    calls = int(progress.get("calls_used") or 0)
    newly_succeeded = False  # 本次运行是否有窗口从失败/计划转为成功（决定是否需要重做综合）
    persistence_total: dict[str, Any] = dict(progress.get("persistence") or {})
    last_skill_run_id = progress.get("last_skill_run_id") or ""

    payload_base = {
        "project_id": session.project_id,
        "research_question": research_question or session.analysis_scope_note,
        "method_orientation": session.method_orientation,
        "coding_strategy": session.coding_strategy,
        "epistemological_stance": session.epistemological_stance,
        "second_coder_available": bool(session.second_coder_available),
        "source_version_ids": svids,
        "codebook_id": session.codebook_id or "",
        "codebook_version": "",
        "window_max_chars": session.window_max_chars,
        "analysis_scope_note": session.analysis_scope_note or "",
    }

    for w in planned:
        if w.get("status") == "SUCCEEDED":
            continue
        if retry_failed and w.get("status") not in {"FAILED", "PLANNED", "SKIPPED_BUDGET"}:
            continue
        if calls >= max_model_calls:
            w["status"] = "SKIPPED_BUDGET"
            w["error_code"] = "MODEL_CALL_BUDGET_EXCEEDED"
            continue
        w["attempts"] = int(w.get("attempts") or 0) + 1
        was_succeeded = w.get("status") == "SUCCEEDED"
        payload = dict(payload_base)
        payload["analysis_scope_note"] = (
            (payload_base["analysis_scope_note"] or "")
            + f"；逐窗阶段一：窗口 {w['window_key']}（仅引用本窗片段，非全文）"
        )
        try:
            stage = await _call_stage(
                db, instructions=instructions, payload=payload,
                transcript_block=_window_text(w["source_version_id"], resolved[w["source_version_id"]], w["segment_ids"]),
                codes_block="", stage_note=_STAGE_CODING_NOTE,
                user_id=user_id, project_id=session.project_id, usage_recorder=usage_recorder,
                remaining_calls=max_model_calls - calls,
            )
            calls += int(stage.get("calls_used") or 1)
            if not was_succeeded:
                newly_succeeded = True
            parsed = parse_generated(stage["content"])
            saved = persist_generated(
                db, session_id=session_id, user_id=user_id, parsed=parsed,
                generation_key=run_id, window_index=int(w["window_index"]),
            )
            all_definitions.extend(parsed["code_definitions"])
            w.update({
                "status": "SUCCEEDED", "error_code": "", "error_message": "",
                "skill_run_id": stage["skill_run_id"],
                "entries_created": saved["entries_created"],
                "evidence_invalid": saved["evidence_invalid"],
                "duplicate_skipped": saved["entries_skipped_duplicate"],
            })
            last_skill_run_id = stage["skill_run_id"]
            for key in ("code_definitions", "entries_created", "entries_skipped_duplicate", "evidence_invalid",
                        "themes_created_or_updated", "memos_created_or_updated", "issues"):
                if key == "issues":
                    persistence_total.setdefault("issues", []).extend(saved.get("issues") or [])
                else:
                    persistence_total[key] = int(persistence_total.get(key) or 0) + int(saved.get(key) or 0)
        except Exception as exc:  # 单窗失败不阻断其余窗口；失败窗口可重试
            code = exc.code if isinstance(exc, QualitativeError) else type(exc).__name__
            w.update({"status": "FAILED", "error_code": code, "error_message": str(exc)[:500]})
        progress.update({
            "calls_used": calls, "windows": planned, "last_skill_run_id": last_skill_run_id,
            "persistence": persistence_total,
        })
        # JSON 列需换一个 dict 实例才会被 SQLAlchemy 标记为修改。
        session.generation_progress = copy.deepcopy(progress)
        db.commit()  # 每窗提交，失败或中断后已完成窗口不丢失

    # 模型可能用了某个 code_key 却漏写 definition。统一手册必须覆盖实际使用的
    # 全部代码，但未给出的定义只能标为待人工补充，不得由系统编造概念含义。
    used_codes = sorted({str(e.get("code_key") or "") for e in list_entries(db, session_id, user_id) if e.get("code_key")})
    defined_codes = {str(d.get("code_key") or "") for d in all_definitions}
    missing_definitions = [key for key in used_codes if key and key not in defined_codes]
    for key in missing_definitions:
        all_definitions.append({
            "code_key": key, "name": key,
            "definition": "逐窗编码使用了该代码，但模型未给出定义；待人工补充",
            "inclusion": "", "exclusion": "", "related_codes": [],
            "distinguish_from": "", "example_quote": "", "is_key": False,
        })

    # 统一编码手册（按 code_key 合并，人工定义优先），仅新增缺失代码。
    codebook_info: dict[str, Any] = {}
    if session.codebook_id and all_definitions:
        try:
            codebook_info = merge_codebook_definitions(
                db, codebook_id=session.codebook_id, user_id=user_id, definitions=all_definitions,
                change_summary=f"AI 逐窗生成统一手册（已完成 {sum(1 for w in planned if w['status'] == 'SUCCEEDED')} 窗）",
            )
        except QualitativeError as exc:
            codebook_info = {"error": exc.code, "message": exc.message}

    from app.modules.qualitative_coding.service import current_codes

    unified_codes = current_codes(db, session.codebook_id) if session.codebook_id else all_definitions

    # 跨窗重复编码合并：只影响汇总输入，不改已被人工审核的条目。
    consolidation = window_utils.consolidate_entries(list_entries(db, session_id, user_id))
    consistency = window_utils.codebook_consistency(
        consolidation["unique_entries"], [str(c.get("code_key") or "") for c in unified_codes]
    )
    evidence_lines: list[str] = []
    for entry in consolidation["unique_entries"][:120]:
        evidence_lines.append(
            f"[{entry.get('source_version_id')}|{entry.get('segment_id')}] "
            f"`{entry.get('code_key')}`：{entry.get('quote')}"
        )
    synthesis = dict(progress.get("synthesis") or {"status": "planned"})
    # 仅当综合尚未成功，或本次有新窗口成功（证据集合变化）时才重做综合；
    # 单纯重试失败窗口且无新证据时不重复消耗模型调用。
    synthesis_needs_run = synthesis.get("status") != "SUCCEEDED" or newly_succeeded
    if synthesis_needs_run and consolidation["unique_entries"] and calls < max_model_calls:
        payload = dict(payload_base)
        payload["analysis_scope_note"] = (
            (payload_base["analysis_scope_note"] or "")
            + "；逐窗阶段二：跨窗主题综合（使用下方统一手册与去重证据）"
        )
        codes_block = _pretty_json(unified_codes)
        try:
            stage = await _call_stage(
                db, instructions=instructions, payload=payload,
                transcript_block="【跨窗去重后的原文证据（逐字）】\n" + "\n".join(evidence_lines),
                codes_block=codes_block, stage_note=_STAGE_SYNTHESIS_NOTE,
                user_id=user_id, project_id=session.project_id, usage_recorder=usage_recorder,
                remaining_calls=max_model_calls - calls,
            )
            calls += int(stage.get("calls_used") or 1)
            parsed = parse_generated(stage["content"])
            # 确定性归一化：主题支撑码必须来自本会话真实证据，不用「手册里有」冒充证据。
            # 被剔除的代码留痕；没有任何支撑码的主题不落库，避免留下必然审核失败的记录。
            evidence_codes = {
                str(e.get("code_key") or "")
                for e in consolidation["unique_entries"]
                if e.get("code_key")
            }
            support_notes: list[str] = []
            kept_themes: list[dict[str, Any]] = []
            for theme in parsed["themes"]:
                original = [str(c) for c in (theme.get("supporting_codes") or [])]
                kept = [c for c in original if c in evidence_codes]
                if kept != original:
                    removed = [c for c in original if c not in evidence_codes]
                    support_notes.append(
                        f"主题 `{theme.get('theme_key')}` 剔除无编码证据的支撑码：{', '.join(removed)}"
                    )
                theme["supporting_codes"] = kept
                if kept:
                    kept_themes.append(theme)
                else:
                    support_notes.append(f"主题 `{theme.get('theme_key')}` 无有效支撑码，未落库")
            parsed["themes"] = kept_themes
            saved = persist_generated(
                db, session_id=session_id, user_id=user_id, parsed=parsed,
                generation_key=run_id, window_index=0,
            )
            synthesis = {
                "status": "SUCCEEDED", "skill_run_id": stage["skill_run_id"],
                "themes_created_or_updated": saved["themes_created_or_updated"],
                "themes_preserved": saved["themes_preserved"],
                "memos_created_or_updated": saved["memos_created_or_updated"],
                "issues": saved["issues"] + support_notes,
            }
            last_skill_run_id = stage["skill_run_id"]
        except Exception as exc:
            code = exc.code if isinstance(exc, QualitativeError) else type(exc).__name__
            synthesis = {"status": "FAILED", "error_code": code, "error_message": str(exc)[:500]}
    elif not consolidation["unique_entries"]:
        synthesis = {"status": "SKIPPED", "reason": "无可用编码证据"}

    completed_windows = [w for w in planned if w.get("status") == "SUCCEEDED"]
    failed_windows = [
        {"window_key": w["window_key"], "error_code": w.get("error_code"), "attempts": w.get("attempts", 0)}
        for w in planned if w.get("status") != "SUCCEEDED"
    ]
    all_done = len(completed_windows) == len(planned) and bool(planned)
    synthesis_ok = synthesis.get("status") == "SUCCEEDED"
    status = "completed" if all_done and synthesis_ok else ("partial" if completed_windows else "failed")
    segment_ids = [sid for w in planned for sid in w["segment_ids"]]
    completed_segment_ids = [sid for w in completed_windows for sid in w["segment_ids"]]
    progress.update({
        "status": status, "calls_used": calls, "windows": planned,
        "synthesis": synthesis, "last_skill_run_id": last_skill_run_id,
        "persistence": persistence_total,
        "planned_scope": {
            "source_version_ids": svids, "segment_ids": segment_ids,
            "char_count": sum(int(w.get("char_count") or 0) for w in planned),
        },
        "completed_scope": {
            "source_version_ids": sorted({w["source_version_id"] for w in completed_windows}),
            "segment_ids": completed_segment_ids,
            "char_count": sum(int(w.get("char_count") or 0) for w in completed_windows),
        },
        "failed_windows": failed_windows,
        "uncovered_scope": scope["uncovered_scope"],
        "consolidation": {
            "entries_before": len(consolidation["all_entries"]),
            "entries_after": len(consolidation["unique_entries"]),
            "duplicate_count": consolidation["duplicate_count"],
        },
        "codebook_consistency": consistency,
        "codebook": {
            "codebook_id": session.codebook_id,
            "version": codebook_info.get("current_version", 0),
            "pending_definitions": missing_definitions,
        },
        "full_text_analyzed": all_done,
        "finished_at": datetime.utcnow().isoformat(),
    })
    session.generation_progress = copy.deepcopy(progress)
    session.skill_run_id = last_skill_run_id or session.skill_run_id
    db.commit()
    return {
        "skill_run_id": last_skill_run_id,
        "output": _result_from_db(db, session_id, user_id, method=session.method_orientation),
        "analysis_scope": scope,
        "analysis_progress": progress,
        "persistence": persistence_total,
        "idempotent_hit": False,
    }
