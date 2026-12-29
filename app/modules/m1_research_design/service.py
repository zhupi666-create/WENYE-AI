"""M1 研究设计：多轮交互式研究方案协作。

实现要点：
1. 方法约束仍然只来自 ``resources/knowledge/standards/调查设计模板与规则.md``；
2. 对话复用 AI 工作台的 ``ChatSession`` / ``ChatMessage``，不另建一套模型调用链路；
3. 每个项目保存一份「已知研究要素」(brief)，用户只需补充增量信息；
4. 方案固定六个章节，支持单章重写、整篇重生成，以及人工编辑后保存。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent.adapter import LLMAdapter, LLMError
from app.core.db_models import ChatMessage, ChatSession, Project, ResearchDesign
from app.knowledge.service import load_rule_text
from app.modules.s0_shared.service import create_chat_session, save_chat_message

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# 方案结构：固定六节，既用于生成提示，也用于局部重写与前端目录
# --------------------------------------------------------------------------- #

SECTION_SPECS: tuple[dict[str, str], ...] = (
    {
        "key": "background",
        "title": "研究背景与问题",
        "guidance": "说明调研缘起、现实背景与既有资料情况，给出 1 个主研究问题与 2–3 个子问题；无法核实的背景事实标注 [待核验]。",
    },
    {
        "key": "objectives",
        "title": "研究目标与对象",
        "guidance": "给出研究目标，并用表格列出对象类别、群体特征、预计样本量、选取方式与接触渠道。",
    },
    {
        "key": "methods",
        "title": "调查方法与抽样",
        "guidance": "按研究问题说明方法组合（访谈、观察、问卷、文献档案）、抽样或寻访策略、配套工具与证据类型，用表格呈现。",
    },
    {
        "key": "interview",
        "title": "半结构化访谈提纲",
        "guidance": "包含开场与伦理告知、破冰、3 个核心模块（每模块 2–3 个开放主问题与追问方向）、收尾与滚雪球推荐。",
    },
    {
        "key": "questionnaire",
        "title": "问卷设计",
        "guidance": "给出问卷结构（模块—题号—题型—选项或量表）、核心测量维度与跳题逻辑；若以质性方法为主，说明不采用问卷的理由与替代方案。",
    },
    {
        "key": "execution",
        "title": "实施计划与伦理规范",
        "guidance": "按阶段给出时间安排、人员分工、质量控制、知情同意与匿名化、风险预案，并列出待确认事项。",
    },
)

SECTION_BY_KEY = {spec["key"]: spec for spec in SECTION_SPECS}
SECTION_TITLES = tuple(spec["title"] for spec in SECTION_SPECS)

# 章节识别：先匹配标题，再匹配关键词（避免「问题」这类泛词误判）
_SECTION_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("background", ("研究背景", "背景", "研究问题", "核心问题", "调研缘起")),
    ("objectives", ("研究目标", "研究目的", "调查对象", "研究对象", "目标与对象")),
    ("methods", ("调查方法", "研究方法", "方法", "抽样")),
    ("interview", ("访谈提纲", "访谈大纲", "提纲", "访谈问题")),
    ("questionnaire", ("问卷", "量表", "题项")),
    ("execution", ("实施计划", "实施方案", "进度", "时间安排", "伦理", "风险", "分工", "预算", "周期")),
)

# 要素更新会牵动的章节
_FIELD_SECTIONS: dict[str, tuple[str, ...]] = {
    "topic": ("background", "objectives", "interview", "questionnaire"),
    "object": ("objectives", "methods", "interview", "questionnaire"),
    "scope": ("methods", "execution"),
    "output": ("methods", "interview", "questionnaire"),
    "resources": ("execution",),
    "language": ("execution", "interview"),
}

FIELD_LABELS: dict[str, str] = {
    "topic": "研究主题与核心问题",
    "object": "调查对象",
    "scope": "调查地点与范围",
    "output": "期望产出",
    "resources": "时间周期与团队人数",
    "language": "语言与文化环境",
}

# 只有主题与对象会阻塞首版方案；其余要素按「待确认假设」处理，避免反复追问
REQUIRED_FIELDS: tuple[str, ...] = ("topic", "object")

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

_TOPIC_RE = re.compile(r"(?:研究主题|研究选题|调查主题|选题|主题)(?:为|是|：|:)\s*([^。；;！!？?\n]{2,80})")
_OBJECT_RE = re.compile(
    r"(?:调查对象|研究对象|受访对象|访谈对象|受访者|目标人群|调查人群)"
    r"(?:主要)?(?:为|是|包括|：|:|有)?\s*([^。；;！!？?\n]{2,40})"
)
_ACTOR_RE = re.compile(
    r"([\u4e00-\u9fff]{0,4}(?:非遗传承人|手工艺人|社区工作者|居民|村民|游客|消费者|观众|传承人|从业者|"
    r"商户|店家|工匠|艺人|学生|教师|老人|长者|青年|妇女|社工|志愿者|管理者|干部))"
)
_SCOPE_RE = re.compile(
    r"(?:调查地点|调查范围|研究地点|研究范围|调研地点|田野点|场域|地点|范围)"
    r"(?:主要)?(?:为|是|定在|位于|：|:)?\s*([^。；;！!？?\n]{2,40})"
)
_PLACE_RE = re.compile(
    r"([\u4e00-\u9fff]{2,8}(?:省|市|县|区|镇|乡|村|街道|社区|古城|古镇|园区|景区|校区|厂区))"
    r"(?=[的了，,。；;\s]|$|内|里|中|周边|一带|开展|进行|为|是)"
)
_INSTRUCTION_PREFIX_RE = re.compile(
    r"^(?:请|麻烦|想请|想要|我要|我需要|帮我|帮忙|给我|请你|我们)?\s*"
    r"(?:设计|制定|拟定|拟订|起草|写|做|生成|规划)?\s*(?:一份|一个|一套|个)?\s*"
)
_TEAM_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*(?:名|位|个)?\s*(?:人|成员)(?:的)?(?:团队|小组|调查组)?")
_TEAM_RE_ALT = re.compile(r"(?:团队|小组|调查组)(?:人数)?\s*(?:为|是|：|:)?\s*(\d+|[一二两三四五六七八九十])\s*(?:人|名)")
_DURATION_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*(?:个)?\s*(天|日|周|星期|月|年)")
_BUDGET_RE = re.compile(r"(?:预算|经费)\s*(?:为|是|：|:)?\s*([0-9.,]+)\s*(万元|万|元)")

_OUTPUT_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("总体调查方案", ("调查方案", "研究方案", "总体方案", "方案")),
    ("深度访谈提纲", ("访谈提纲", "访谈大纲", "提纲")),
    ("调查问卷", ("问卷", "量表")),
    ("田野观察记录表", ("观察表", "观察记录")),
    ("研究报告", ("报告", "成果")),
)

_LANGUAGE_CUES = ("方言", "民族语言", "少数民族语言", "地方语言", "翻译", "口译", "文化禁忌", "宗教", "习俗")

_MODIFY_CUES = (
    "改成", "改为", "修改", "调整", "重写", "重新生成", "增加", "补充", "删掉", "删除",
    "替换", "更新", "改一下", "换个", "精简", "扩写", "改短", "加长", "细化", "完善",
)
_FULL_CUES = ("重新生成", "整体重写", "全部重写", "重写方案", "推倒重来", "换个方案", "重新设计")
_DRAFT_CUES = ("先给一版", "先出一版", "草稿", "直接生成", "不用问", "先做一版", "先来一版")
_QUESTION_RE = re.compile(r"[?？]|(?:吗|什么|为什么|怎么|如何|是否|能否|可不可以)")


class ResearchDesignError(RuntimeError):
    """A safe, user-facing design failure."""


# --------------------------------------------------------------------------- #
# 要素抽取
# --------------------------------------------------------------------------- #


def _clean_value(raw: str) -> str:
    value = re.split(r"[。；;！!？?\n]", raw or "", maxsplit=1)[0]
    value = re.split(r"[，,]", value, maxsplit=1)[0]
    return value.strip(" ：:、").strip()


def _strip_instruction(text: str) -> str:
    return _INSTRUCTION_PREFIX_RE.sub("", (text or "").strip())


def _cn_number(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    if token in _CN_DIGITS:
        return _CN_DIGITS[token]
    return None


def _extract_topic(message: str, brief: dict[str, Any]) -> str:
    match = _TOPIC_RE.search(message)
    if match:
        return _clean_value(match.group(1))
    if str(brief.get("topic") or "").strip():
        return ""
    # 只是补充对象、范围或资源条件的句子不应被当成研究主题
    if _OBJECT_RE.search(message) or _SCOPE_RE.search(message) or _extract_resources(message):
        return ""
    text = _strip_instruction(message)
    text = re.sub(
        r"^(?:我想了解|我想知道|我想调查|我想研究|我想做|想了解|想知道|想调查|想研究|希望了解|希望研究|了解|研究|调查)\s*",
        "",
        text,
    )
    text = re.sub(
        r"(?:的)?(?:田野|半结构式|结构化|深度)?(?:调查|研究|访谈|观察)?(?:方案|提纲|问卷|计划|设计)(?:吧|吗)?[。.!！]?$",
        "",
        text,
    )
    text = re.sub(
        r"[，,；;]\s*(?:并|然后|再)?\s*(?:请|麻烦)?\s*(?:帮我|帮忙|给我|为我)?\s*(?:设计|制定|拟定|拟订|起草|生成|写|做).*$",
        "",
        text,
    )
    text = text.strip(" ，,。；;")
    if len(text) > 80:
        text = text[:80]
    return text


def _extract_outputs(message: str) -> list[str]:
    found: list[str] = []
    for label, words in _OUTPUT_ALIASES:
        if any(word in message for word in words) and label not in found:
            found.append(label)
    return found


def _extract_resources(message: str) -> str:
    parts: list[str] = []
    team = _TEAM_RE.search(message) or _TEAM_RE_ALT.search(message)
    if team:
        number = _cn_number(team.group(1))
        if number:
            parts.append(f"团队 {number} 人")
    duration = _DURATION_RE.search(message)
    if duration:
        number = _cn_number(duration.group(1))
        if number:
            parts.append(f"周期 {number} {duration.group(2)}")
    budget = _BUDGET_RE.search(message)
    if budget:
        parts.append(f"预算 {budget.group(1)}{budget.group(2)}")
    return "；".join(parts)


def _merge_resources(old: str, new_parts: str) -> str:
    if not new_parts:
        return old
    groups = {"团队": "", "周期": "", "预算": ""}
    for item in [*(old or "").split("；"), *new_parts.split("；")]:
        item = item.strip()
        for prefix in groups:
            if item.startswith(prefix):
                groups[prefix] = item
    ordered = [groups[key] for key in ("团队", "周期", "预算") if groups[key]]
    return "；".join(ordered)


_ADD_VERBS = ("增加", "新增", "加上", "补充", "再加", "扩展")
_REPLACE_VERBS = ("改为", "改成", "调整为", "换成", "变为", "定为")


def _normalize_object_value(value: str, current: str) -> str:
    value = value.strip(" ：:、").strip()
    value = re.sub(r"^(?:面向|针对|对于|主要是|主要为)\s*", "", value)
    for verb in _REPLACE_VERBS:
        if value.startswith(verb):
            return value[len(verb):].strip(" ：:、")
    for verb in _ADD_VERBS:
        if value.startswith(verb):
            extra = value[len(verb):].strip(" ：:、")
            if not extra:
                return current
            return f"{current}、{extra}" if current else extra
    return value


def extract_brief_updates(message: str, brief: dict[str, Any] | None = None) -> dict[str, Any]:
    """从增量表述中抽取研究要素；只覆盖本轮明确提到的字段。"""

    brief = brief or {}
    updates: dict[str, Any] = {}

    topic = _extract_topic(message, brief)
    if topic:
        updates["topic"] = topic

    object_match = _OBJECT_RE.search(message)
    object_value = _clean_value(object_match.group(1)) if object_match else ""
    if not object_value:
        actor = _ACTOR_RE.search(message)
        if actor:
            object_value = _clean_value(actor.group(1))
    if object_value:
        updates["object"] = _normalize_object_value(object_value, str(brief.get("object") or ""))

    scope_source = _strip_instruction(message)
    scope_match = _SCOPE_RE.search(scope_source)
    scope_value = _clean_value(scope_match.group(1)) if scope_match else ""
    if not scope_value:
        place = _PLACE_RE.search(scope_source)
        if place:
            scope_value = place.group(1)
    if scope_value:
        updates["scope"] = _normalize_object_value(scope_value, str(brief.get("scope") or ""))

    # 「把访谈提纲精简一下」是修改要求，不是新的产出目标
    if not _has_modify_cue(message):
        outputs = _extract_outputs(message)
        if outputs:
            updates["output"] = "、".join(outputs)

    resources = _extract_resources(message)
    if resources:
        updates["resources"] = _merge_resources(str(brief.get("resources") or ""), resources)

    cues = [cue for cue in _LANGUAGE_CUES if cue in message]
    if cues:
        updates["language"] = "涉及" + "、".join(dict.fromkeys(cues))

    return updates


def missing_fields(brief: dict[str, Any] | None) -> list[str]:
    brief = brief or {}
    return [field for field in FIELD_LABELS if not str(brief.get(field) or "").strip()]


def _required_missing(missing: Iterable[str]) -> list[str]:
    return [field for field in REQUIRED_FIELDS if field in set(missing)]


# --------------------------------------------------------------------------- #
# 追问：规则要求单轮 2–4 个关键问题，并给出参考选项
# --------------------------------------------------------------------------- #

_QUESTION_TEMPLATES: dict[str, dict[str, Any]] = {
    "topic": {
        "question": "这次调查最想回答的核心问题是什么？",
        "options": (
            ("了解现状与特征", "研究主题是了解这类现象的现状与基本特征。"),
            ("解释原因与机制", "研究主题是解释这类现象形成的原因与机制。"),
            ("评估需求与对策", "研究主题是评估相关群体的需求并提出对策建议。"),
        ),
    },
    "object": {
        "question": "主要调查对象是谁？",
        "options": (
            ("社区居民/村民", "调查对象是当地社区居民。"),
            ("从业者/传承人", "调查对象是相关行业的从业者与传承人。"),
            ("管理者/组织者", "调查对象是项目管理者与组织者。"),
        ),
    },
    "scope": {
        "question": "调查地点或场域范围是？",
        "options": (
            ("单个村落/社区", "调查范围是单个村落或社区。"),
            ("一个乡镇或街道", "调查范围是一个乡镇或街道。"),
            ("跨区域对比", "调查范围是两个以上区域，需要跨区域对比。"),
        ),
    },
    "output": {
        "question": "这次希望先产出哪些内容？",
        "options": (
            ("调查方案", "期望产出是总体调查方案。"),
            ("访谈提纲", "期望产出包含深度访谈提纲。"),
            ("问卷设计", "期望产出包含调查问卷。"),
        ),
    },
    "resources": {
        "question": "时间和人力条件是？",
        "options": (
            ("1 周内 / 2–3 人", "调查周期为 1 周，团队 3 人。"),
            ("2–4 周 / 3–5 人", "调查周期为 3 周，团队 4 人。"),
            ("1 个月以上 / 5 人以上", "调查周期为 1 个月，团队 6 人。"),
        ),
    },
    "language": {
        "question": "是否涉及方言或特殊文化习俗？",
        "options": (
            ("需要方言协助", "调查地涉及方言，需要当地向导协助。"),
            ("无特殊语言问题", "调查地没有特殊语言或习俗障碍。"),
        ),
    },
}

_ASK_ORDER = ("object", "scope", "output", "resources", "language", "topic")


def build_follow_up(brief: dict[str, Any], missing: list[str]) -> tuple[str, list[dict[str, str]], list[str]]:
    """生成一轮聚焦追问（最多 3 个问题），并给出可点击的参考选项。"""

    known = [f"{FIELD_LABELS[key]}：{brief[key]}" for key in FIELD_LABELS if str(brief.get(key) or "").strip()]
    asked = [field for field in _ASK_ORDER if field in missing][:3]
    if not asked:
        return (
            "目前已经掌握的信息足够生成方案了。你可以点击「生成方案」或直接补充修改要求，"
            "我会把方案写到右侧成果区。",
            [],
            [],
        )

    lines: list[str] = []
    if known:
        lines.append("已记录：" + "；".join(known) + "。")
    lines.append("")
    lines.append(f"为了把方案做实，还需要你确认 {len(asked)} 件事（直接补充即可，不用重复上面的背景）：")
    quick_replies: list[dict[str, str]] = []
    for index, field in enumerate(asked, start=1):
        template = _QUESTION_TEMPLATES[field]
        option_labels = "、".join(item[0] for item in template["options"])
        lines.append(f"{index}. {template['question']}例如：{option_labels}。")
        for label, text in template["options"]:
            quick_replies.append({"field": field, "label": label, "text": text})
    lines.append("")
    lines.append("也可以一并补充期望产出（调查方案 / 访谈提纲 / 问卷 / 观察表），我会直接生成右侧方案。")
    return "\n".join(lines).strip(), quick_replies, asked


# --------------------------------------------------------------------------- #
# 方案组装与解析
# --------------------------------------------------------------------------- #


def _strip_code_fence(text: str) -> str:
    stripped = (text or "").strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _section_key(heading: str) -> str:
    heading = (heading or "").strip()
    for spec in SECTION_SPECS:
        title = spec["title"]
        if title in heading or heading in title:
            return spec["key"]
    for key, words in _SECTION_KEYWORDS:
        if any(word in heading for word in words):
            return key
    return ""


def _assumptions_block(missing_labels: list[str]) -> str:
    if not missing_labels:
        return ""
    return (
        "> **待确认假设**："
        + "、".join(missing_labels)
        + "尚未确认，以下内容按常规田野实践设定默认前提；请核对后直接在右侧修改。"
    )


def split_plan(markdown: str) -> dict[str, Any]:
    """把方案拆成标题、导语与章节，供目录、局部重写和前端展示使用。"""

    text = (markdown or "").strip()
    lines = text.splitlines()
    title = ""
    preamble: list[str] = []
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in lines:
        heading1 = re.match(r"^#\s+(.*)$", line)
        if heading1 and not title and not sections:
            title = heading1.group(1).strip()
            continue
        heading2 = re.match(r"^##\s+(.*)$", line)
        if heading2:
            if current is not None:
                sections.append(current)
            heading = heading2.group(1).strip()
            current = {"key": _section_key(heading), "title": heading, "lines": []}
            continue
        if current is None:
            preamble.append(line)
        else:
            current["lines"].append(line)
    if current is not None:
        sections.append(current)
    for section in sections:
        section["content"] = "\n".join(section.pop("lines")).strip()
    return {"title": title, "preamble": "\n".join(preamble).strip(), "sections": sections}


def assemble_plan(title: str, preamble: str, sections: list[dict[str, Any]]) -> str:
    parts: list[str] = [f"# {title}"] if title else []
    if preamble:
        parts += ["", preamble]
    for section in sections:
        parts += ["", f"## {section['title']}", "", str(section.get("content") or "").strip()]
    return "\n".join(parts).strip() + "\n"


def _placeholder(spec: dict[str, str]) -> str:
    return f"> 本节待补充：{spec['guidance']}\n\n- [待确认] 暂无足够的已确认信息，请在对话中补充，或直接编辑本节。"


def normalize_plan(
    text: str,
    *,
    default_title: str,
    fill_missing: bool = True,
    assumptions: str = "",
) -> str:
    """把模型输出收敛到固定六节结构；缺失章节显式标注「待补充」。"""

    body = _strip_code_fence(text)
    parsed = split_plan(body)
    title = parsed["title"] or default_title

    by_key: dict[str, dict[str, Any]] = {}
    extras: list[dict[str, Any]] = []
    for section in parsed["sections"]:
        key = section["key"]
        if key and key not in by_key:
            by_key[key] = section
        elif not key and section["content"]:
            extras.append(section)

    sections: list[dict[str, Any]] = []
    for spec in SECTION_SPECS:
        existing = by_key.get(spec["key"])
        if existing and existing["content"].strip():
            sections.append({"key": spec["key"], "title": spec["title"], "content": existing["content"].strip()})
            continue
        if existing and not fill_missing:
            sections.append({"key": spec["key"], "title": spec["title"], "content": existing["content"].strip()})
            continue
        if not existing and not fill_missing:
            continue
        sections.append({"key": spec["key"], "title": spec["title"], "content": _placeholder(spec)})
    sections.extend({"key": extra["key"] or "extra", "title": extra["title"], "content": extra["content"]} for extra in extras)
    return assemble_plan(title, assumptions or parsed["preamble"], sections)


def compose_plan_from_parts(
    parts: list[str],
    *,
    default_title: str,
    missing_labels: list[str],
    fallback_contents: dict[str, str] | None = None,
) -> str:
    """合并分批生成的章节；未生成的章节用结构化初稿补齐，保持六节完整。"""

    collected: dict[str, str] = {}
    title = ""
    for part in parts:
        parsed = split_plan(part)
        title = title or parsed["title"]
        for section in parsed["sections"]:
            key = section["key"]
            if key and key not in collected and section["content"].strip():
                collected[key] = section["content"].strip()
    fallback_contents = fallback_contents or {}
    sections = []
    for spec in SECTION_SPECS:
        content = collected.get(spec["key"]) or fallback_contents.get(spec["key"]) or _placeholder(spec)
        sections.append({"key": spec["key"], "title": spec["title"], "content": content})
    return assemble_plan(title or default_title, _assumptions_block(missing_labels), sections)


def _plan_title(project: Project, brief: dict[str, Any], current: str = "") -> str:
    if current.strip():
        return current.strip()
    base = (project.topic or "").strip() or str(brief.get("topic") or "").strip() or project.name
    base = base.strip(" ，,。；;")
    if base.endswith(("调查方案", "研究方案", "设计方案", "调查计划")):
        return base
    if len(base) > 40:
        base = base[:40]
    return f"{base}调查方案"


# --------------------------------------------------------------------------- #
# 模型调用：整篇最多两次（方案骨架 + 调查工具），失败时使用结构化初稿兜底
# --------------------------------------------------------------------------- #


def _system_prompt(rules: str) -> str:
    return (
        "你是一名田野调查方法助手，正在同一个研究项目内与研究者进行多轮研究设计协作。\n"
        "必须遵守下面按任务加载的调查设计规则（规则只是约束，不是用户资料）：\n"
        f"{rules}\n"
        "工作约束：\n"
        "1. 只处理本轮新增信息或修改要求，不要要求研究者重复已经提供的背景。\n"
        "2. 不得虚构地名、机构、样本量、文献、政策文件或研究发现；无法确认处标注 [待确认] 或 [待核验]。\n"
        "3. 输出可直接编辑的 Markdown；不要写客套话、不要输出代码块包裹整篇内容。\n"
        "4. 区分研究范式、方法、框架与待验证假设；问卷题项与访谈问题需贴合已确认的调查对象。"
    )


async def _call_plan_model(
    adapter: LLMAdapter,
    *,
    rules: str,
    title: str,
    brief: dict[str, Any],
    missing_labels: list[str],
    history_text: str,
    request_text: str,
    targets: list[dict[str, str]],
    existing_plan: str,
) -> tuple[str | None, str]:
    if not getattr(adapter, "enabled", False):
        return None, ""
    payload = {
        "项目": title,
        "已确认研究要素": {FIELD_LABELS[key]: value for key, value in brief.items() if str(value or "").strip()},
        "尚未确认": missing_labels,
        "最近对话": history_text,
        "本轮要求": request_text,
        "已有方案": existing_plan,
        "输出章节": [{"标题": target["title"], "写作要求": target["guidance"]} for target in targets],
        "格式要求": _format_requirements(targets),
    }
    try:
        text = await adapter.generate(system=_system_prompt(rules), user=json.dumps(payload, ensure_ascii=False))
        return (text.strip() if isinstance(text, str) and text.strip() else None), ""
    except LLMError as exc:
        logger.warning("research design model call failed: %s", exc)
        return None, str(exc)
    except Exception:
        logger.exception("research design model call failed")
        return None, "模型服务暂时不可用，已改用结构化初稿。"


def _format_requirements(targets: list[dict[str, str]]) -> list[str]:
    keys = {target["key"] for target in targets}
    requirements = [
        "只输出 Markdown 正文，不要解释过程。",
        "以 `# 方案标题` 开头（局部重写时同样输出该标题，便于合并）。",
        "每一节使用 `## 章节标题`，章节标题必须与「输出章节」中的标题一致。",
        f"本次只输出 {len(targets)} 节，正文合计不超过 900 字，避免输出被截断。",
        "需要对比或清单时使用 GFM 表格（不超过 3 行）或分级列表，避免大段文字堆叠。",
    ]
    if "interview" in keys:
        requirements.append("访谈提纲必须包含开场与伦理告知、破冰、3 个核心模块（每模块 2–3 个开放问题与追问方向）与收尾，主问题合计不超过 10 个。")
    if "questionnaire" in keys:
        requirements.append("问卷设计需给出模块—题号—题型—选项或量表与跳题逻辑；若以质性方法为主，说明不采用问卷的理由与替代方案。")
    return requirements


async def _call_answer_model(
    adapter: LLMAdapter,
    *,
    rules: str,
    brief: dict[str, Any],
    plan: str,
    question: str,
    history_text: str,
) -> tuple[str | None, str]:
    if not getattr(adapter, "enabled", False):
        return None, ""
    payload = {
        "已确认研究要素": {FIELD_LABELS[key]: value for key, value in brief.items() if str(value or "").strip()},
        "当前方案": plan[:6000],
        "最近对话": history_text,
        "本轮问题": question,
    }
    try:
        text = await adapter.generate(
            system=(
                "你是田野调查方法顾问。只回答本轮问题，不重写方案、不编造事实；"
                "回答控制在 300 字以内，必要时用短列表。规则约束如下：\n" + rules
            ),
            user=json.dumps(payload, ensure_ascii=False),
        )
        return (text.strip() if isinstance(text, str) and text.strip() else None), ""
    except LLMError as exc:
        return None, str(exc)
    except Exception:
        logger.exception("research design answer failed")
        return None, "模型服务暂时不可用。"


# --------------------------------------------------------------------------- #
# 无模型时的结构化初稿（确定性、可核验，不虚构事实）
# --------------------------------------------------------------------------- #


def _fallback_plan(brief: dict[str, Any], title: str, missing_labels: list[str]) -> str:
    topic = str(brief.get("topic") or "（待确认研究主题）").strip()
    obj = str(brief.get("object") or "[待确认] 调查对象尚未明确").strip()
    scope = str(brief.get("scope") or "[待确认] 调查地点与范围尚未明确").strip()
    output = str(brief.get("output") or "总体调查方案").strip()
    resources = str(brief.get("resources") or "[待确认] 时间周期与团队人数").strip()
    language = str(brief.get("language") or "暂无特殊语言与文化要求").strip()
    body = f"""# {title}

