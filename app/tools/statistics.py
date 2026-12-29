from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd
from sqlalchemy.orm import Session

from app.core.db_models import DatasetVersion, Project, Source, SourceVersion, StatResult
from app.schemas.v2 import StatQueryRequest


def run_stat_query(db: Session, user_id: str, request: StatQueryRequest) -> StatResult:
    dataset = db.get(DatasetVersion, request.dataset_version_id)
    if dataset is None:
        raise ValueError("数据集版本不存在")
    if dataset.project_id:
        project = db.get(Project, dataset.project_id)
        if project is None or project.owner_user_id != user_id:
            raise PermissionError("无权访问该数据集")
    source_version = db.get(SourceVersion, dataset.source_version_id)
    source = db.get(Source, source_version.source_id) if source_version else None
    if source is not None and source.deleted_at is not None:
        raise PermissionError("该资料已删除，不能继续统计分析")
    frame = _read_frame(dataset.file_path)
    if request.field not in frame.columns:
        raise ValueError(f"字段不存在：{request.field}")
    for condition in request.filters:
        field = condition.get("field")
        operator = condition.get("operator", "eq")
        value = condition.get("value")
        if field not in frame.columns or operator not in {"eq", "neq", "in"}:
            raise ValueError("统计筛选条件不合法")
        if operator == "eq":
            frame = frame[frame[field] == value]
        elif operator == "neq":
            frame = frame[frame[field] != value]
        else:
            frame = frame[frame[field].isin(value if isinstance(value, list) else [value])]

    if request.missing_policy != "include":
        frame = frame[frame[request.field].notna()]
    values: dict[str, Any]
    if request.group_by:
        for field in request.group_by:
            if field not in frame.columns:
                raise ValueError(f"分组字段不存在：{field}")
        values = _grouped(frame, request)
    else:
        values = _single(frame, request)
    result = StatResult(
        stat_result_id=f"stat_{uuid4().hex[:12]}",
        dataset_version_id=request.dataset_version_id,
        query_params=request.model_dump(),
        values=values,
        effective_n=int(len(frame)),
        denominator_definition=f"字段 {request.field} 在当前筛选和缺失值规则下的有效记录数",
        rule_version="v2.0",
    )
    db.add(result)
    db.commit()
    db.refresh(result)
    return result


def _read_frame(path: str) -> pd.DataFrame:
    suffix = Path(path).suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(path)
    if suffix in {".xlsx", ".xls"}:
        return pd.read_excel(path)
    raise ValueError("统计数据集必须是 CSV 或 XLSX")


def _single(frame: pd.DataFrame, request: StatQueryRequest) -> dict[str, Any]:
    series = frame[request.field]
    if request.measure == "count":
        return {"count": int(len(series))}
    if request.measure == "frequency":
        return {str(key): int(value) for key, value in series.value_counts(dropna=False).to_dict().items()}
    if request.measure == "percentage":
        counts = series.value_counts(normalize=True, dropna=False) * 100
        return {str(key): round(float(value), 4) for key, value in counts.to_dict().items()}
    numeric = pd.to_numeric(series, errors="coerce").dropna()
    if numeric.empty:
        raise ValueError("当前字段没有可计算的数值")
    if request.measure == "mean":
        return {"mean": round(float(numeric.mean()), 6)}
    return {"median": round(float(numeric.median()), 6)}


def _grouped(frame: pd.DataFrame, request: StatQueryRequest) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for keys, group in frame.groupby(request.group_by, dropna=False):
        label = keys if isinstance(keys, tuple) else (keys,)
        values[" / ".join(str(item) for item in label)] = _single(group, request)
    return values
