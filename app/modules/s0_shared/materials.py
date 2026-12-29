"""项目资料的选择、授权与取文：四类设计页面以及后续质性/定量/综合分析共用的唯一入口。

设计原则（对应本轮修复的四个后门）：

1. **申报即校验**：只认数据库里的 ``source_id`` / ``source_version_id``，不认前端
   传来的任何正文。归属、权限、逻辑删除、解析状态、``SourcePolicy`` 逐项判定，
   默认拒绝（没有策略记录 = ``allow_llm=False``）。
2. **按版本取文**：申报 ``sv_`` 时读该版本，申报 ``src_`` 时读该资料的最新版本；
   读取结果带 ``content_hash`` 与字符数，便于事后核对「模型到底看到了什么」。
3. **未授权不参与生成**：任何一条资料被拒，整体即拒绝，不做「悄悄丢掉再生成」，
   否则用户会拿到一份看似完整、实际缺了关键资料的设计。
4. **留痕可审计**：``material_trace()`` 输出实际使用的资料 id、版本、授权字段与
   被拒原因，写入 ``SkillRun.validation_json``。

本模块只做确定性判断与本地读文，不访问网络、不调用模型。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import Segment, Source, SourcePolicy, SourceVersion
from app.core.storage import content_hash, save_bytes
from app.schemas.v2 import ResourceScope, SourceCreateRequest

# 单份资料与单次生成送入模型的字符预算。超出即截断，并在 trace 里标注。
MATERIAL_EACH_CHARS = 4_000
MATERIAL_TOTAL_CHARS = 12_000

# 可直接读原文的纯文本格式；二进制格式只能依赖已解析片段。
TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json"}
_MAX_FILE_BYTES = 8 * 1024 * 1024

PURPOSE_LLM = "llm"
PURPOSE_CLOUD = "cloud"
PURPOSE_DISPLAY = "display"

# 拒绝原因 → 可读说明。前端与错误信息都用同一套措辞，避免两处不一致。
DENIAL_TEXT: dict[str, str] = {
    "missing": "资料不存在或已删除",
    "deleted": "资料已删除，不能参与生成",
    "cross_project": "资料不属于当前项目",
    "not_owner": "资料不属于当前用户",
    "version_mismatch": "申报的版本与资料不匹配",
    "policy_denied": "该资料未授权用于模型处理",
    "cloud_denied": "该资料未授权出域处理",
    "processing": "资料正在解析，请等待处理完成",
    "parse_failed": "资料解析失败，请重新处理后重试",
    "not_parsed": "资料尚未解析，暂不能参与生成",
    "no_content": "资料没有可读取的文本内容",
}


class MaterialDenied(RuntimeError):
    """申报的资料未通过授权或无法取文；整体拒绝生成。"""

    code = "MATERIAL_NOT_AUTHORIZED"

    def __init__(self, denials: Sequence["MaterialDenial"]) -> None:
        self.denials = list(denials)
        detail = "；".join(f"{item.source_id}：{item.message}" for item in self.denials[:5])
        super().__init__("以下资料不能参与生成。" + detail)

    def as_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.code,
            "message": str(self),
            "denied": [item.as_dict() for item in self.denials],
        }


class SourcePolicyView:
    """策略快照；缺失记录时按默认拒绝处理，不继承项目级宽松值。"""

    def __init__(
        self,
        source_id: str,
        *,
        allow_cloud: bool = False,
        allow_llm: bool = False,
        allow_display: bool = True,
        consent_status: str = "unknown",
        policy_version: str = "default-deny",
        note: str = "",
    ) -> None:
        self.source_id = source_id
        self.allow_cloud = allow_cloud
        self.allow_llm = allow_llm
        # 展示授权默认允许，但可以单独撤回：访谈录音/录像被撤权后不能继续播放。
        self.allow_display = allow_display
        self.consent_status = consent_status
        self.policy_version = policy_version
        self.note = note

    def allows(self, purpose: str) -> bool:
        if purpose == PURPOSE_CLOUD:
            return self.allow_cloud
        if purpose == PURPOSE_LLM:
            return self.allow_llm
        if purpose == PURPOSE_DISPLAY:
            return self.allow_display
        return False

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "allow_cloud": self.allow_cloud,
            "allow_llm": self.allow_llm,
            "allow_display": self.allow_display,
            "consent_status": self.consent_status,
            "policy_version": self.policy_version,
        }


def policies_for_sources(db: Session, source_ids: Sequence[str]) -> list[SourcePolicyView]:
    """按资料取策略；没有记录一律视为默认拒绝。"""

    if not source_ids:
        return []
    records = db.scalars(select(SourcePolicy).where(SourcePolicy.source_id.in_(list(source_ids)))).all()
    by_id = {record.source_id: record for record in records}
    views: list[SourcePolicyView] = []
    for source_id in source_ids:
        record = by_id.get(source_id)
        if record is None:
            views.append(SourcePolicyView(source_id))
            continue
        views.append(
            SourcePolicyView(
                source_id,
                allow_cloud=bool(record.allow_cloud),
                allow_llm=bool(record.allow_llm),
                allow_display=bool(record.allow_display),
                consent_status=record.consent_status or "unknown",
                policy_version=record.policy_version or "v1",
                note=record.note or "",
            )
        )
    return views


def normalize_source_refs(db: Session, refs: Sequence[str]) -> list[str]:
    """把 ``source_id`` 与 ``source_version_id`` 统一解析成 ``source_id``（去重保序）。

    契约里同时存在两种写法，策略表只按 ``source_id`` 存；不归一化就会「按版本 id
    查策略查不到 → 落到默认拒绝」，把已授权资料误判为未授权。
    """

    resolved: list[str] = []
    for source_id, _ in split_source_refs(db, refs):
        # 同一资料可能以 src_ 与 sv_ 各申报一次，归一化后必须去重。
        if source_id not in resolved:
            resolved.append(source_id)
    return resolved




def split_source_refs(db: Session, refs: Sequence[str]) -> list[tuple[str, str | None]]:
    """解析成 ``(source_id, 指定版本 id 或 None)``，保持申报顺序并去重。"""

    if not refs:
        return []
    unique: list[str] = []
    for item in refs:
        text = str(item or "").strip()
        if text and text not in unique:
            unique.append(text)

    direct = {
        row[0]
        for row in db.execute(select(Source.source_id).where(Source.source_id.in_(unique))).all()
    }
    pending = [item for item in unique if item not in direct]
    by_version: dict[str, str] = {}
    if pending:
        by_version = {
            row[1]: row[0]
            for row in db.execute(
                select(SourceVersion.source_id, SourceVersion.source_version_id).where(
                    SourceVersion.source_version_id.in_(pending)
                )
            ).all()
        }

    resolved: list[tuple[str, str | None]] = []
    seen: set[tuple[str, str | None]] = set()
    for item in unique:
        if item in direct:
            pair: tuple[str, str | None] = (item, None)
        elif item in by_version:
            pair = (by_version[item], item)
        else:
            # 未知引用原样保留，交由后续归属校验报「不存在」而不是静默丢弃。
            pair = (item, None)
        if pair in seen:
            continue
        seen.add(pair)
        resolved.append(pair)
    return resolved


def resolve_source_versions(db: Session, source_ids: Sequence[str]) -> list[SourceVersion]:
    """把 ``source_id`` 解析为最新版本记录，用于输入快照。"""

    if not source_ids:
        return []
    statement = (
        select(SourceVersion)
        .join(Source, Source.source_id == SourceVersion.source_id)
        .where(Source.source_id.in_(list(source_ids)), Source.deleted_at.is_(None))
        .order_by(SourceVersion.created_at.desc())
    )
    latest: dict[str, SourceVersion] = {}
    for version in db.scalars(statement).all():
        latest.setdefault(version.source_id, version)
    return list(latest.values())


@dataclass
class MaterialDenial:
    source_id: str
    reason: str
    detail: str = ""

    @property
    def message(self) -> str:
        base = DENIAL_TEXT.get(self.reason, self.reason)
        return f"{base}（{self.detail}）" if self.detail else base

    def as_dict(self) -> dict[str, str]:
        return {"source_id": self.source_id, "reason": self.reason, "message": self.message}


@dataclass
class MaterialUsage:
    """一份实际参与生成的资料。``content`` 只用于拼提示词，不写入数据库。"""

    source_id: str
    source_version_id: str
    title: str
    source_type: str
    file_name: str
    process_status: str
    content_source: str
    content_chars: int
    truncated: bool
    policy: SourcePolicyView
    content: str = field(default="", repr=False)

    def trace(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_version_id": self.source_version_id,
            "title": self.title,
            "source_type": self.source_type,
            "file_name": self.file_name,
            "process_status": self.process_status,
            "content_source": self.content_source,
            "content_chars": self.content_chars,
            "truncated": self.truncated,
            "allow_llm": self.policy.allow_llm,
            "allow_cloud": self.policy.allow_cloud,
            "consent_status": self.policy.consent_status,
            "policy_version": self.policy.policy_version,
        }


@dataclass
class MaterialResolution:
    usages: list[MaterialUsage] = field(default_factory=list)
    denials: list[MaterialDenial] = field(default_factory=list)
    requested: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.denials

    def raise_if_denied(self) -> "MaterialResolution":
        if self.denials:
            raise MaterialDenied(self.denials)
        return self

    def as_dict(self) -> dict[str, Any]:
        return {
            "requested": list(self.requested),
            "used": [item.trace() for item in self.usages],
            "denied": [item.as_dict() for item in self.denials],
            "totals": {
                "sources": len(self.usages),
                "content_chars": sum(item.content_chars for item in self.usages),
                "truncated": any(item.truncated for item in self.usages),
                "blocked_before_model": bool(self.denials),
            },
        }


def _read_original_text(version: SourceVersion) -> str | None:
    """纯文本格式直接读原文件；二进制格式返回 ``None``，交由片段还原。"""

    if Path(version.file_name or "").suffix.lower() not in TEXT_SUFFIXES:
        return None
    try:
        path = Path(version.storage_key).resolve()
        if not path.is_file() or path.stat().st_size > _MAX_FILE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def read_version_text(db: Session, version: SourceVersion) -> tuple[str | None, str]:
    """返回 ``(正文, 来源)``；来源取 ``original_file`` / ``segments`` / ``unavailable``。"""

    original = _read_original_text(version)
    if original is not None and original.strip():
        return original, "original_file"
    segments = list(
        db.scalars(
            select(Segment)
            .where(Segment.source_version_id == version.source_version_id)
            .order_by(Segment.ordinal)
        ).all()
    )
    joined = "\n\n".join(
        (item.original_text or "").strip() for item in segments if (item.original_text or "").strip()
    )
    if joined.strip():
        return joined, "segments"
    return None, "unavailable"


def _latest_version(db: Session, source_id: str) -> SourceVersion | None:
    return db.scalar(
        select(SourceVersion)
        .where(SourceVersion.source_id == source_id)
        .order_by(SourceVersion.version_number.desc(), SourceVersion.created_at.desc())
    )


def resolve_materials(
    db: Session,
    *,
    project_id: str | None,
    user_id: str,
    refs: Sequence[str],
    purpose: str = PURPOSE_LLM,
    max_chars_each: int = MATERIAL_EACH_CHARS,
    max_chars_total: int = MATERIAL_TOTAL_CHARS,
    strict: bool = False,
) -> MaterialResolution:
    """校验并读取申报的资料。

    ``strict=True`` 时只要有一条被拒就抛 :class:`MaterialDenied`——生成链路必须用
    strict，因为「少一份资料照样出结果」正是本轮要堵的漏洞。
    """

    resolution = MaterialResolution(requested=[str(item) for item in refs if str(item).strip()])
    if not refs:
        return resolution

    remaining = max_chars_total
    for source_id, version_id in split_source_refs(db, refs):
        source = db.get(Source, source_id)
        if source is None:
            resolution.denials.append(MaterialDenial(source_id, "missing"))
            continue
        if source.deleted_at is not None:
            resolution.denials.append(MaterialDenial(source_id, "deleted"))
            continue
        if project_id and source.project_id != project_id:
            resolution.denials.append(MaterialDenial(source_id, "cross_project"))
            continue
        if not project_id and source.owner_user_id != user_id:
            resolution.denials.append(MaterialDenial(source_id, "not_owner"))
            continue

        version = db.get(SourceVersion, version_id) if version_id else _latest_version(db, source_id)
        if version is None:
            resolution.denials.append(MaterialDenial(source_id, "missing", "无版本记录"))
            continue
        if version.source_id != source_id:
            resolution.denials.append(MaterialDenial(source_id, "version_mismatch", version_id or ""))
            continue

        policy = policies_for_sources(db, [source_id])[0]
        if not policy.allows(purpose):
            resolution.denials.append(
                MaterialDenial(
                    source_id,
                    "cloud_denied" if purpose == PURPOSE_CLOUD else "policy_denied",
                    f"策略 {policy.policy_version}",
                )
            )
            continue

        status = (version.process_status or "").upper()
        if status == "DELETED":
            resolution.denials.append(MaterialDenial(source_id, "deleted"))
            continue
        if status == "PROCESSING":
            resolution.denials.append(MaterialDenial(source_id, "processing"))
            continue
        if status == "FAILED":
            resolution.denials.append(MaterialDenial(source_id, "parse_failed"))
            continue

        text, content_source = read_version_text(db, version)
        if status == "UPLOADED" and content_source != "original_file":
            resolution.denials.append(MaterialDenial(source_id, "not_parsed", "待处理"))
            continue
        if not text or not text.strip():
            resolution.denials.append(
                MaterialDenial(source_id, "not_parsed" if status != "READY" else "no_content")
            )
            continue

        body = text.strip()
        budget = max(0, min(max_chars_each, remaining))
        truncated = len(body) > budget
        if budget <= 0:
            resolution.denials.append(MaterialDenial(source_id, "no_content", "本轮字符预算已用完"))
            continue
        body = body[:budget]
        remaining -= len(body)
        resolution.usages.append(
            MaterialUsage(
                source_id=source_id,
                source_version_id=version.source_version_id,
                title=source.title or version.file_name or source_id,
                source_type=source.source_type or "",
                file_name=version.file_name or "",
                process_status=status,
                content_source=content_source,
                content_chars=len(body),
                truncated=truncated,
                policy=policy,
                content=body,
            )
        )

    if strict:
        resolution.raise_if_denied()
    return resolution


def build_material_prompt_block(resolution: MaterialResolution) -> str:
    """把已授权资料拼成提示词片段；未授权资料在调用前就已被拦下。"""

    if not resolution.usages:
        return ""
    lines = [
        "【本次已授权参与生成的资料原文】",
        "以下内容由用户在资料选择器中显式勾选并确认模型处理授权，可直接作为设计依据。",
        "引用时请指明来源编号（如 S1）与原文措辞；不要扩写、不要补造未出现的数字或结论。",
    ]
    for index, usage in enumerate(resolution.usages, start=1):
        header = (
            f"--- S{index} ｜ {usage.title} ｜ 类型 {usage.source_type or '未标注'} ｜ "
            f"版本 {usage.source_version_id} ｜ {usage.content_chars} 字"
            + ("（已截断）" if usage.truncated else "")
            + " ---"
        )
        lines.append(header)
        lines.append(usage.content)
    return "\n".join(lines)


def project_materials(db: Session, *, project_id: str, purpose: str = PURPOSE_LLM) -> list[dict[str, Any]]:
    """资料选择器用的统一列表：文件类型、解析状态、模型处理授权状态一次给全。"""

    sources = db.scalars(
        select(Source)
        .where(Source.project_id == project_id, Source.deleted_at.is_(None))
        .order_by(Source.created_at.desc())
    ).all()
    if not sources:
        return []

    source_ids = [item.source_id for item in sources]
    policies = {view.source_id: view for view in policies_for_sources(db, source_ids)}
    latest: dict[str, SourceVersion] = {}
    for version in db.scalars(
        select(SourceVersion)
        .where(SourceVersion.source_id.in_(source_ids))
        .order_by(SourceVersion.created_at.desc())
    ).all():
        latest.setdefault(version.source_id, version)

    items: list[dict[str, Any]] = []
    for source in sources:
        version = latest.get(source.source_id)
        policy = policies[source.source_id]
        status = (version.process_status or "UPLOADED").upper() if version else "UPLOADED"
        items.append(
            {
                "source_id": source.source_id,
                "source_version_id": version.source_version_id if version else "",
                "title": source.title,
                "source_type": source.source_type or "",
                "file_name": version.file_name if version else "",
                "file_suffix": Path(version.file_name or "").suffix.lower() if version else "",
                "process_status": status,
                "index_status": version.index_status if version else "NOT_INDEXED",
                "created_at": source.created_at.isoformat() if source.created_at else "",
                "allow_llm": policy.allow_llm,
                "allow_cloud": policy.allow_cloud,
                "consent_status": policy.consent_status,
                "policy_version": policy.policy_version,
                "policy_declared": policy.policy_version != "default-deny",
                "authorized_for_purpose": policy.allows(purpose),
                "usable": status == "READY" and policy.allows(purpose),
            }
        )
    return items


def register_text_material(
    db: Session,
    *,
    project_id: str,
    user_id: str,
    title: str,
    text: str,
    source_type: str = "reference_text",
    allow_llm: bool = False,
    sensitivity: str = "normal",
    note: str = "",
) -> dict[str, Any]:
    """把用户粘贴的参考资料登记为项目资料，并一次性写定授权策略。

    这是「不允许通过 existing_protocol 直接绕过」的替代路径：粘贴文本必须先落成
    ``Source`` + ``SourceVersion``，再由用户确认模型处理授权，之后才能被生成链路取用。
    """

    body = (text or "").strip()
    if not body:
        raise ValueError("粘贴内容为空")
    if len(body) > 400_000:
        raise ValueError("粘贴内容超过 40 万字符，请改为上传文件")

    from app.modules.m2_data_processing.service import create_source_version

    request = SourceCreateRequest(
        resource_scope=ResourceScope.project,
        source_type=source_type or "reference_text",
        title=(title or "粘贴参考资料").strip()[:300],
        sensitivity=sensitivity,
    )
    file_name = f"{request.title[:60] or '粘贴参考资料'}.txt"
    source, version = create_source_version(
        db,
        user_id=user_id,
        project_id=project_id,
        request=request,
        file_name=file_name,
        data=body.encode("utf-8"),
    )
    # 纯文本无需解析，直接可读；索引仍待建立，避免被误当作可检索资料。
    version.process_status = "READY"
    version.index_status = "NOT_INDEXED"
    version.metadata_json = {"origin": "pasted_text", "chars": len(body)}

    record = db.scalar(select(SourcePolicy).where(SourcePolicy.source_id == source.source_id))
    if record is None:
        record = SourcePolicy(policy_id=f"pol_{uuid4().hex[:16]}", source_id=source.source_id)
        db.add(record)
    record.consent_status = "granted" if allow_llm else "unknown"
    record.allow_llm = bool(allow_llm)
    record.allow_cloud = False
    record.allow_display = True
    record.sensitivity = sensitivity
    record.policy_version = "v1-pasted-text"
    record.decided_by = user_id
    record.note = note or ("粘贴登记：作者本人确认可用于模型处理" if allow_llm else "粘贴登记：未确认模型处理授权")
    db.commit()
    db.refresh(source)
    db.refresh(version)
    return {
        "source_id": source.source_id,
        "source_version_id": version.source_version_id,
        "title": source.title,
        "file_name": version.file_name,
        "chars": len(body),
        "allow_llm": record.allow_llm,
        "consent_status": record.consent_status,
        "content_hash": content_hash(body.encode("utf-8")),
    }


def assert_no_free_reference_text(payload: dict[str, Any]) -> None:
    """拦截「直接把参考文本塞进输入契约」的老路径。

    这些字段曾经是便捷入口，但同时是一条绕过 ``SourcePolicy`` 的旁路：正文进了
    提示词，却没有任何 ``source_id`` 可以被授权校验。现在一律要求先登记为资料。
    """

    legacy = {
        "existing_protocol": "已有访谈提纲",
        "existing_instrument": "已有问卷说明",
        "provided_scales": "已获授权的量表文本",
        "existing_inputs": "已有材料",
    }
    hits: list[str] = []
    for key, label in legacy.items():
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            hits.append(label)
        elif isinstance(value, (list, tuple)) and any(str(item).strip() for item in value):
            hits.append(label)
    if hits:
        raise ValueError(
            "以下内容不能以文本形式直接提交："
            + "、".join(hits)
            + "。请先在「参考资料」中选择「粘贴文本」，登记为项目资料并确认模型处理授权后再选择它。"
        )
