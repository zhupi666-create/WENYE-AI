"""Additional fieldwork constraints for the 1.1 interview package only."""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, ValidationInfo, model_validator

from .design_studio import ConsentItem, InterviewDesignOutput, InterviewModule, InterviewQuestion, PretestStep


class SupportingQuestion(InterviewQuestion):
    kind: Literal["opening", "warmup", "closing", "demographic"]
    estimated_minutes: float = Field(gt=0, allow_inf_nan=False)


class FieldQuestion(InterviewQuestion):
    kind: Literal["core"]
    linked_research_question: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    probes: list[str] = Field(min_length=2, max_length=3)
    audience: list[str] = Field(min_length=1)
    priority: Literal["essential", "optional"]
    listen_for: str = Field(min_length=1)
    deeper_probe: str = Field(min_length=1)
    estimated_minutes: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_core(self) -> "FieldQuestion":
        if not self.audience or not all(self.audience) or not self.listen_for or not self.purpose:
            raise ValueError(f"{self.question_id} 缺少适用对象、记录线索或提问目的")
        if not 2 <= len(self.probes) <= 3 or len(set(self.probes)) != len(self.probes) or not all(self.probes):
            raise ValueError(f"{self.question_id} 需提供 2–3 个不同的追问")
        if not self.deeper_probe or self.deeper_probe in self.probes:
            raise ValueError(f"{self.question_id} 缺少独立的深入探测")
        for phrase in [self.text, *self.probes, self.deeper_probe]:
            if re.search(r"难道|您也同意|是不是也觉得|您是否认同|您是否同意|对不对[?？]|你不觉得|您不觉得", phrase):
                raise ValueError(f"{self.question_id} 疑似诱导回答，请改为中性问法")
        if len(re.findall(r"[?？]", self.text)) > 1:
            raise ValueError(f"{self.question_id} 主问 text 只能问一件事，最多一个问号，其他问句移入 probes")
        return self


class FieldModule(InterviewModule):
    questions: list[Annotated[FieldQuestion | SupportingQuestion, Field(discriminator="kind")]] = Field(min_length=1)


class InterviewProtocolOutput(InterviewDesignOutput):
    modules: list[FieldModule] = Field(min_length=1)
    consent_items: list[ConsentItem] = Field(min_length=6)
    pretest_plan: list[PretestStep] = Field(min_length=3, max_length=3)
    quality_checks: list[str] = Field(min_length=1)
    design_rationale: str = Field(min_length=1)
    ethics_notes: list[str] = Field(min_length=1)
    field_note_template: list[str] = Field(min_length=1)
    limitations: list[str] = Field(min_length=1)
    review_status: Literal["PENDING"] = "PENDING"

    def _review_prompts(self, core: list[FieldQuestion], request: dict) -> list[str]:
        """Ambiguous wording calls for human review rather than automatic rejection."""
        checks = []
        for q in core:
            if re.search(r"吗[？?]+$", q.text) and not re.search(r"请(?:讲|说|描述)|怎么|如何|什么|哪些|能否介绍", q.text):
                checks.append(f"{q.question_id} 可能只得到肯定或否定回答。试问一次实际经过，必要时把事实确认放入追问。")
            if re.search(r"(?:和|与|或|以及|、).{1,15}(?:作用|影响|看法|评价|变化)", q.text):
                checks.append(f"{q.question_id} 请核对是否同时问了两件事。若两者能分别回答，先问其中一件。")
        if len(set(request.get("target_participants", []))) > 1 and len({frozenset(q.audience) for q in core}) == 1:
            checks.append("各类受访者共用全部主问。请核对追问是否按各自能亲历的情况分支。")
        if request.get("sensitive_topics"):
            checks.append("敏感题须先征询意愿，核对可跳过的话术、暂停记录的办法及撤回渠道。")
        if request.get("interview_mode") == "group":
            checks.append("小组讨论前请说明组内保密局限，确认不发言的权利及分开访谈的选择。")
        return checks

    @model_validator(mode="after")
    def check_protocol(self, info: ValidationInfo) -> "InterviewProtocolOutput":
        request = info.context or {}
        issues = []
        questions = [q for m in self.modules for q in m.questions]
        core = [q for q in questions if q.kind == "core"]
        if len({m.module_id for m in self.modules}) != len(self.modules):
            issues.append("模块编号重复")
        if len({q.question_id for q in questions}) != len(questions):
            issues.append("问题编号必须全局唯一")
        if any(q.module_id != m.module_id for m in self.modules for q in m.questions):
            issues.append("题目所属模块与外层模块不一致")
        kinds = [q.kind for q in questions]
        last_core = max(i for i, kind in enumerate(kinds) if kind == "core")
        if (kinds[0] != "opening" or kinds[-1] != "closing" or "warmup" not in kinds[:kinds.index("core")]
                or "closing" in kinds[:last_core]):
            issues.append("依次安排 opening、warmup、core、closing")
        essential = [q for q in core if q.priority == "essential"]
        if not essential:
            issues.append("至少保留一个 essential 核心题")
        targets = set(request.get("target_participants") or [])
        if targets - {a for q in core for a in q.audience}:
            issues.append("核心题 audience 须逐字覆盖输入的所有受访类别")
        minutes = sum(q.estimated_minutes for q in questions)
        if minutes > int(request.get("duration_minutes", 480)) + 1e-6:
            issues.append(f"各题合计 {minutes:g} 分钟，超过单场预算，请缩减")
        if not all(all(items) for items in (self.quality_checks, self.ethics_notes, self.field_note_template, self.limitations)):
            issues.append("自查、伦理、记录项和局限不能使用空文本")
        consent = {c.item_id: c for c in self.consent_items}
        missing = {"purpose", "voluntary", "recording", "privacy", "storage", "reuse"} - consent.keys()
        if missing or len(consent) != len(self.consent_items):
            issues.append("同意事项编号重复或缺失 " + "、".join(sorted(missing)))
        for key in ("recording", "reuse"):
            if key in consent and (consent[key].mandatory or not consent[key].requires_explicit_consent):
                issues.append(f"{key} 必须可拒绝且单独征询")
        if any(re.search("已获(?:得)?(?:受访者)?(?:知情)?同意|已通过伦理审批", c.text) for c in self.consent_items):
            issues.append("不得把待征询事项写成已授权")
        if [p.stage for p in self.pretest_plan] != ["expert_review", "cognitive_interview", "small_pilot"]:
            issues.append("预测试按专家、认知访谈、小型试访三个阶段依次填写")
        if any(not (p.participants and p.method and p.focus and all(p.focus) and p.revision_trigger) for p in self.pretest_plan):
            issues.append("预测试缺少对象、方法、核查重点或修订条件")
        if info.context is not None and self.revision_log and not (request.get("authorized_source_ids") or request.get("revision_note")):
            issues.append("没有原稿或修订要求时 revision_log 必须为空")
        if any(not (r.changed and r.reason and r.based_on) for r in self.revision_log):
            issues.append("修订记录须给出改动、理由和依据")
        if issues:
            raise ValueError("；".join(issues))
        self.open_questions = list(dict.fromkeys([*self.open_questions, *self._review_prompts(core, request)]))
        return self
