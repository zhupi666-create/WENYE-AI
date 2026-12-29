"""阶段六A：统一成果核验。

「报告写完」和「报告可信」是两件事。阶段五只在解释文本这一层做了数值对账，
到了成果层面还缺四类检查：

1. **数据**：报告里写出的统计量，必须能在绑定的 ``StatResult`` 里找到原值；
   数据集若在报告出具后换过版本，必须明说「旧结果不能代表新数据」。
2. **引文**：正文里的 ``[ev_...]`` 必须真实存在、来源未删除，而且**原文里
   确实能定位到这句话**——不是把 id 写上就算有据。
3. **结论**：质性结论引用的是不是已审核编码；混合结论的每一行是不是两侧
   都有可追溯证据。单方法发现混进整合结论要报错。
4. **版本**：成果绑定的输入版本与分析运行当时的输入是否一致；设计稿出了
   新版而成果仍停在第 N 版时要提示。

核验只回答「能不能对上」，不回答「内容对不对」，也**永不**把成果标成可信。
`trusted` 恒为 False，最终由人工审核签字。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import (
    AnalysisRun,
    Artifact,
    ArtifactVersion,
    CodingEntry,
    DatasetVersion,
    DesignDocument,
    DesignDocumentVersion,
    Evidence,
    Project,
    Segment,
    Source,
    SourceVersion,
    StatResult,
    ThemeRecord,
)

_EVIDENCE_RE = re.compile(r"\[(ev_[A-Za-z0-9_]+)\]")
# 报告里常见的「指标=数值」写法；χ²、R² 等符号一并覆盖。
_METRIC_RE = re.compile(
    r"(?P<metric>χ²|chi2|X²|df|t|F|p|r|R²|R2|d|n|α|alpha|KMO|η²|V)\s*[=＝]\s*(?P<value>-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)",
)
_STAT_RESULT_RE = re.compile(r"`(sr_[A-Za-z0-9_]+)`")

_METRIC_ALIASES = {
    "χ²": "chi2",
    "x²": "chi2",
    "r²": "r2",
    "η²": "eta_squared",
    "α": "alpha",
}


def _normalise_metric(raw: str) -> str:
    key = raw.strip().lower()
    return _METRIC_ALIASES.get(key, key)


def _flatten_numbers(value: Any) -> Iterable[float]:
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        yield float(value)
        return
    if isinstance(value, dict):
        for item in value.values():
            yield from _flatten_numbers(item)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _flatten_numbers(item)


def _close(candidate: float, number: float) -> bool:
    """与阶段五解释核验同一套容差：相对容差 + 四舍五入写法。"""

    if abs(candidate - number) <= max(1e-6, abs(candidate) * 0.005):
        return True
    return any(abs(round(candidate, digits) - number) <= 1e-9 for digits in (4, 3, 2))


def _item(code: str, severity: str, message: str, ref: str = "") -> dict[str, Any]:
    return {"code": code, "severity": severity, "message": message, "ref": ref}


def _bound_runs(db: Session, version: ArtifactVersion, project: Project) -> list[AnalysisRun]:
    ids = [str(item) for item in (version.input_versions or []) if str(item).startswith("ar_")]
    if not ids:
        return []
    return list(
        db.scalars(
            select(AnalysisRun).where(
                AnalysisRun.analysis_run_id.in_(ids), AnalysisRun.project_id == project.project_id
            )
        ).all()
    )


def _quote_locatable(quote: str, text: str) -> bool:
    needle = re.sub(r"\s+", "", quote or "")
    if len(needle) < 4:
        return False
    haystack = re.sub(r"\s+", "", text or "")
    if needle in haystack:
        return True
    # 报告里常见「前段……后段」的省略写法：取最长的一段再定位。
    parts = [part for part in re.split(r"…+|\.{3,}", quote or "") if len(part.strip()) >= 6]
    return any(re.sub(r"\s+", "", part) in haystack for part in parts)


def _source_text(db: Session, version_id: str | None) -> str:
    if not version_id:
        return ""
    segments = db.scalars(
        select(Segment).where(Segment.source_version_id == version_id).order_by(Segment.ordinal)
    ).all()
    return "\n".join(segment.original_text or "" for segment in segments)


def _check_evidence(db: Session, content: str) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    ids = sorted(set(_EVIDENCE_RE.findall(content)))
    for evidence_id in ids:
        evidence = db.get(Evidence, evidence_id)
        if evidence is None:
            items.append(_item("EVIDENCE_MISSING", "error", f"引文 {evidence_id} 在本项目中不存在", evidence_id))
            continue
        source_version = db.get(SourceVersion, evidence.source_version_id)
        if source_version is None:
            items.append(_item("EVIDENCE_VERSION_MISSING", "error", f"引文 {evidence_id} 的来源版本已不存在", evidence_id))
            continue
        source = db.get(Source, source_version.source_id)
        if source is None or source.deleted_at is not None:
            items.append(_item("EVIDENCE_SOURCE_DELETED", "error", f"引文 {evidence_id} 的来源资料已删除或撤回", evidence_id))
            continue
        if evidence.review_status == "PENDING":
            items.append(_item("EVIDENCE_UNREVIEWED", "warning", f"引文 {evidence_id} 尚未人工审核", evidence_id))
        text = _source_text(db, evidence.source_version_id)
        if text and evidence.quote and not _quote_locatable(evidence.quote, text):
            items.append(
                _item("EVIDENCE_QUOTE_NOT_LOCATABLE", "error", f"引文 {evidence_id} 的原文在来源中定位不到", evidence_id)
            )
    return items, len(ids)


def _check_stat_values(db: Session, content: str, runs: list[AnalysisRun]) -> tuple[list[dict[str, Any]], int, int]:
    """报告里的每个「指标=数值」都要能在绑定运行的 StatResult 里找到原值。"""

    items: list[dict[str, Any]] = []
    results: list[StatResult] = []
    for run in runs:
        if run.analysis_type != "statistical":
            continue
        results.extend(db.scalars(select(StatResult).where(StatResult.analysis_run_id == run.analysis_run_id)).all())
    if not results:
        return items, 0, 0

    pool = [number for row in results for number in _flatten_numbers((row.values or {}).get("result"))]
    checked = 0
    for match in _METRIC_RE.finditer(content):
        metric = _normalise_metric(match.group("metric"))
        value = float(match.group("value"))
        # 小整数（0/1/2 之类）在正文里到处都是，不具备核验价值。
        if metric in {"n"} and value <= 3:
            continue
        checked += 1
        if not any(_close(candidate, value) for candidate in pool):
            items.append(
                _item(
                    "STAT_VALUE_UNMATCHED",
                    "error",
                    f"报告里的 {match.group('metric')}={match.group('value')} 在绑定的 StatResult 中找不到对应原值",
                    match.group(0),
                )
            )
    for stat_result_id in sorted(set(_STAT_RESULT_RE.findall(content))):
        if db.get(StatResult, stat_result_id) is None:
            items.append(_item("STAT_RESULT_MISSING", "error", f"正文引用的 StatResult {stat_result_id} 不存在", stat_result_id))
    return items, checked, len(results)


def _check_run_integrity(db: Session, runs: list[AnalysisRun]) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    checked = 0
    for run in runs:
        output = run.output_json or {}
        checked += 1
        if run.analysis_type == "statistical":
            dataset_id = output.get("dataset_version_id")
            if dataset_id:
                dataset = db.get(DatasetVersion, dataset_id)
                if dataset is None:
                    items.append(_item("DATASET_MISSING", "error", f"分析运行 {run.analysis_run_id} 的数据版本已不存在", str(dataset_id)))
                elif output.get("data_hash") and dataset.data_hash and output["data_hash"] != dataset.data_hash:
                    items.append(
                        _item("DATASET_CHANGED", "error", "数据集在当前版本上已重新生成，旧统计结果不能代表新数据", str(dataset_id))
                    )
            for step in output.get("steps") or []:
                stat_result_id = step.get("stat_result_id")
                if not stat_result_id:
                    continue
                row = db.get(StatResult, stat_result_id)
                if row is None:
                    items.append(_item("STAT_RESULT_MISSING", "error", f"步骤 {step.get('step_id')} 的 StatResult 不存在", stat_result_id))
                elif row.analysis_run_id and row.analysis_run_id != run.analysis_run_id:
                    items.append(_item("STAT_RESULT_MISBOUND", "error", f"StatResult {stat_result_id} 属于另一次分析运行", stat_result_id))
        if run.analysis_type == "mixed_methods":
            items.extend(_check_mixed_sides(db, run))
    return items, checked


def _check_mixed_sides(db: Session, run: AnalysisRun) -> list[dict[str, Any]]:
    """混合结论必须双侧可追溯；单方法发现不得混进整合结论。"""

    items: list[dict[str, Any]] = []
    output = run.output_json or {}
    qualitative = output.get("qualitative") or {}
    quantitative = output.get("quantitative") or {}
    session_id = qualitative.get("session_id")
    stat_run_id = quantitative.get("analysis_run_id")
    theme_keys = {
        row.theme_key
        for row in db.scalars(select(ThemeRecord).where(ThemeRecord.session_id == session_id)).all()
    } if session_id else set()
    if output.get("integration_version"):
        from app.modules.statistics.mixed_chat import check_run

        try:
            theme_keys = check_run(db, db.get(Project, run.project_id).owner_user_id, run)
        except (ValueError, KeyError):
            theme_keys = set()
            items.append(_item("MIXED_UPSTREAM_CHANGED", "error", "两侧成果已变化、缺失或撤回审核，请重新核验。"))
    stat_ids = {
        row.stat_result_id
        for row in db.scalars(select(StatResult).where(StatResult.analysis_run_id == stat_run_id)).all()
    } if stat_run_id else set()

    for index, row in enumerate(output.get("joint_display") or [], start=1):
        qual_refs = [str(item) for item in (row.get("qualitative_refs") or [])]
        quant_refs = [str(item) for item in (row.get("quantitative_refs") or [])]
        if not (qual_refs and quant_refs) and not (row.get("relation") == "insufficient" and (qual_refs or quant_refs)):
            items.append(
                _item("MIXED_SIDE_MISSING", "error", f"联合展示第 {index} 行缺少{'质性' if not qual_refs else '定量'}证据", row.get("joint_key") or "")
            )
        for ref in qual_refs:
            if ref not in theme_keys:
                items.append(_item("MIXED_THEME_MISSING", "error", f"联合展示第 {index} 行的质性主题 {ref} 已不存在", ref))
        for ref in quant_refs:
            if ref not in stat_ids:
                items.append(_item("MIXED_STAT_MISSING", "error", f"联合展示第 {index} 行的统计结果 {ref} 已不存在", ref))

    for index, item in enumerate(output.get("meta_inferences") or [], start=1):
        if not (item.get("qualitative_refs") and item.get("quantitative_refs")):
            items.append(_item("MIXED_META_ONE_SIDED", "error", f"元推论第 {index} 条只有单侧证据，不能作为整合结论", str(item.get("statement") or "")[:40]))
        elif not (set(item["qualitative_refs"]) <= theme_keys and set(item["quantitative_refs"]) <= stat_ids):
            items.append(_item("MIXED_META_REFERENCE", "error", f"元推论第 {index} 条的引用不属于两侧有效证据"))
    return items


def _check_qualitative_review(db: Session, runs: list[AnalysisRun]) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    checked = 0
    for run in runs:
        if run.analysis_type != "qualitative":
            continue
        output = run.output_json or {}
        session_id = (output.get("coding") or {}).get("session_id") or output.get("session_id")
        if not session_id:
            continue
        checked += 1
        pending = db.scalars(
            select(CodingEntry).where(CodingEntry.session_id == str(session_id), CodingEntry.review_status == "PENDING")
        ).all()
        if pending:
            items.append(
                _item("CODING_UNREVIEWED", "warning", f"质性会话 {session_id} 仍有 {len(pending)} 条编码未审核", str(session_id))
            )
    return items, checked


def _check_versions(
    db: Session, version: ArtifactVersion, artifact: Artifact, runs: list[AnalysisRun]
) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    checked = 0
    if version.source_kind == "design_document" and version.source_ref_id:
        document = db.get(DesignDocument, version.source_ref_id)
        if document is None:
            items.append(_item("DESIGN_MISSING", "error", "该成果引用的设计稿已不存在", version.source_ref_id))
        else:
            checked += 1
            archived = [item for item in (version.input_versions or []) if str(item).startswith("ddv_")]
            if archived:
                archived_version = db.get(DesignDocumentVersion, str(archived[-1]))
                if archived_version is not None and document.current_version > archived_version.version_number:
                    items.append(
                        _item(
                            "DESIGN_VERSION_STALE",
                            "warning",
                            f"设计稿已更新到第 {document.current_version} 版，本成果快照基于第 {archived_version.version_number} 版",
                            document.document_id,
                        )
                    )
    if version.source_kind == "analysis_run" and version.source_ref_id:
        run = db.get(AnalysisRun, version.source_ref_id)
        if run is None:
            items.append(_item("ANALYSIS_MISSING", "error", "该成果引用的分析运行已不存在", version.source_ref_id))
        else:
            checked += 1
            missing = [str(item) for item in (run.input_versions or []) if str(item) not in {str(x) for x in (version.input_versions or [])}]
            if missing:
                items.append(
                    _item("VERSION_INPUT_MISMATCH", "error", f"成果缺少分析运行当时使用的 {len(missing)} 个输入版本", missing[0])
                )
            if run.review_status not in {"ACCEPTED", "NEEDS_REVISION"}:
                items.append(_item("RUN_UNREVIEWED", "warning", "底层分析运行尚未人工审核，本成果只能作为草稿", run.analysis_run_id))
    for run in runs:
        if run.project_id != artifact.project_id:
            items.append(_item("RUN_PROJECT_MISMATCH", "error", "分析运行不属于本项目", run.analysis_run_id))
    return items, checked


def verify_artifact_version(db: Session, *, user_id: str, version: ArtifactVersion) -> dict[str, Any]:
    """对一份成果版本做统一核验，并把结果写回该版本。

    核验不修改正文，也不改变审核状态；它只把「对不上的地方」列出来。
    """

    artifact = db.get(Artifact, version.artifact_id)
    if artifact is None:
        raise ValueError("成果不存在")
    project = db.get(Project, artifact.project_id)
    if project is None or project.owner_user_id != user_id:
        raise PermissionError("无权核验该成果")

    content = version.content_markdown or ""
    items: list[dict[str, Any]] = []
    if not content.strip():
        items.append(_item("EMPTY_CONTENT", "error", "正文为空"))

    runs = _bound_runs(db, version, project)
    evidence_items, evidence_count = _check_evidence(db, content)
    stat_items, stat_checked, stat_result_count = _check_stat_values(db, content, runs)
    run_items, run_checked = _check_run_integrity(db, runs)
    coding_items, coding_checked = _check_qualitative_review(db, runs)
    version_items, version_checked = _check_versions(db, version, artifact, runs)
    items.extend(evidence_items + stat_items + run_items + coding_items + version_items)

    errors = [item for item in items if item["severity"] == "error"]
    warnings = [item for item in items if item["severity"] == "warning"]
    report = {
        "checked_at": datetime.utcnow().isoformat(),
        "status": "NEEDS_REVIEW" if errors else "PASSED",
        "trusted": False,
        "note": "系统只核对数值、引文、双侧证据与版本能否对上，不判断内容对错，也不认定成果可信。",
        "counts": {
            "evidence": evidence_count,
            "stat_values": stat_checked,
            "stat_results": stat_result_count,
            "runs": run_checked,
            "qualitative_sessions": coding_checked,
            "versions": version_checked,
        },
        "errors": len(errors),
        "warnings": len(warnings),
        "items": items,
    }
    version.verification_status = report["status"]
    version.verification_json = {**(version.verification_json or {}), "consistency": report}
    db.flush()
    return report