## 研究背景与问题
- 研究主题：{topic}
- 调查场域：{scope}
- 核心研究问题：[待确认] 需补充 1 个主问题与 2–3 个子问题；当前信息不足以推断具体问题。
- 现实背景：[待核验] 调研缘起、既有资料与政策背景需由研究者补充，本方案不代为撰写背景事实。

## 研究目标与对象
- 研究目标：围绕「{topic}」形成可核验的调查发现，并产出{output}。
- 主要调查对象：{obj}

| 对象类别 | 群体特征 | 预计样本量 | 选取方式 | 接触渠道 |
| :--- | :--- | :--- | :--- | :--- |
| 主要对象 | {obj} | [待确认] | 目的抽样 | [待确认] 社区或机构介绍 |
| 关键知情人 | 熟悉情况的组织者或长者 | [待确认] | 关键人物访谈 | [待确认] 熟人引荐 |

## 调查方法与抽样
- 方法组合：以半结构化深度访谈为主，辅以田野观察；是否补充问卷取决于产出目标（当前：{output}）。
- 抽样策略：目的抽样配合滚雪球，覆盖不同角色与代际，避免只访「关键人物」。
- 配套工具：访谈提纲、观察记录表、录音与逐字稿；证据需标注来源、时间与访谈编号。
- 资源条件：{resources}

