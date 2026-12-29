"""Skill 执行器。

执行顺序与 ``docs/方案 3.3`` 一致：权限 → 版本 → 输入契约 → 快照 → 工具授权
→ 输出契约 → 证据校验 → 落库。任何一步失败都写入 ``SkillRun``，便于管理后台
定位；失败原因不含密钥。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any, Callable, Sequence
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import (
    ExternalCallAudit,
    Project,
    SkillRun,
    SkillVersion,
    Source,
    SourceVersion,
)
from app.skills.errors import (
    CloudNotAllowed,
    DomainNotAllowed,
    InvalidInput,
    LlmNotAllowed,
    ManifestInvalid,
    PathNotAllowed,
    PermissionDenied,
    SchemaInvalid,
    SkillError,
    SourceConsentRequired,
    ToolNotAllowed,
)
from app.modules.s0_shared.materials import (
    SourcePolicyView,
    normalize_source_refs,
    policies_for_sources,
    resolve_source_versions,
)
from app.skills.registry import enabled_version, manifest_for, package_dir
from app.skills.schemas import get_input_contract, get_output_contract
from app.skills.tool_broker import TOOL_CATALOG, EGRESS_CLOUD, EGRESS_LLM, authorize_tool
from app.skills.validators import validate_evidence_refs

SECRET_PATTERN = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|AKID[A-Za-z0-9]{8,}|[A-Za-z0-9]{32,})")

# 预检失败时按原始错误码抛回对应异常，避免所有出域拦截都被压成 SKILL_ERROR。
ERROR_BY_CODE: dict[str, type[SkillError]] = {
    CloudNotAllowed.code: CloudNotAllowed,
    LlmNotAllowed.code: LlmNotAllowed,
    SourceConsentRequired.code: SourceConsentRequired,
    ToolNotAllowed.code: ToolNotAllowed,
    DomainNotAllowed.code: DomainNotAllowed,
    PathNotAllowed.code: PathNotAllowed,
}


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def hash_payload(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def redact(text: str) -> str:
    """把可能泄漏的密钥形态替换掉；用于错误信息与审计文本。"""

    return SECRET_PATTERN.sub("***", text or "")


# 策略快照类型与查询函数已上移到 app.modules.s0_shared.materials：生成链路与执行器
# 必须共用同一套「默认拒绝」判断，两份实现迟早会漂移。这里通过导入保留原名字，
# 历史调用方（from app.skills.executor import SourcePolicyView）不受影响。
_normalize_source_refs = normalize_source_refs


def _declared_source_ids(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("authorized_source_ids") or payload.get("source_version_ids") or []
    if not isinstance(raw, (list, tuple)):
        raise InvalidInput("authorized_source_ids 必须是列表")
    return [str(item) for item in raw if str(item).strip()]


def _declared_literature_ids(payload: dict[str, Any]) -> list[str]:
    """题录 id 不参与 SourcePolicy（题录不是 Source），但要留痕以便审计。"""

    raw = payload.get("literature_ids") or []
    if not isinstance(raw, (list, tuple)):
        raise InvalidInput("literature_ids 必须是列表")
    return [str(item) for item in raw if str(item).strip()]


def _assert_sources_belong_to_scope(
    db: Session,
    source_ids: Sequence[str],
    *,
    project_id: str | None,
    user_id: str,
) -> None:
    """申报的资料必须属于当前项目（或当前用户），否则等于借申报读别人的资料。"""

    if not source_ids:
        return
    rows = db.execute(
        select(
            Source.source_id,
            Source.project_id,
            Source.owner_user_id,
            Source.deleted_at,
        ).where(Source.source_id.in_(list(source_ids)))
    ).all()
    found = {row.source_id: row for row in rows}

    missing = sorted(set(source_ids) - set(found))
    if missing:
        raise PermissionDenied("申报的资料不存在或已删除：" + ", ".join(missing[:5]))

    # 逻辑删除的资料仍留在库里供历史引用回溯，但绝不能再参与新的生成。
    removed = sorted(row.source_id for row in rows if row.deleted_at is not None)
    if removed:
        raise PermissionDenied("以下资料已删除，不能参与生成：" + ", ".join(removed[:5]))

    if project_id:
        foreign = sorted(row.source_id for row in rows if row.project_id != project_id)
        if foreign:
            raise PermissionDenied("以下资料不属于当前项目，禁止申报：" + ", ".join(foreign[:5]))
        return

    not_mine = sorted(row.source_id for row in rows if row.owner_user_id != user_id)
    if not_mine:
        raise PermissionDenied("以下资料不属于当前用户，禁止申报：" + ", ".join(not_mine[:5]))


def _validate_project(db: Session, project_id: str | None, user_id: str) -> Project | None:
    if not project_id:
        return None
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise PermissionDenied("项目不存在或不属于当前用户")
    return project


def _check_egress_feasibility(
    manifest: Any,
    policies: Sequence[SourcePolicyView],
) -> dict[str, Any]:
    """预先判断出域是否可行，结果写入 validation_json，不在此处中断。"""

    blocked: list[dict[str, str]] = []
    for tool_name in manifest.allowed_tools:
        spec = TOOL_CATALOG[tool_name]
        if spec.egress not in (EGRESS_CLOUD, EGRESS_LLM):
            continue
        try:
            authorize_tool(
                manifest,
                tool_name,
                source_policies=policies,
                external_calls_enabled=settings.external_calls_enabled,
                default_allow_cloud=settings.default_allow_cloud,
                default_allow_llm=settings.default_allow_llm,
            )
        except SkillError as exc:
            blocked.append({"tool": tool_name, "error_code": exc.code, "message": redact(exc.message)})
    return {"blocked_egress_tools": blocked}


def _build_snapshot(
    record: SkillVersion,
    manifest: Any,
    contract: Any,
    validated_input: Any,
    source_versions: Sequence[SourceVersion],
    policies: Sequence[SourcePolicyView],
    standard_snapshot: list[Any] | None,
) -> dict[str, Any]:
    return {
        "skill_id": record.skill_id,
        "skill_version": record.version,
        "skill_version_id": record.skill_version_id,
        "manifest_hash": record.content_hash,
        "contract_task": contract.task,
        "input_contract": contract.input_contract,
        "output_contract": contract.output_contract,
        "payload": validated_input.model_dump(mode="json"),
        "source_versions": [
            {
                "source_version_id": version.source_version_id,
                "source_id": version.source_id,
                "content_hash": version.content_hash,
                "derivative_type": version.derivative_type,
            }
            for version in source_versions
        ],
        "policy_snapshot": [policy.as_dict() for policy in policies],
        "standard_snapshot": standard_snapshot or [],
        "prompt_version": settings.prompt_version,
        "model_version": settings.model_version,
    }


def _parse_model_output(raw: Any, output_contract: type, *, context: dict | None = None) -> Any:
    """把模型返回值转成契约对象；JSON 非法或字段缺失都在这里被拦下。"""

    payload = raw
    if isinstance(raw, str):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SchemaInvalid(f"模型返回的不是合法 JSON：{exc.msg}") from exc
    if not isinstance(payload, dict):
        raise SchemaInvalid("模型返回必须是一个 JSON 对象")
    try:
        return output_contract.model_validate(payload, context=context)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
            for error in exc.errors()
        )
        raise SchemaInvalid(f"输出不符合契约：{problems}") from exc


def _collect_evidence_refs(output: Any) -> list[Any]:
    """收集输出中需要定位校验的证据引用。"""

    refs: list[Any] = []
    assignments = getattr(output, "assignments", None)
    if assignments:
        for item in assignments:
            evidence = getattr(item, "evidence", None)
            if evidence is not None:
                refs.append(evidence)
    return refs


def record_external_call(
    db: Session,
    *,
    provider: str,
    operation: str,
    skill_run_id: str | None = None,
    request_payload: Any | None = None,
    status: str = "SUCCEEDED",
    status_code: int | None = None,
    latency_ms: int | None = None,
    usage: dict[str, Any] | None = None,
    cost_estimate: str = "",
    provider_request_id: str | None = None,
    error_code: str | None = None,
    commit: bool = True,
) -> ExternalCallAudit:
    """记录一次外部调用。

    只保存请求哈希与用量，不保存请求正文，因此不会把密钥或访谈原文写进审计表。
    """

    audit = ExternalCallAudit(
        call_id=f"eca_{uuid4().hex}",
        skill_run_id=skill_run_id,
        provider=provider,
        operation=operation,
        request_hash=hash_payload(request_payload) if request_payload is not None else "",
        provider_request_id=provider_request_id,
        status=status,
        status_code=status_code,
        latency_ms=latency_ms,
        usage_json=usage or {},
        cost_estimate=cost_estimate,
        error_code=error_code,
    )
    db.add(audit)
    if commit:
        db.commit()
    return audit


def run_skill(
    db: Session,
    *,
    skill_id: str,
    user_id: str,
    payload: dict[str, Any],
    project_id: str | None = None,
    mode: str = "validate",
    llm_callable: Callable[[dict[str, Any]], Any] | None = None,
    standard_task: str | None = None,
    task_id: str | None = None,
    evidence_source_version_ids: Sequence[str] = (),
    allow_tools: Sequence[str] | None = None,
    contract_task: str | None = None,
    raise_on_error: bool = True,
    commit: bool = True,
) -> SkillRun:
    """执行（或仅校验）一次 Skill。

    ``mode="validate"`` 只校验契约、权限与证据结构，不产生任何外部调用；
    ``mode="execute"`` 需要调用方注入 ``llm_callable``，便于测试与后续接入
    现有 DeepSeek 适配器。

    ``contract_task`` 选择使用版本内的哪一项能力契约：默认（``None``）走主契约；
    同一版本声明了多项能力时（如混合方法的「设计」与「整合」），调用方必须显式
    指定，否则设计输入会被拿去套整合契约而必然失败。
    """

    record = enabled_version(db, skill_id)
    manifest = manifest_for(record)
    contract = manifest.contract_for(contract_task)
    project = _validate_project(db, project_id, user_id)

    input_contract = get_input_contract(contract.input_contract)
    output_contract = get_output_contract(contract.output_contract)
    if input_contract is None or output_contract is None:
        raise ManifestInvalid(
            f"契约未注册：input={contract.input_contract}, output={contract.output_contract}"
        )

    skill_run = SkillRun(
        skill_run_id=f"skr_{uuid4().hex}",
        skill_version_id=record.skill_version_id,
        project_id=project.project_id if project else None,
        task_id=task_id,
        created_by=user_id,
        status="RUNNING",
        started_at=datetime.utcnow(),
    )
    db.add(skill_run)
    db.flush()

    try:
        if len(canonical_json(payload)) > settings.skill_run_max_input_chars:
            raise InvalidInput(f"输入超过上限 {settings.skill_run_max_input_chars} 字符")

        try:
            validated = input_contract.model_validate(payload)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
                for error in exc.errors()
            )
            raise InvalidInput(f"输入不符合契约：{problems}") from exc

        requested = set(allow_tools or [])
        if requested:
            outside = sorted(requested - set(manifest.allowed_tools))
            if outside:
                raise ToolNotAllowed("本次调用申请了未在 manifest 中声明的工具：" + ", ".join(outside))

        declared_refs = _declared_source_ids(validated.model_dump(mode="json"))
        # Derived analyses reference upstream runs instead of declaring files directly.
        declared_refs.extend(evidence_source_version_ids)
        declared_ids = _normalize_source_refs(db, declared_refs)
        declared_literature = _declared_literature_ids(validated.model_dump(mode="json"))
        # 申报即校验归属：不允许拿别的项目/别人的 source_id 借道取资料。
        _assert_sources_belong_to_scope(
            db, declared_ids, project_id=project.project_id if project else None, user_id=user_id
        )
        policies = policies_for_sources(db, declared_ids)
        source_versions = resolve_source_versions(db, declared_ids)
        if evidence_source_version_ids:
            from app.core.db_models import SourceVersion

            upstream = [db.get(SourceVersion, key) for key in dict.fromkeys(evidence_source_version_ids)]
            if any(not row or row.source_id not in declared_ids for row in upstream):
                raise PermissionDenied("上游资料版本不存在或不属于本次分析")
            pinned = {row.source_id for row in upstream}
            source_versions = [v for v in source_versions if v.source_id not in pinned] + upstream

        standard_snapshot: list[Any] | None = None
        if standard_task:
            from app.standards.loader import snapshot as standard_snapshot_for

            standard_snapshot = standard_snapshot_for(standard_task)

        snapshot = _build_snapshot(
            record, manifest, contract, validated, source_versions, policies, standard_snapshot
        )
        skill_run.input_snapshot = snapshot
        skill_run.input_hash = hash_payload(snapshot)

        feasibility = _check_egress_feasibility(manifest, policies)

        if mode not in {"validate", "execute"}:
            raise InvalidInput(f"未知执行模式：{mode}")

        if mode == "validate":
            skill_run.status = "VALIDATED"
            skill_run.validation_json = {
                "mode": "validate",
                **feasibility,
                "declared_source_ids": declared_ids,
                "declared_literature_ids": declared_literature,
                "source_policies": [view.as_dict() for view in policies],
            }
            skill_run.finished_at = datetime.utcnow()
            if commit:
                db.commit()
            return skill_run

        if llm_callable is None:
            raise InvalidInput("execute 模式必须提供可调用的模型适配器")

        # 执行模式：先确保所有需要出域的工具确实被授权，避免“先调用再拒绝”。
        if feasibility["blocked_egress_tools"]:
            first = feasibility["blocked_egress_tools"][0]
            error_class = ERROR_BY_CODE.get(first["error_code"], SkillError)
            raise error_class(first["message"])

        call_catalog = [
            spec.name for spec in manifest.tool_specs if spec.egress in (EGRESS_CLOUD, EGRESS_LLM)
        ]
        for tool_name in call_catalog:
            authorize_tool(
                manifest,
                tool_name,
                source_policies=policies,
                external_calls_enabled=settings.external_calls_enabled,
                default_allow_cloud=settings.default_allow_cloud,
                default_allow_llm=settings.default_allow_llm,
                storage_root=settings.storage_path,
            )

        raw_output = llm_callable(
            {
                "manifest": manifest.model_dump(),
                "skill_md_path": str(package_dir(record) / "SKILL.md"),
                "input": validated.model_dump(mode="json"),
                "input_snapshot_hash": skill_run.input_hash,
            }
        )
        output = _parse_model_output(raw_output, output_contract, context=validated.model_dump(mode="json"))
        output.skill_id = record.skill_id
        output.skill_version = record.version

        evidence_refs = _collect_evidence_refs(output)
        evidence_checks = (
            validate_evidence_refs(
                db,
                evidence_refs,
                declared_source_version_ids=[v.source_version_id for v in source_versions],
            )
            if evidence_refs
            else []
        )

        skill_run.output_json = output.model_dump(mode="json")
        skill_run.validation_json = {
            "mode": "execute",
            **feasibility,
            "evidence_checks": evidence_checks,
            "contract_task": contract.task,
            "contract": contract.output_contract,
            "declared_source_ids": declared_ids,
            "declared_literature_ids": declared_literature,
            "source_policies": [view.as_dict() for view in policies],
        }
        skill_run.status = "SUCCEEDED"
        skill_run.finished_at = datetime.utcnow()
        if commit:
            db.commit()
        return skill_run

    except SkillError as exc:
        skill_run.status = "FAILED"
        skill_run.error_code = exc.code
        skill_run.error_message = redact(exc.message)
        skill_run.finished_at = datetime.utcnow()
        if commit:
            db.commit()
        if raise_on_error:
            raise
        return skill_run
    except Exception as exc:  # 未预期错误也要留痕并脱敏
        skill_run.status = "FAILED"
        skill_run.error_code = "SKILL_ERROR"
        skill_run.error_message = redact(str(exc))
        skill_run.finished_at = datetime.utcnow()
        if commit:
            db.commit()
        raise
