"""Research analysis and artifact services.

Numeric values are always computed with pandas.  LLM output is optional
enrichment and is never used as a source of facts or statistics.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.adapter import LLMAdapter, LLMError
from app.core.config import settings
from app.core.db_models import AnalysisRun, Artifact, ArtifactVersion, DatasetVersion, Project, Source, SourceVersion
from app.core.storage import read_bytes
from app.schemas.v2 import AnalysisCreateRequest, ArtifactCreateRequest
from app.tools.interview_analysis import ensure_evidence_records, load_interview_corpus
from app.tools.statistics_report import parse_statistics_markdown
from app.services.quota import record_tokens
from app.modules.qualitative_coding.interviews import qualitative_result as _qualitative_result
from app.modules.m3_analysis_artifacts.report import public_copy, render_analysis


def _source_ids_for_versions(db: Session, version_ids: list[str]) -> list[str]:
    if not version_ids:
        return []
    rows = db.scalars(select(SourceVersion).where(SourceVersion.source_version_id.in_(version_ids))).all()
    return [row.source_id for row in rows]


def resolve_source_version_ids(db: Session, *, user_id: str, project_id: str, ids: list[str]) -> list[str]:
    """Normalize analysis input identifiers while keeping the ownership guard.

    The workbench has used both ``source_id`` and ``source_version_id`` for the
    same selection over time (the materials list exposes the version id, while
    chat evidence and older builds use the source id).  Accepting either form
    removes the false "资料不存在" failure without relaxing authorisation: an
    identifier is only accepted when the owning source belongs to this user,
    this project and has not been deleted.  Version identifiers win because
    they pin the exact analysed text.
    """

    ordered = list(dict.fromkeys(str(item) for item in ids if str(item or "").strip()))
    if not ordered:
        return []

    version_rows = db.scalars(
        select(SourceVersion)
        .join(Source, Source.source_id == SourceVersion.source_id)
        .where(
            SourceVersion.source_version_id.in_(ordered),
            Source.project_id == project_id,
            Source.owner_user_id == user_id,
            Source.deleted_at.is_(None),
        )
    ).all()
    resolved: dict[str, str] = {row.source_version_id: row.source_version_id for row in version_rows}

    missing = [item for item in ordered if item not in resolved]
    if missing:
        sources = db.scalars(
            select(Source).where(
                Source.source_id.in_(missing),
                Source.project_id == project_id,
                Source.owner_user_id == user_id,
                Source.deleted_at.is_(None),
            )
        ).all()
        for source in sources:
            versions = db.scalars(
                select(SourceVersion)
                .where(SourceVersion.source_id == source.source_id)
                .order_by(SourceVersion.version_number.desc())
            ).all()
            ready = [item for item in versions if item.process_status == "READY"]
            chosen = ready[0] if ready else (versions[0] if versions else None)
            if chosen is not None:
                resolved[source.source_id] = chosen.source_version_id

    unresolved = [item for item in ordered if item not in resolved]
    if unresolved:
        shown = "、".join(unresolved[:3]) + ("等" if len(unresolved) > 3 else "")
        raise ValueError(f"分析资料不存在、已删除或不属于当前项目：{shown}。请刷新资料列表后重新选择。")
    return list(dict.fromkeys(resolved[item] for item in ordered))


def _standard_snapshot(task: str | None) -> list[dict] | None:
    """本次分析适用的规范快照；标准体系不可用时返回 None（旧数据语义）。"""
    if not task:
        return None
    try:
        from app.standards.loader import snapshot

        snap = snapshot(task)
    except Exception:  # noqa: BLE001
        return None
    return snap or None


def _safe_model_text(system: str, user: str, usage_recorder: Callable[[int], None] | None = None, *, task: str | None = None) -> str | None:
    if task:
        # 注入标准注册表中适用于该任务的规范摘要；标准体系异常时静默降级，
        # 不影响既有提示词与分析链路（docs/标准体系改造方案.md C8）。
        try:
            from app.standards.loader import digest_for

            digest = digest_for(task)
        except Exception:  # noqa: BLE001
            digest = ""
        if digest:
            system = f"{system}\n\n{digest}"
    adapter = LLMAdapter(usage_recorder=usage_recorder)
    if not adapter.enabled:
        return None
    try:
        # Analysis can run from a FastAPI event-loop thread as well as from a
        # Celery/local worker thread.  Do not construct an un-awaited
        # coroutine when an event loop is already active; the model call is an
        # optional enrichment and the deterministic analysis remains valid.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(adapter.generate(system=system, user=user))
        return None
    except (LLMError, RuntimeError):
        return None


def _read_dataset(path: str, sheet_name: str | None = None) -> pd.DataFrame:
    suffix = Path(path).suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(path)
    if suffix in {".xlsx", ".xls"}:
        return pd.read_excel(path, sheet_name=sheet_name or 0)
    raise ValueError("问卷数据必须是 CSV 或 XLSX 文件")


def dataset_preview(db: Session, *, user_id: str, project_id: str, dataset_version_id: str, sheet_name: str | None = None, limit: int = 20) -> dict[str, Any]:
    dataset = db.get(DatasetVersion, dataset_version_id)
    source_version = db.get(SourceVersion, dataset.source_version_id) if dataset else None
    source = db.get(Source, source_version.source_id) if source_version else None
    if dataset is None or source is None or source.project_id != project_id or source.owner_user_id != user_id or source.deleted_at is not None:
        raise ValueError("数据集不存在、已删除或不属于当前项目")
    sheet_names: list[str] = []
    if Path(dataset.file_path).suffix.lower() in {".xlsx", ".xls"}:
        sheet_names = [str(item) for item in pd.ExcelFile(dataset.file_path).sheet_names]
    frame = _read_dataset(dataset.file_path, sheet_name)
    columns = [{"name": str(name), "dtype": str(frame[name].dtype), "missing": int(frame[name].isna().sum()), "unique": int(frame[name].nunique(dropna=True))} for name in frame.columns]
    id_columns = [str(c) for c in frame.columns if "id" in str(c).lower() or "编号" in str(c) or "编码" in str(c)]
    return {"dataset_version_id": dataset_version_id, "source_id": source.source_id, "file_name": source_version.file_name, "sheet_name": sheet_name or (sheet_names[0] if sheet_names else None), "sheet_names": sheet_names, "rows": int(len(frame)), "columns": columns, "duplicate_rows": int(frame.duplicated().sum()), "duplicate_id_risk": {name: int(frame[name].duplicated().sum()) for name in id_columns}, "preview": [{str(k): (None if pd.isna(v) else v.item() if hasattr(v, "item") else v) for k, v in row.items()} for row in frame.head(max(1, min(limit, 100))).to_dict(orient="records")], "quality_report": dict(dataset.quality_report or {}), "field_mapping": dict(dataset.field_mapping or {}), "dictionary_status": "未配置数据字典" if not dataset.field_mapping else "已保存字段映射"}


def _quantitative_result(db: Session, *, user_id: str, project: Project, request: AnalysisCreateRequest) -> dict[str, Any]:
    if not request.dataset_version_id:
        raise ValueError("定量分析必须提供 dataset_version_id")
    dataset = db.get(DatasetVersion, request.dataset_version_id)
    source_version = db.get(SourceVersion, dataset.source_version_id) if dataset else None
    source = db.get(Source, source_version.source_id) if source_version else None
    if dataset is None or source is None or source.project_id != project.project_id or source.owner_user_id != user_id or source.deleted_at is not None:
        raise ValueError("分析数据集不存在、已删除或不属于当前项目")
    frame = _read_dataset(dataset.file_path, request.parameters.get("sheet_name"))
    requested = [item for item in (request.parameters.get("fields") or [str(item) for item in frame.columns]) if item in frame.columns]
    if not requested:
        raise ValueError("没有选择有效分析字段")
    descriptive: dict[str, Any] = {}; charts: list[dict[str, Any]] = []
    for field in requested:
        series = frame[field]; numeric = pd.to_numeric(series, errors="coerce")
        is_numeric = bool(numeric.notna().sum() > 0 and (pd.api.types.is_numeric_dtype(series) or numeric.notna().mean() > 0.8))
        item: dict[str, Any] = {"n": int(len(series)), "valid_n": int(series.notna().sum()), "missing": int(series.isna().sum()), "type": "numeric" if is_numeric else "categorical"}
        if is_numeric:
            values = numeric.dropna(); item.update({"mean": round(float(values.mean()), 6) if len(values) else None, "median": round(float(values.median()), 6) if len(values) else None, "std": round(float(values.std(ddof=1)), 6) if len(values) > 1 else 0.0, "min": float(values.min()) if len(values) else None, "max": float(values.max()) if len(values) else None})
            if len(values):
                bins = min(8, max(2, int(values.nunique()))); grouped = pd.cut(values, bins=bins, include_lowest=True); histogram = grouped.value_counts().sort_index(); charts.append({"field": field, "type": "histogram", "labels": [str(item) for item in histogram.index], "values": [int(item) for item in histogram.values]})
            else: charts.append({"field": field, "type": "histogram", "labels": [], "values": []})
        else:
            counts = series.value_counts(dropna=False); item["frequencies"] = [{"label": "缺失" if pd.isna(k) else str(k), "count": int(v), "percentage": round(float(v / len(series) * 100), 4) if len(series) else 0.0} for k, v in counts.items()]; charts.append({"field": field, "type": "bar", "labels": ["缺失" if pd.isna(k) else str(k) for k in counts.index], "values": [int(v) for v in counts.values]})
        descriptive[field] = item
    cross_fields = request.parameters.get("cross_fields") or []; cross = None
    if len(cross_fields) == 2 and all(item in frame.columns for item in cross_fields):
        left, right = cross_fields; table = pd.crosstab(frame[left], frame[right], dropna=False); row_pct = table.div(table.sum(axis=1).replace(0, 1), axis=0) * 100
        cross = {"fields": [left, right], "effective_n": int(frame[[left, right]].dropna().shape[0]), "counts": {str(k): {str(kk): int(vv) for kk, vv in row.items()} for k, row in table.to_dict(orient="index").items()}, "row_percentages": {str(k): {str(kk): round(float(vv), 4) for kk, vv in row.items()} for k, row in row_pct.to_dict(orient="index").items()}, "denominator": "行百分比按每个行分类的有效观测数计算；样本量不足时不作显著性或因果判断。"}
    ai_summary = _safe_model_text("你是统计结果解释助手。只能解释给定统计值，不能重新计算、修改或补充数字；提示样本限制。", json.dumps({"research_question": request.research_question, "descriptive": descriptive, "cross": cross, "effective_n": int(len(frame))}, ensure_ascii=False), lambda count: record_tokens(db, user_id, "deep_analysis", count), task="quantitative")
    core_findings = _quantitative_findings(descriptive, cross, charts, effective_n=int(len(frame)))
    conclusion = (
        f"本次对 {int(len(frame))} 条问卷记录、{len(descriptive)} 个变量执行了描述性统计"
        + ("与交叉分析" if cross else "")
        + "。数值由 pandas 依据上传文件实际计算，未做缺失填补、加权或显著性检验，结论仅适用于本批样本。"
    )
    return {"status": "completed", "analysis_mode": "raw_dataset", "data_basis": "raw_records", "research_question": request.research_question, "dataset_version_id": request.dataset_version_id, "data_overview": dataset.quality_report, "descriptive": descriptive, "cross_analysis": cross, "charts": charts, "core_findings": core_findings, "conclusion": conclusion, "ai_summary": ai_summary or "当前未配置模型；请依据统计表和图表核验主要特征。", "limitations": ["统计数值由 pandas 根据当前数据文件计算，模型不得修改。", "本轮不进行因果推断、显著性检验或复杂回归。"], "effective_n": int(len(frame))}


def _quantitative_findings(descriptive: dict[str, Any], cross: dict[str, Any] | None, charts: list[dict[str, Any]], *, effective_n: int) -> list[dict[str, Any]]:
    """Deterministic highlights computed only from the values pandas produced."""

    findings: list[dict[str, Any]] = []
    for field, item in descriptive.items():
        if item.get("type") == "numeric" and item.get("mean") is not None:
            findings.append(
                {
                    "title": f"{field} · 均值",
                    "detail": f"均值 {item['mean']}，中位数 {item['median']}，标准差 {item['std']}，有效样本 {item['valid_n']}，缺失 {item['missing']}。",
                    "source": field,
                }
            )
        elif item.get("frequencies"):
            frequencies = sorted(item["frequencies"], key=lambda value: value["count"], reverse=True)
            top = frequencies[0]
            findings.append(
                {
                    "title": f"{field} · 主要类别",
                    "detail": f"占比最高类别为「{top['label']}」，{top['count']} 条（{top['percentage']}%），有效样本 {item['valid_n']}。",
                    "source": field,
                }
            )
    if cross:
        counts = cross.get("counts") or {}
        row_percentages = cross.get("row_percentages") or {}
        if counts:
            left, right = cross["fields"]
            best_row = max(counts, key=lambda key: sum(counts[key].values()))
            best_column = max(counts[best_row], key=lambda key: counts[best_row][key])
            percentage = (row_percentages.get(best_row) or {}).get(best_column)
            findings.append(
                {
                    "title": f"{left} × {right} · 最大单元格",
                    "detail": f"「{best_row}」在「{best_column}」上人数最多，为 {counts[best_row][best_column]} 人"
                    + (f"（行百分比 {percentage}%）" if percentage is not None else "")
                    + f"；交叉分析有效样本 {cross['effective_n']}。",
                    "source": f"{left}×{right}",
                }
            )
    findings.append(
        {
            "title": "样本规模",
            "detail": f"本次统计有效记录 {effective_n} 条，共生成 {len(charts)} 组图表；样本较小时比例与均值波动较大。",
            "source": "数据集",
        }
    )
    return findings[:8]


def _statistics_report_result(db: Session, *, user_id: str, project: Project, request: AnalysisCreateRequest) -> dict[str, Any]:
    """Analyse an already-aggregated statistics report without inventing raw data."""

    if not request.source_version_ids:
        raise ValueError("已有统计结果分析需要选择一个 Markdown 统计报告")
    source_version_id = request.source_version_ids[0]
    version = db.get(SourceVersion, source_version_id)
    source = db.get(Source, version.source_id) if version else None
    if version is None or source is None or source.project_id != project.project_id or source.owner_user_id != user_id or source.deleted_at is not None:
        raise ValueError("统计报告不存在、已删除或不属于当前项目")
    suffix = Path(version.file_name).suffix.lower()
    if suffix not in {".md", ".markdown", ".txt"}:
        raise ValueError("已有统计结果分析仅支持 Markdown / TXT 统计报告；XLSX/CSV 请使用原始数据分析")
    try:
        text = read_bytes(version.storage_key).decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError("统计报告读取失败，请确认文件为 UTF-8 编码的 Markdown") from exc
    parsed = parse_statistics_markdown(text, file_name=version.file_name, source_title=source.title)
    tables = parsed["tables"]
    metrics = parsed["metrics"]
    if not tables and not metrics:
        raise ValueError("未在报告中识别到统计表格或指标，请确认报告使用标准 Markdown 表格")

    digest = {
        "research_question": request.research_question,
        "report": version.file_name,
        "tables": [
            {"title": table["title"], "headers": table["headers"], "rows": table["rows"][:20]}
            for table in tables[:3]
        ],
        "metrics": metrics[:40],
        "findings": parsed["core_findings"],
        "conclusion": parsed["conclusion"],
    }
    ai_summary = _safe_model_text(
        "你是统计报告解读助手。输入是研究团队已完成汇总的统计报告表格与指标，不是受访者原始数据。"
        "只能解释输入中出现的数字，禁止重新计算、推断缺失值、编造样本量或把汇总结果说成原始问卷数据；"
        "如信息不足必须明确说明。输出 3–5 句中文解读。",
        json.dumps(digest, ensure_ascii=False),
        lambda count: record_tokens(db, user_id, "deep_analysis", count),
        task="statistics_report",
    )
    limitations = list(parsed["limitations"])
    limitations.append("AI 解读由配置的 DeepSeek 服务生成，只能作为阅读辅助，需研究者对照原报告核验。" if ai_summary else "当前未生成模型解读；表格、指标与图表均由报告原文提取。")
    return {
        "status": "completed",
        "analysis_mode": "statistics_report",
        "data_basis": "aggregated_report",
        "research_question": request.research_question,
        "method": request.method or "已有统计结果分析：表格与指标提取、图表呈现",
        "report_scope": {
            "source_version_id": source_version_id,
            "source_id": source.source_id,
            "file_name": version.file_name,
            "title": source.title,
            "table_count": len(tables),
            "metric_count": len(metrics),
            "char_count": parsed["document"]["char_count"],
        },
        "tables": tables,
        "metrics": metrics,
        "charts": parsed["charts"],
        "core_findings": parsed["core_findings"],
        "conclusion": parsed["conclusion"],
        "evidence": parsed["evidence"],
        "ai_summary": ai_summary or "",
        "limitations": limitations,
        "raw_record_count": 0,
    }


SOURCE_GROUP_LABELS = {
    "interview": "访谈资料",
    "literature": "文献资料",
    "questionnaire": "问卷资料",
    "dataset": "问卷数据",
    "observation": "观察记录",
}


def _multi_source_result(db: Session, user_id: str, project: Project, request: AnalysisCreateRequest) -> dict[str, Any]:
    """Combine literature, interview and questionnaire materials of one project.

    The result keeps each material group separated and reuses the same
    deterministic extractors as the single-source analyses, so a combined result
    cannot contain numbers that the underlying material does not contain.
    """

    run_ids = request.parameters.get("analysis_run_ids") or []
    runs = (
        db.scalars(select(AnalysisRun).where(AnalysisRun.analysis_run_id.in_(run_ids), AnalysisRun.project_id == project.project_id)).all()
        if run_ids
        else []
    )
    dataset_ids = [str(item) for item in (request.parameters.get("dataset_version_ids") or []) if item]
    if request.dataset_version_id and request.dataset_version_id not in dataset_ids:
        dataset_ids.append(request.dataset_version_id)
    if not request.source_version_ids and not runs and not dataset_ids:
        raise ValueError("多源分析至少需要选择一类资料，或引用一个已完成分析任务")

    source_ids = _source_ids_for_versions(db, request.source_version_ids)
    # A Markdown questionnaire report is analysed by the statistics-report
    # extractor below; reading it again as interview prose would duplicate it.
    report_version_ids: list[str] = []
    report_source_ids: set[str] = set()
    statistics_hint = re.compile(r"(统计|汇总|结果|报告|频数|均值|问卷|量表|summary|statistic|report)", re.IGNORECASE)
    for version_id in request.source_version_ids:
        version = db.get(SourceVersion, version_id)
        if version is None:
            continue
        if Path(version.file_name).suffix.lower() not in {".md", ".markdown"}:
            continue
        owner = db.get(Source, version.source_id)
        if owner is None:
            continue
        is_report = (owner.source_type or "") in {"questionnaire", "dataset"} or bool(
            statistics_hint.search(version.file_name or "") or statistics_hint.search(owner.title or "")
        )
        if is_report:
            report_version_ids.append(version_id)
            report_source_ids.add(owner.source_id)
    corpus_source_ids = [item for item in source_ids if item not in report_source_ids]
    corpus = load_interview_corpus(db, user_id=user_id, project_id=project.project_id, selected_source_ids=corpus_source_ids, version_ids=request.source_version_ids) if corpus_source_ids else None
    if corpus:
        corpus.segments = [s for s in corpus.segments if s.source_type != "interview" or s.speaker == "respondent"]
    evidence_by_id = ensure_evidence_records(db, corpus.segments) if corpus and corpus.segments else {}

    group_findings: list[dict[str, Any]] = []
    core_findings: list[dict[str, Any]] = []
    charts: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []

    if corpus is not None and corpus.segments:
        grouped: dict[str, list[Any]] = {}
        for segment in corpus.segments:
            grouped.setdefault(segment.source_type or "interview", []).append(segment)
        for source_type, segments in grouped.items():
            label = SOURCE_GROUP_LABELS.get(source_type, source_type)
            quotes = [
                {
                    "quote": item.text[:260],
                    "source_title": item.source_title,
                    "evidence_id": item.evidence_id,
                    "locator": item.locator,
                }
                for item in segments[:6]
            ]
            group_findings.append(
                {
                    "group": label,
                    "source_type": source_type,
                    "source_count": len({item.source_id for item in segments}),
                    "segment_count": len(segments),
                    "key_quotes": quotes,
                }
            )
            core_findings.append(
                {
                    "title": f"{label} · 覆盖范围",
                    "detail": f"纳入 {len({item.source_id for item in segments})} 份{label}、{len(segments)} 个文本片段，以下引文均可回溯到原文位置。",
                    "source": label,
                    "evidence_ids": [item["evidence_id"] for item in quotes[:4]],
                }
            )
        evidence.extend(item.model_dump() for item in evidence_by_id.values())

    report_outputs: list[dict[str, Any]] = []
    for version_id in report_version_ids:
        try:
            report_output = _statistics_report_result(
                db,
                user_id=user_id,
                project=project,
                request=AnalysisCreateRequest(
                    analysis_type="quantitative",
                    source_version_ids=[version_id],
                    research_question=request.research_question,
                    questionnaire_mode="report",
                ),
            )
        except ValueError:
            continue
        report_outputs.append(report_output)
        charts.extend(report_output["charts"])
        tables.extend(report_output["tables"])
        core_findings.extend(report_output["core_findings"][:3])
        evidence.extend(report_output["evidence"][:40])
        group_findings.append(
            {
                "group": f"问卷统计报告 · {report_output['report_scope']['file_name']}",
                "source_type": "questionnaire_report",
                "source_count": 1,
                "segment_count": report_output["report_scope"]["table_count"],
                "key_quotes": [],
            }
        )

    for dataset_index, dataset_id in enumerate(dataset_ids[:2], start=1):
        try:
            quantitative = _quantitative_result(
                db,
                user_id=user_id,
                project=project,
                request=AnalysisCreateRequest(
                    analysis_type="quantitative",
                    dataset_version_id=dataset_id,
                    research_question=request.research_question,
                ),
            )
        except ValueError:
            continue
        charts.extend(quantitative["charts"])
        core_findings.extend(quantitative["core_findings"][:3])
        group_findings.append(
            {
                "group": f"问卷原始数据 · 第 {dataset_index} 份",
                "source_type": "dataset",
                "source_count": 1,
                "segment_count": quantitative["effective_n"],
                "key_quotes": [],
            }
        )

    for run in runs:
        output = run.output_json or {}
        if run.analysis_type == "qualitative" and output.get("needs_integration"):
            raise ValueError("编码已撤回，请重新整合后使用该分析。")
        if run.analysis_type == "qualitative" and any(
            "同一访谈资料" in row.get("basis", "") for row in output.get("axial_codes", [])
        ):
            raise ValueError("所选历史访谈分析只做过文件归组，请先重新执行语义编码。")
        core_findings.extend(list(output.get("core_findings") or [])[:3])
        charts.extend(list(output.get("charts") or [])[:4])
        tables.extend(list(output.get("tables") or [])[:2])
        evidence.extend(list(output.get("evidence") or [])[:20])
        group_findings.append(
            {
                "group": "既有分析 · " + (output.get("name") or run.method or "研究任务"),
                "source_type": run.analysis_type,
                "source_count": 1,
                "segment_count": int((output.get("scope") or {}).get("segment_count") or 0),
                "key_quotes": [],
            }
        )

    if not core_findings:
        raise ValueError("所选资料没有可综合的已就绪内容，请先完成资料解析")

    limitations = [
        "综合结论按资料类型分组呈现，访谈与文献观点不代表统计代表性，问卷数字只来自上传数据或报告原文。",
        "不同资料的评价口径与样本范围不同，跨资料比较仅作研究线索，需研究者核验。",
    ]
    if report_outputs:
        limitations.append("问卷部分包含已有汇总统计报告，系统未获取受访者级原始数据，不得当作原始问卷数据使用。")
    if corpus is not None:
        limitations.extend(corpus.scope.get("limitations") or [])

    conclusion = (
        f"本次综合了 {len(group_findings)} 组资料"
        + (f"、{len(report_outputs)} 份问卷统计报告" if report_outputs else "")
        + (f"、{len(dataset_ids[:2])} 个原始问卷数据集" if dataset_ids else "")
        + "。各组发现按资料类型分列，访谈引文与表格数值均保留来源位置；跨组关系属于研究线索，不作因果判断。"
    )
    return {
        "status": "completed",
        "analysis_mode": "multi_source",
        "research_question": request.research_question,
        "method": request.method or "多源综合分析：文献、访谈与问卷分组归纳",
        "source_analyses": [run.analysis_run_id for run in runs],
        "group_findings": group_findings,
        "core_findings": core_findings[:10],
        "charts": charts,
        "tables": tables,
        "evidence": evidence,
        "conclusion": conclusion,
        "limitations": limitations,
        "scope": {
            "selected_source_ids": source_ids,
            "source_count": len(source_ids),
            "segment_count": len(corpus.segments) if corpus else 0,
            "dataset_count": len(dataset_ids),
            "report_count": len(report_outputs),
            "group_count": len(group_findings),
        },
    }


def create_analysis(db: Session, user_id: str, project: Project, request: AnalysisCreateRequest, *, commit: bool = True) -> AnalysisRun:
    # Normalise identifiers first: the API and the Celery worker must accept the
    # same payload, and both must keep the ownership/project/deletion guard.
    if request.source_version_ids:
        request.source_version_ids = resolve_source_version_ids(
            db, user_id=user_id, project_id=project.project_id, ids=request.source_version_ids
        )
    if request.analysis_type == "quantitative":
        if request.questionnaire_mode == "report":
            output = _statistics_report_result(db, user_id=user_id, project=project, request=request)
        else:
            output = _quantitative_result(db, user_id=user_id, project=project, request=request)
    elif request.analysis_type == "qualitative":
        from app.modules.qualitative_coding.conversation import bind_plan, announce
        session, parent = bind_plan(db, project, user_id, request)
        output = _qualitative_result(db, user_id=user_id, project=project, request=request, parent=parent)
    elif request.analysis_type == "multi_source":
        output = _multi_source_result(db, user_id=user_id, project=project, request=request)
    else:
        output = {"status": "completed", "research_question": request.research_question, "items": [], "limitations": ["研究设计建议不属于实证分析结果，请在工作台核验。"]}
    input_versions = list(request.source_version_ids)
    if request.dataset_version_id:
        input_versions.append(request.dataset_version_id)
    for extra in request.parameters.get("dataset_version_ids") or []:
        if extra not in input_versions:
            input_versions.append(str(extra))
    run = AnalysisRun(analysis_run_id=f"ar_{uuid4().hex[:12]}", project_id=project.project_id, analysis_type=request.analysis_type, input_versions=input_versions, method=output.get('method') or request.method, parameters={**request.parameters, "questionnaire_mode": request.questionnaire_mode}, output_json=output, standard_snapshot=_standard_snapshot(request.analysis_type), review_status="PENDING")
    if request.analysis_type == "qualitative":
        run.skill_run_id = output.get("skill_run_id")
    if request.analysis_type == "qualitative" and session:
        announce(db, session, run, parent)
    db.add(run)
    if commit:
        db.commit(); db.refresh(run)
    else:
        db.flush()
    return run


def create_artifact(db: Session, project_id: str, request: ArtifactCreateRequest, *, commit: bool = True) -> Artifact:
    artifact = Artifact(artifact_id=f"art_{uuid4().hex[:12]}", project_id=project_id, artifact_type=request.artifact_type, title=request.title); db.add(artifact)
    if commit:
        db.commit(); db.refresh(artifact)
    else:
        db.flush()
    return artifact


def generate_artifact_version(db: Session, artifact: Artifact, user_id: str, input_text: str = "", analysis_run_ids: list[str] | None = None, generation_request: str = "", *, commit: bool = True) -> ArtifactVersion:
    runs = db.scalars(select(AnalysisRun).where(AnalysisRun.project_id == artifact.project_id, AnalysisRun.analysis_run_id.in_(analysis_run_ids or []))).all() if analysis_run_ids else []
    if analysis_run_ids and len(runs) != len(set(analysis_run_ids)): raise ValueError("部分分析任务不存在或不属于当前项目")
    if not runs and not input_text.strip(): raise ValueError("成果生成需要至少一个已完成分析任务或人工正文")
    sections = [f"# {artifact.title}", "", "> 状态：AI 草稿，需研究者核验后确认。", ""]
    for run in runs:
        output = run.output_json or {}
        if run.analysis_type == "qualitative" and output.get("needs_integration"):
            raise ValueError("编码已撤回，请重新整合后使用该分析。")
        if run.analysis_type == "qualitative":
            sections += [render_analysis(run), ""]
            continue
        label = {"quantitative": "问卷定量分析", "multi_source": "多源综合分析"}.get(run.analysis_type, run.analysis_type)
        sections += [f"## {label}", "", f"研究问题：{output.get('research_question', '')}", ""]
        findings = output.get("core_findings") or []
        if findings:
            sections += ["### 核心发现", *[f"- **{item.get('title', '')}**：{item.get('detail', '')}" for item in findings], ""]
        if run.analysis_type == "quantitative" and output.get("data_basis") == "aggregated_report":
            sections += ["### 统计表（来自已有统计报告）", ""]
            for table in output.get("tables", []):
                sections += [f"**{table.get('title', '统计表')}**", "", "| " + " | ".join(table.get("headers", [])) + " |", "|" + "---|" * len(table.get("headers", []))]
                sections += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in table.get("rows", [])]
                sections += [""]
            sections += ["### AI 解读", output.get("ai_summary", ""), ""]
        elif run.analysis_type == "quantitative":
            sections += ["### 描述性统计", "| 变量 | 类型 | 有效样本 | 缺失 | 均值/频数 |", "|---|---|---:|---:|---|", *[f"| {field} | {item.get('type')} | {item.get('valid_n', '')} | {item.get('missing', '')} | {item.get('mean', item.get('frequencies', ''))} |" for field, item in output.get("descriptive", {}).items()], "", "### AI 解释", output.get("ai_summary", ""), ""]
        else:
            for group in output.get("group_findings", []) or []:
                sections += [f"### {group.get('group', '资料组')}", f"- 资料 {group.get('source_count', 0)} 份、片段 {group.get('segment_count', 0)} 个", *[f"- {item.get('quote', '')} [{item.get('evidence_id', '')}]" for item in group.get("key_quotes", [])[:4]], ""]
        if output.get("conclusion"):
            conclusion = output["conclusion"]
            if isinstance(conclusion, list):
                sections += ["### 分析结论", *[f"- {item}" for item in conclusion], ""]
            else:
                sections += ["### 分析结论", str(conclusion), ""]
        if output.get("ai_summary") and run.analysis_type != "quantitative":
            sections += ["### AI 解读", output["ai_summary"], ""]
        sections += ["### 局限", *[f"- {item}" for item in output.get("limitations", [])], ""]
    if input_text.strip(): sections = [input_text.strip()]
    if generation_request: sections += ["## 生成要求", generation_request]
    content = "\n".join(sections).strip() + "\n"
    if runs and not any(run.analysis_type == 'qualitative' for run in runs):
        generated = _safe_model_text(
            "你是田野调查报告写作助手。只能依据给定的结构化分析结果组织报告，必须保留统计数字、evidence_id 和资料限制；不得补写地点、时间、样本量、原话、作者或文献。输出 Markdown，并明确 AI 草稿需研究者核验。",
            json.dumps({"title": artifact.title, "request": generation_request, "draft": content, "analysis": [run.output_json for run in runs]}, ensure_ascii=False),
            lambda count: record_tokens(db, user_id, "report_generation", count),
            task="artifact_generation",
        )
        if generated:
            content = generated.strip() + "\n"
    previous = db.scalar(select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact.artifact_id).order_by(ArtifactVersion.version_number.desc()))
    version = ArtifactVersion(artifact_version_id=f"av_{uuid4().hex[:12]}", artifact_id=artifact.artifact_id, version_number=(previous.version_number + 1) if previous else 1, content_markdown=content, input_versions=[run.analysis_run_id for run in runs], verification_status="NOT_CHECKED", review_status="PENDING"); db.add(version)
    if commit:
        db.commit(); db.refresh(version)
    else:
        db.flush()
    return version


def verify_artifact(db: Session, version: ArtifactVersion) -> ArtifactVersion:
    issues: list[str] = []
    if not version.content_markdown.strip(): issues.append("正文为空")
    if not version.input_versions: issues.append("未绑定分析任务或来源")
    version.verification_status = "NEEDS_REVIEW" if issues else "PASSED"; version.export_paths = {**(version.export_paths or {}), "issues": issues}; db.commit(); db.refresh(version); return version


def artifact_content_for_user(db: Session, version: ArtifactVersion) -> str:
    """Hide quoted project evidence when an input source was later deleted."""
    deleted = False
    if version.input_versions:
        runs = db.scalars(select(AnalysisRun).where(AnalysisRun.analysis_run_id.in_(version.input_versions))).all()
        version_ids: list[str] = []
        for run in runs:
            for item in run.input_versions or []:
                dataset = db.get(DatasetVersion, item) if run.analysis_type == "quantitative" else None
                version_ids.append(dataset.source_version_id if dataset else item)
        if version_ids:
            sources = db.scalars(select(Source).join(SourceVersion, SourceVersion.source_id == Source.source_id).where(SourceVersion.source_version_id.in_(version_ids))).all()
            deleted = any(source.deleted_at is not None for source in sources)
    if not deleted:
        return version.content_markdown
    return "> 注意：关联来源资料已删除或撤回，包含原文的历史报告不再提供访问。"


def export_markdown(version: ArtifactVersion, content: str | None = None) -> str:
    directory = settings.storage_path / "exports"; directory.mkdir(parents=True, exist_ok=True); path = directory / f"{version.artifact_version_id}.md"; path.write_text(public_copy(content if content is not None else version.content_markdown), encoding="utf-8"); version.export_paths = {**(version.export_paths or {}), "markdown": str(path)}; return str(path)


def export_docx(version: ArtifactVersion, content: str | None = None) -> str:
    directory = settings.storage_path / "exports"; directory.mkdir(parents=True, exist_ok=True); path = directory / f"{version.artifact_version_id}.docx"
    try:
        from docx import Document
        document = Document()
        grid = None
        for line in public_copy(content if content is not None else version.content_markdown).splitlines():
            line = line.strip().replace("**", "")
            if line.startswith("|") and line.endswith("|"):
                cells = [value.strip() for value in line[1:-1].split("|")]
                if all(re.fullmatch(r":?-+:?", value) for value in cells):
                    continue
                if grid is None or len(grid.columns) != len(cells):
                    grid = document.add_table(rows=0, cols=len(cells))
                    grid.style = "Table Grid"
                row = grid.add_row()
                for cell, value in zip(row.cells, cells):
                    cell.text = value
                continue
            grid = None
            heading = re.match(r"^(#{1,6})\s+(.*)", line)
            if heading:
                document.add_heading(heading[2], level=len(heading[1]))
            elif line.startswith("- "):
                document.add_paragraph(line[2:], style="List Bullet")
            elif line:
                document.add_paragraph(line.removeprefix("> "))
        document.save(path)
    except ModuleNotFoundError:
        # Keep the export endpoint usable in the lightweight local runtime.
        # This is a valid minimal OOXML package and preserves Chinese UTF-8 text.
        from zipfile import ZIP_DEFLATED, ZipFile
        from xml.sax.saxutils import escape
        paragraphs = []
        for line in public_copy(content if content is not None else version.content_markdown).splitlines():
            if line.strip(): paragraphs.append(f'<w:p><w:r><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>')
        document_xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + ''.join(paragraphs) + '<w:sectPr/></w:body></w:document>'
        content_types = '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
        rels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", content_types)
            archive.writestr("_rels/.rels", rels)
            archive.writestr("word/document.xml", document_xml)
    version.export_paths = {**(version.export_paths or {}), "docx": str(path)}; return str(path)


def export_xlsx(version: ArtifactVersion, content: str | None = None) -> str:
    from openpyxl import Workbook
    directory = settings.storage_path / "exports"; directory.mkdir(parents=True, exist_ok=True); path = directory / f"{version.artifact_version_id}.xlsx"; workbook = Workbook(); sheet = workbook.active; sheet.title = "报告内容"
    body = public_copy(content if content is not None else version.content_markdown)
    for index, line in enumerate(body.splitlines(), start=1):
        sheet.cell(index, 1, line).data_type = "s"
    table_lines = [line.strip().strip("|") for line in body.splitlines() if line.strip().startswith("|") and "---" not in line]
    if table_lines:
        table = workbook.create_sheet("统计表")
        for row_index, line in enumerate(table_lines, start=1):
            for column_index, value in enumerate(line.split("|"), start=1):
                table.cell(row_index, column_index, value.strip()).data_type = "s"
    workbook.save(path); version.export_paths = {**(version.export_paths or {}), "xlsx": str(path)}; return str(path)