## 半结构化访谈提纲
### 开场与伦理告知
- 说明身份、研究目的与预计时长；说明匿名处理与随时退出权利；录音需单独征得同意。

### 模块一：经历与实践
1. 您从什么时候开始接触「{topic}」相关的事情？当时的情形是怎样的？
   - 追问：能举一个印象最深的例子吗？

### 模块二：变化与困难
1. 这些年最大的变化是什么？哪些变化对您影响最大？
   - 追问：变化前后具体差别在哪里？当时如何应对？

### 模块三：支持与期待
1. 如果希望这件事继续做下去，最需要哪些支持？
   - 追问：您觉得谁最适合参与推动？需要哪些外部条件？

### 收尾
- 开放补充、滚雪球推荐与致谢；访谈结束 24 小时内补写现场备忘与待核验点。

## 问卷设计
- 当前以质性访谈为主，暂不设置问卷题项；如后续需要覆盖群体分布，建议补充 10–15 题的短问卷（基本信息、参与频次、态度量表、开放题）。
- [待确认] 是否需要问卷、目标样本量与分发方式，需研究者确认后细化。

## 实施计划与伦理规范
- 时间与人力：{resources}
- 阶段安排：[待确认] 前期准备 / 田野实施 / 资料核验 / 分析与撰写，请补充具体日期。
- 质量控制：每日复盘、多源证据三角互证、区分事实与推论。
- 伦理与隐私：知情同意、匿名编号（P01…）、录音单独授权，原始身份映射表与分析文本分开存放。
- 风险预案：拒访、方言沟通、敏感议题与人身安全；语言环境：{language}
"""
    return normalize_plan(body, default_title=title, assumptions=_assumptions_block(missing_labels))


# --------------------------------------------------------------------------- #
# 持久化
# --------------------------------------------------------------------------- #


def get_or_create_design(db: Session, project: Project, user_id: str) -> ResearchDesign:
    design = db.scalar(select(ResearchDesign).where(ResearchDesign.project_id == project.project_id))
    if design is not None:
        return design
    brief: dict[str, Any] = {}
    if (project.topic or "").strip():
        brief["topic"] = project.topic.strip()
    design = ResearchDesign(
        design_id=f"dsg_{uuid4().hex[:12]}",
        project_id=project.project_id,
        owner_user_id=user_id,
        brief_json=brief,
        title=_plan_title(project, brief),
        plan_status="empty",
    )
    db.add(design)
    try:
        db.commit()
    except IntegrityError:
        # 同一项目并发首次进入时，唯一约束保证只有一份工作区。
        db.rollback()
        existing = db.scalar(select(ResearchDesign).where(ResearchDesign.project_id == project.project_id))
        if existing is None:
            raise
        return existing
    db.refresh(design)
    return design


def _ensure_session(db: Session, design: ResearchDesign, project: Project, user_id: str) -> ChatSession:
    if design.session_id:
        session = db.get(ChatSession, design.session_id)
        if session is not None:
            return session
    session = create_chat_session(db, user_id, project.project_id, None, f"研究设计：{project.name}")
    design.session_id = session.session_id
    db.commit()
    return session


def _history_text(db: Session, session_id: str, limit: int = 8, max_chars: int = 400) -> str:
    rows = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.message_id.desc())
        .limit(limit)
    ).all()
    lines: list[str] = []
    for row in reversed(rows):
        content = (row.content or "").strip()
        if len(content) > max_chars:
            content = content[:max_chars] + "…"
        lines.append(f"{'用户' if row.role == 'user' else '助手'}：{content}")
    return "\n".join(lines)


def design_payload(db: Session, design: ResearchDesign, project: Project) -> dict[str, Any]:
    brief = dict(design.brief_json or {})
    missing = missing_fields(brief)
    parsed = split_plan(design.plan_markdown)
    messages: list[dict[str, Any]] = []
    if design.session_id:
        rows = db.scalars(
            select(ChatMessage)
            .where(ChatMessage.session_id == design.session_id)
            .order_by(ChatMessage.created_at.asc(), ChatMessage.message_id.asc())
        ).all()
        for row in rows:
            meta = row.result_json if isinstance(row.result_json, dict) else {}
            messages.append(
                {
                    "message_id": row.message_id,
                    "role": row.role,
                    "content": row.content,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                    "missing_fields": meta.get("missing_fields") or [],
                    "missing_labels": meta.get("missing_labels") or [],
                    "quick_replies": meta.get("quick_replies") or [],
                    "changed_sections": meta.get("changed_sections") or [],
                    "plan_updated": bool(meta.get("plan_updated")),
                    "limitations": meta.get("limitations") or [],
                }
            )
    return {
        "design_id": design.design_id,
        "project_id": design.project_id,
        "session_id": design.session_id,
        "title": parsed["title"] or design.title or _plan_title(project, brief),
        "brief": brief,
        "brief_fields": [
            {"field": key, "label": FIELD_LABELS[key], "value": str(brief.get(key) or ""), "missing": key in missing}
            for key in FIELD_LABELS
        ],
        "missing_fields": missing,
        "missing_labels": [FIELD_LABELS[field] for field in missing],
        "required_missing": _required_missing(missing),
        "plan_markdown": design.plan_markdown or "",
        "plan_version": int(design.plan_version or 0),
        "plan_status": design.plan_status,
        "sections": [
            {"key": section["key"], "title": section["title"], "index": index}
            for index, section in enumerate(parsed["sections"], start=1)
        ],
        "messages": messages,
        "artifact_id": design.artifact_id,
        "updated_at": design.updated_at.isoformat() if design.updated_at else None,
    }


# --------------------------------------------------------------------------- #
# 多轮对话主流程
# --------------------------------------------------------------------------- #


def _is_question(message: str) -> bool:
    return bool(_QUESTION_RE.search(message or ""))


def _has_modify_cue(message: str) -> bool:
    return any(cue in (message or "") for cue in _MODIFY_CUES)


def _full_rewrite_requested(message: str) -> bool:
    return any(cue in (message or "") for cue in _FULL_CUES)


def _draft_requested(message: str) -> bool:
    return any(cue in (message or "") for cue in _DRAFT_CUES)


def _target_sections(message: str) -> set[str]:
    targets: set[str] = set()
    for key, words in _SECTION_KEYWORDS:
        if any(word in (message or "") for word in words):
            targets.add(key)
    return targets


def _sections_for_updates(updates: dict[str, Any]) -> set[str]:
    targets: set[str] = set()
    for field in updates:
        targets.update(_FIELD_SECTIONS.get(field, ()))
    return targets


def _decide_mode(action: str, message: str, has_plan: bool, updates: dict[str, Any], missing: list[str]) -> str:
    if action == "ask":
        return "answer"
    if action == "refine_section":
        return "section"
    if action in {"generate", "regenerate"}:
        return "full"
    if _full_rewrite_requested(message):
        return "full"
    if not has_plan:
        return "full" if (not _required_missing(missing) or _draft_requested(message)) else "follow_up"
    targets = _target_sections(message) | _sections_for_updates(updates)
    if _is_question(message) and not updates and not _has_modify_cue(message):
        return "answer"
    if not targets:
        return "answer"
    return "full" if len(targets) >= 4 else "section"


def _splice_sections(existing_plan: str, generated: str, target_keys: list[str], missing_labels: list[str]) -> str:
    current = split_plan(existing_plan)
    incoming = split_plan(generated)
    incoming_by_key = {section["key"]: section for section in incoming["sections"] if section["key"]}
    sections = []
    for section in current["sections"]:
        key = section["key"]
        replacement = incoming_by_key.get(key) if key in target_keys else None
        sections.append(
            {
                "key": key,
                "title": section["title"],
                "content": (replacement["content"] if replacement and replacement["content"].strip() else section["content"]),
            }
        )
    title = current["title"] or incoming["title"]
    preamble = current["preamble"] or _assumptions_block(missing_labels)
    return assemble_plan(title, preamble, sections)


async def handle_design_turn(
    db: Session,
    *,
    user_id: str,
    project: Project,
    design: ResearchDesign,
    message: str,
    action: str = "auto",
    section: str | None = None,
    usage_recorder: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """处理一轮研究设计对话，返回完整工作区状态。"""

    try:
        adapter = LLMAdapter(usage_recorder=usage_recorder)
    except TypeError:
        adapter = LLMAdapter()

    try:
        rules = load_rule_text("research_design")
    except Exception:  # pragma: no cover - 规则文件缺失时仍然可用
        logger.exception("load research design rules failed")
        rules = ""

    session = _ensure_session(db, design, project, user_id)
    history_text = _history_text(db, session.session_id)
    save_chat_message(db, session.session_id, "user", message, {"intent": "research_design"})

    brief = dict(design.brief_json or {})
    if not str(brief.get("topic") or "").strip() and (project.topic or "").strip():
        brief["topic"] = project.topic.strip()
    updates = extract_brief_updates(message, brief)
    brief.update(updates)
    missing = missing_fields(brief)
    missing_labels = [FIELD_LABELS[field] for field in missing]

    existing_plan = design.plan_markdown or ""
    has_plan = bool(existing_plan.strip())
    mode = _decide_mode(action, message, has_plan, updates, missing)

    title = _plan_title(project, brief, split_plan(existing_plan)["title"] or design.title)
    limitations: list[str] = []
    quick_replies: list[dict[str, str]] = []
    asked: list[str] = []
    changed: list[str] = []
    plan_updated = False
    answer = ""

    if mode == "follow_up":
        answer, quick_replies, asked = build_follow_up(brief, missing)
        design.plan_status = "empty" if not has_plan else design.plan_status
        if not has_plan:
            design.title = _plan_title(project, brief)
        limitations.append("方案尚未生成：仍需确认" + "、".join(FIELD_LABELS[field] for field in missing))
    elif mode in {"full", "section"}:
        targets = list(SECTION_SPECS)
        if mode == "section":
            requested = {section} if section in SECTION_BY_KEY else set()
            requested |= _target_sections(message) | _sections_for_updates(updates)
            targets = [spec for spec in SECTION_SPECS if spec["key"] in requested] or list(SECTION_SPECS)
        fallback_contents = {
            row["key"]: row["content"]
            for row in split_plan(_fallback_plan(brief, title, missing_labels))["sections"]
            if row["key"]
        }
        generated_errors: list[str] = []
        if mode == "full":
            # 六节内容一次生成容易触发模型输出上限而截断，按「方案骨架 / 调查工具」两组分别生成再合并。
            parts: list[str] = []
            for group in (list(SECTION_SPECS[:3]), list(SECTION_SPECS[3:])):
                text, error = await _call_plan_model(
                    adapter,
                    rules=rules,
                    title=title,
                    brief=brief,
                    missing_labels=missing_labels,
                    history_text=history_text,
                    request_text=message,
                    targets=group,
                    existing_plan="",
                )
                if error and error not in generated_errors:
                    generated_errors.append(error)
                if text:
                    parts.append(text)
            new_plan = compose_plan_from_parts(
                parts,
                default_title=title,
                missing_labels=missing_labels,
                fallback_contents=fallback_contents,
            )
            if not parts:
                generated_errors.append("未获得模型生成结果，已输出结构化初稿。")
        else:
            generated, error = await _call_plan_model(
                adapter,
                rules=rules,
                title=title,
                brief=brief,
                missing_labels=missing_labels,
                history_text=history_text,
                request_text=message,
                targets=targets,
                existing_plan=existing_plan,
            )
            if error:
                generated_errors.append(error)
            target_keys = [spec["key"] for spec in targets]
            if generated and has_plan:
                new_plan = _splice_sections(existing_plan, generated, target_keys, missing_labels)
            else:
                new_plan = _splice_sections(existing_plan, _fallback_plan(brief, title, missing_labels), target_keys, missing_labels)

        target_keys = [spec["key"] for spec in targets]
        limitations.extend(generated_errors)
        design.plan_markdown = new_plan
        design.plan_version = int(design.plan_version or 0) + 1
        design.plan_status = "draft"
        # 方案变化后，此前保存到成果中心的版本不再代表最新方案
        design.artifact_id = None
        design.title = split_plan(new_plan)["title"] or title
        plan_updated = True
        changed = (
            [
                section_row["title"]
                for section_row in split_plan(new_plan)["sections"]
                if section_row.get("key") in target_keys
            ]
            if mode == "section"
            else []
        )
        if mode == "full":
            lead = "已根据你补充的信息整体更新研究方案" if has_plan else "已生成研究方案初稿"
        else:
            lead = "已按你的要求局部更新：" + "、".join(changed) if changed else "本轮未改动方案"
        lines = [f"{lead}（v{design.plan_version}）。"]
        if missing_labels:
            lines.append("仍待确认：" + "、".join(missing_labels) + "，已在方案开头标注为待确认假设。")
        if generated_errors:
            lines.append("部分章节未获得模型结果，已使用结构化初稿补齐，可直接编辑或补充后重新生成。")
        lines.append("右侧可查看、编辑、复制，或保存到成果中心。")
        answer = "\n\n".join(lines)
    else:
        answer_text, error = await _call_answer_model(
            adapter,
            rules=rules,
            brief=brief,
            plan=existing_plan,
            question=message,
            history_text=history_text,
        )
        if error:
            limitations.append(error)
        if answer_text:
            answer = answer_text
        else:
            answer = (
                "这项说明暂无法由模型展开，但你的方案已保留。你可以直接补充信息，"
                "或指定要修改的章节（如「访谈提纲」「问卷设计」「实施计划」），我会更新右侧方案。"
            )

    design.brief_json = brief
    design.updated_at = datetime.utcnow()
    db.add(design)
    db.commit()
    db.refresh(design)

    save_chat_message(
        db,
        session.session_id,
        "assistant",
        answer,
        {
            "intent": "research_design",
            "mode": mode,
            "missing_fields": missing,
            "missing_labels": missing_labels,
            "quick_replies": quick_replies,
            "asked_fields": asked,
            "changed_sections": changed,
            "plan_updated": plan_updated,
            "plan_version": int(design.plan_version or 0),
            "limitations": limitations,
        },
    )
    return design_payload(db, design, project)


def update_plan(db: Session, design: ResearchDesign, project: Project, *, plan_markdown: str, title: str | None = None) -> dict[str, Any]:
    content = (plan_markdown or "").strip()
    if not content:
        raise ResearchDesignError("方案内容不能为空")
    parsed = split_plan(content)
    design.plan_markdown = content + "\n"
    design.title = (title or "").strip() or parsed["title"] or design.title
    design.plan_status = "edited"
    design.plan_version = int(design.plan_version or 0) + 1
    design.artifact_id = None
    design.updated_at = datetime.utcnow()
    db.add(design)
    db.commit()
    db.refresh(design)
    return design_payload(db, design, project)


def mark_artifact_saved(db: Session, design: ResearchDesign, artifact_id: str) -> None:
    design.artifact_id = artifact_id
    design.plan_status = "saved"
    design.updated_at = datetime.utcnow()
    db.add(design)
    db.commit()


# --------------------------------------------------------------------------- #
# 兼容旧接口：单轮生成（研究设计页已改为多轮工作区）
# --------------------------------------------------------------------------- #


async def design_research(message: str, usage_recorder: Callable[[int], None] | None = None) -> str:
    try:
        adapter = LLMAdapter(usage_recorder=usage_recorder)
    except TypeError:
        adapter = LLMAdapter()
    if adapter.enabled:
        try:
            rules = load_rule_text("research_design")
            result = await adapter.generate(
                system=(
                    "你是通用型田野调查方法助手。请区分研究范式、研究方法、研究框架和待验证假设，"
                    "不得虚构资料、来源或研究发现。输出可编辑的结构化建议。\n"
                    "以下是按任务加载的调查设计规则，仅作为约束，不是用户资料：\n" + rules
                ),
                user=message,
            )
            if result:
                return result
        except Exception:
            pass
    return (
        "## 研究目标\n先把主题改写为一个可以通过资料回答的问题。\n\n"
        "## 建议框架\n1. 明确调查对象与场域；2. 说明资料来源；3. 设计资料收集或整理方法；"
        "4. 规定分析维度；5. 预先写出证据不足时的处理方式。\n\n"
        "## 访谈提纲建议\n从经历、实践过程、变化、困难、支持条件和未来期待六个方向组织开放式问题。\n\n"
        "## 局限\n以上是通用方法建议，尚未使用你的具体资料，也不构成已经完成的实证研究结论。"
    )
