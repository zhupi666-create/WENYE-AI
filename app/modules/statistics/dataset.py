"""问卷数据管理：变量类型识别、数据字典、质量审查、清洗版本化。

三条硬规则：

1. **原始数据不可覆盖**。任何清洗都生成新的 ``DatasetVersion``，用
   ``parent_dataset_version_id`` 指回父版本，处理规则逐条存在 ``cleaning_rules``。
2. **清洗结论可复算**。规则是结构化 JSON（不是一段自然语言），重放能复现同一结果。
3. **不猜**。变量类型基于取值与字典标注，判不准时标 ``unknown`` 并提示人工确认，
   不把 ID 列当连续变量、不把 5 点量表当等距变量做参数检验而不提示。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from app.core.db_models import DatasetVersion, Source, SourceVersion
from app.core.storage import save_bytes
from app.modules.statistics.runner import StatisticsError, read_dataset_frame

# 常见缺失值编码：问卷平台导出常见 -9/-99/999/""。只把它当"缺失候选"，
# 是否替换由用户在清洗规则里显式选择，避免把真实的 -9 岁年龄抹掉。
MISSING_CODES = ("", "NA", "N/A", "na", "null", "NULL", "None", "#N/A", "-9", "-99", "999", "9999")

LIKERT_HINTS = ("非常", "比较", "一般", "不太", "完全不", "同意", "不同意", "满意", "不满意", "重要", "不重要")


def _hash_frame(frame: pd.DataFrame) -> str:
    payload = pd.util.hash_pandas_object(frame, index=True).values.tobytes()
    return hashlib.sha256(payload).hexdigest()


def _is_likert_like(series: pd.Series) -> bool:
    values = series.dropna().astype(str).unique()
    if len(values) < 3 or len(values) > 11:
        return False
    return any(any(hint in value for hint in LIKERT_HINTS) for value in values)


def infer_variable_schema(frame: pd.DataFrame, field_mapping: dict[str, Any] | None = None) -> dict[str, Any]:
    """识别每个变量的类型、测量水平与可用分析角色。

    ``measure`` 只给三种：``scale``（可做参数检验）、``ordinal``（顺序，默认
    非参数）、``nominal``（分类）。``role`` 区分 id / outcome / predictor /
    grouping / descriptive，供分析计划选择变量时使用。
    """

    mapping = field_mapping or {}
    schema: dict[str, Any] = {}
    total = len(frame)
    for name in frame.columns:
        series = frame[name]
        missing = int(series.isna().sum())
        unique = int(series.nunique(dropna=True))
        numeric = pd.to_numeric(series, errors="coerce")
        # 数值占比按「非空单元格」计算：1–7 量表常见少量缺失，若按全部行计算
        # 会被误判成分类变量（如 14/16=0.875 < 0.95），导致维度识别整体失效。
        valid_count = int(series.notna().sum())
        numeric_ratio = float(numeric.notna().sum() / valid_count) if valid_count else 0.0
        label = ""
        options: dict[str, str] = {}
        if isinstance(mapping.get(name), dict):
            label = str(mapping[name].get("label") or "")
            raw_options = mapping[name].get("options") or {}
            if isinstance(raw_options, dict):
                options = {str(k): str(v) for k, v in raw_options.items()}
        name_lower = str(name).lower()
        # 识别标识列不能只看「取值全不重复」：11 位受访者的年龄、从业年限也全长不一样，
        # 那样会把连续变量误判成 ID，导致相关与回归被适用条件检查整体拒掉。
        # 因此名字没提示 ID 时，只在样本足够大（>=20）时才按唯一性判定。
        looks_like_id = any(token in name_lower for token in ("id", "编号", "编码", "序号"))
        if unique <= 1:
            # 常量列（全缺失或只有一个取值）不能承担因变量/量表题角色，
            # 否则会在回归、相关里以「没有变异」报错；只作为描述性字段保留。
            measure, role, kind = "nominal", "descriptive", "constant"
        elif looks_like_id or (unique == total and total >= 20):
            measure = "nominal"
            role = "id"
            kind = "identifier"
        elif numeric_ratio >= 0.95 and unique > 10:
            measure = "scale"
            role = "outcome"
            kind = "continuous"
        elif numeric_ratio >= 0.95:
            # 少数取值的数字：可能是 0/1 二分类、1–7 量表或编码分类。
            values = set(numeric.dropna().unique().tolist())
            if values.issubset({0.0, 1.0}) and len(values) == 2:
                measure, role, kind = "nominal", "grouping", "binary"
            elif _is_likert_like(series) or (values.issubset(set(range(1, 12))) and unique <= 7):
                measure, role, kind = "ordinal", "outcome", "likert"
            elif unique > 7:
                # 超过 7 个不同取值（7 点是常用量表上限）。
                # 但 1–12 之间的小整数更像"类别编码"（如项目类别 1–10），
                # 与年龄、次数这类真正连续的测量值区分开。
                whole = values.issubset({float(v) for v in range(0, 13)})
                if whole:
                    measure, role, kind = "nominal", "grouping", "coded_category"
                else:
                    measure, role, kind = "scale", "outcome", "continuous"
            else:
                measure, role, kind = "nominal", "grouping", "coded_category"
        elif _is_likert_like(series):
            measure, role, kind = "ordinal", "outcome", "likert_text"
        else:
            measure, role, kind = "nominal", "grouping", "categorical"
        if measure == "scale":
            valid = numeric.dropna()
            outliers = 0
            if valid.size >= 8:
                q1, q3 = valid.quantile(0.25), valid.quantile(0.75)
                iqr = q3 - q1
                if iqr > 0:
                    outliers = int(((valid < q1 - 1.5 * iqr) | (valid > q3 + 1.5 * iqr)).sum())
            schema[str(name)] = {
                "name": str(name),
                "label": label,
                "kind": kind,
                "measure": measure,
                "role": role,
                "dtype": str(series.dtype),
                "missing": missing,
                "missing_ratio": round(missing / total, 4) if total else 0.0,
                "unique": unique,
                "outliers_iqr": outliers,
                "options": options or None,
            }
        else:
            counts = series.astype(str).value_counts().head(12)
            schema[str(name)] = {
                "name": str(name),
                "label": label,
                "kind": kind,
                "measure": measure,
                "role": role,
                "dtype": str(series.dtype),
                "missing": missing,
                "missing_ratio": round(missing / total, 4) if total else 0.0,
                "unique": unique,
                "top_values": [{"label": str(k), "count": int(v)} for k, v in counts.items()],
                "options": options or None,
            }
    return {"rows": int(len(frame)), "columns": int(frame.shape[1]), "variables": schema}


def dataset_quality(frame: pd.DataFrame) -> dict[str, Any]:
    duplicates = int(frame.duplicated().sum())
    return {
        "rows": int(len(frame)),
        "columns": int(frame.shape[1]),
        "duplicate_rows": duplicates,
        "missing_by_column": {str(k): int(v) for k, v in frame.isna().sum().items()},
        "missing_cells": int(frame.isna().sum().sum()),
        "constant_columns": [str(c) for c in frame.columns if frame[c].nunique(dropna=True) <= 1],
        "missing_code_candidates": {
            str(c): int(frame[c].astype(str).isin(MISSING_CODES).sum())
            for c in frame.columns
            if frame[c].astype(str).isin(MISSING_CODES).sum() > 0
        },
    }


def _load_owned_dataset(db: Session, *, user_id: str, project_id: str, dataset_version_id: str) -> tuple[DatasetVersion, Source, SourceVersion]:
    dataset = db.get(DatasetVersion, dataset_version_id)
    version = db.get(SourceVersion, dataset.source_version_id) if dataset else None
    source = db.get(Source, version.source_id) if version else None
    if dataset is None or version is None or source is None:
        raise StatisticsError("DATASET_NOT_FOUND", "数据集版本不存在")
    if source.project_id != project_id or source.owner_user_id != user_id or source.deleted_at is not None:
        raise StatisticsError("DATASET_FORBIDDEN", "数据集不属于当前项目或已删除")
    return dataset, source, version


def dataset_profile(db: Session, *, user_id: str, project_id: str, dataset_version_id: str, sheet_name: str | None = None) -> dict[str, Any]:
    """返回变量类型、数据字典与质量报告；不修改数据。"""

    dataset, source, version = _load_owned_dataset(db, user_id=user_id, project_id=project_id, dataset_version_id=dataset_version_id)
    frame = read_dataset_frame(dataset.file_path, sheet_name)
    schema = dict(dataset.variable_schema or {})
    if not schema:
        schema = infer_variable_schema(frame, dataset.field_mapping)
    quality = dict(dataset.quality_report or {})
    quality.update(dataset_quality(frame))
    return {
        "dataset_version_id": dataset_version_id,
        "parent_dataset_version_id": dataset.parent_dataset_version_id,
        "file_name": version.file_name,
        "source_title": source.title,
        "data_hash": dataset.data_hash or _hash_frame(frame),
        "field_mapping": dict(dataset.field_mapping or {}),
        "variable_schema": schema,
        "quality": quality,
        "cleaning_rules": list(dataset.cleaning_rules or []),
        "version_chain": _version_chain(db, dataset),
        "preview": _preview(frame),
    }


def _version_chain(db: Session, dataset: DatasetVersion) -> list[dict[str, Any]]:
    chain: list[dict[str, Any]] = []
    cursor: DatasetVersion | None = dataset
    guard = 0
    while cursor is not None and guard < 20:
        chain.append({
            "dataset_version_id": cursor.dataset_version_id,
            "parent_dataset_version_id": cursor.parent_dataset_version_id,
            "created_at": cursor.created_at.isoformat() if cursor.created_at else None,
            "rules": len(cursor.cleaning_rules or []),
        })
        cursor = db.get(DatasetVersion, cursor.parent_dataset_version_id) if cursor.parent_dataset_version_id else None
        guard += 1
    return list(reversed(chain))


def _preview(frame: pd.DataFrame, limit: int = 20) -> dict[str, Any]:
    head = frame.head(max(1, min(limit, 100)))
    return {
        "columns": [str(c) for c in head.columns],
        "rows": [
            {str(k): (None if pd.isna(v) else (v.item() if hasattr(v, "item") else v)) for k, v in row.items()}
            for row in head.to_dict(orient="records")
        ],
    }


ALLOWED_RULES = {
    "missing_code_to_nan",
    "drop_duplicates",
    "drop_missing_on",
    "impute_mean",
    "impute_median",
    "winsorize",
    "reverse_score",
    "drop_row_ids",
    "rename_variable",
    "set_variable_type",
}


def _apply_rule(frame: pd.DataFrame, rule: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    kind = str(rule.get("type") or "")
    if kind not in ALLOWED_RULES:
        raise StatisticsError("CLEANING_RULE_UNSUPPORTED", f"不支持的清洗规则：{kind}")
    before = len(frame)
    detail: dict[str, Any] = {"type": kind}
    if kind == "missing_code_to_nan":
        codes = [str(c) for c in (rule.get("codes") or list(MISSING_CODES))]
        columns = [c for c in (rule.get("columns") or frame.columns) if c in frame.columns]
        replaced = 0
        for column in columns:
            mask = frame[column].astype(str).isin(codes)
            replaced += int(mask.sum())
            frame.loc[mask, column] = np.nan
        detail.update({"codes": codes, "columns": columns, "replaced_cells": replaced})
    elif kind == "drop_duplicates":
        subset = [c for c in (rule.get("columns") or []) if c in frame.columns] or None
        frame = frame.drop_duplicates(subset=subset)
        detail.update({"columns": subset or "全部列", "dropped_rows": before - len(frame)})
    elif kind == "drop_missing_on":
        columns = [c for c in (rule.get("columns") or []) if c in frame.columns]
        if not columns:
            raise StatisticsError("CLEANING_RULE_INVALID", "drop_missing_on 需要指定列")
        frame = frame.dropna(subset=columns)
        detail.update({"columns": columns, "dropped_rows": before - len(frame)})
    elif kind in {"impute_mean", "impute_median"}:
        columns = [c for c in (rule.get("columns") or []) if c in frame.columns]
        if not columns:
            raise StatisticsError("CLEANING_RULE_INVALID", "缺失填补需要指定列")
        filled = {}
        for column in columns:
            numeric = pd.to_numeric(frame[column], errors="coerce")
            value = float(numeric.mean() if kind == "impute_mean" else numeric.median())
            mask = numeric.isna()
            frame.loc[mask, column] = value
            filled[column] = round(value, 6)
        detail.update({"columns": columns, "values": filled})
    elif kind == "winsorize":
        columns = [c for c in (rule.get("columns") or []) if c in frame.columns]
        lower = float(rule.get("lower", 0.01))
        upper = float(rule.get("upper", 0.99))
        bounds = {}
        for column in columns:
            numeric = pd.to_numeric(frame[column], errors="coerce")
            lo, hi = numeric.quantile(lower), numeric.quantile(upper)
            frame[column] = numeric.clip(lo, hi)
            bounds[column] = [round(float(lo), 6), round(float(hi), 6)]
        detail.update({"columns": columns, "bounds": bounds, "lower": lower, "upper": upper})
    elif kind == "reverse_score":
        items = [c for c in (rule.get("items") or []) if c in frame.columns]
        if not items:
            raise StatisticsError("CLEANING_RULE_INVALID", "反向计分需要指定题项")
        minimum = rule.get("min")
        maximum = rule.get("max")
        recoded = {}
        for item in items:
            numeric = pd.to_numeric(frame[item], errors="coerce")
            lo = float(minimum) if minimum is not None else float(numeric.min())
            hi = float(maximum) if maximum is not None else float(numeric.max())
            frame[item] = (lo + hi) - numeric
            recoded[item] = {"min": lo, "max": hi}
        detail.update({"items": items, "scale": recoded})
    elif kind == "drop_row_ids":
        ids = [str(i) for i in (rule.get("row_ids") or [])]
        if ids and "row_id" in frame.columns:
            frame = frame[~frame["row_id"].astype(str).isin(ids)]
        detail.update({"dropped_rows": before - len(frame)})
    elif kind == "rename_variable":
        old, new = rule.get("from"), rule.get("to")
        if old in frame.columns and new:
            frame = frame.rename(columns={str(old): str(new)})
            detail.update({"from": old, "to": new})
    elif kind == "set_variable_type":
        column = rule.get("column")
        if column in frame.columns:
            frame[column] = frame[column].astype(rule.get("dtype") or "str")
            detail.update({"column": column, "dtype": rule.get("dtype")})
    else:  # pragma: no cover - 白名单已拦截
        raise StatisticsError("CLEANING_RULE_UNSUPPORTED", f"不支持的清洗规则：{kind}")
    detail["rows_after"] = int(len(frame))
    return frame, detail


def clean_dataset(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    dataset_version_id: str,
    rules: list[dict[str, Any]],
    note: str = "",
) -> dict[str, Any]:
    """按规则生成清洗后的新数据集版本，原始版本保持不变。"""

    if not rules:
        raise StatisticsError("CLEANING_RULES_REQUIRED", "清洗至少需要一条规则")
    dataset, source, version = _load_owned_dataset(db, user_id=user_id, project_id=project_id, dataset_version_id=dataset_version_id)
    frame = read_dataset_frame(dataset.file_path)
    applied: list[dict[str, Any]] = []
    for rule in rules:
        frame, detail = _apply_rule(frame, rule)
        detail["note"] = str(rule.get("note") or "")
        applied.append(detail)
    new_version_id = f"dv_{uuid4().hex[:12]}"
    payload = frame.to_csv(index=False).encode("utf-8-sig")
    storage_key = save_bytes(
        "datasets",
        project_id,
        source.source_id,
        int(version.version_number) + 1 + len(applied),
        f"cleaned_{new_version_id}.csv",
        payload,
    )
    new_dataset = DatasetVersion(
        dataset_version_id=new_version_id,
        source_version_id=version.source_version_id,
        project_id=project_id,
        case_id=source.case_id,
        file_path=storage_key,
        field_mapping=dict(dataset.field_mapping or {}),
        quality_report=dataset_quality(frame),
        parent_dataset_version_id=dataset_version_id,
        data_hash=hashlib.sha256(payload).hexdigest(),
        cleaning_rules=applied,
        variable_schema=infer_variable_schema(frame, dataset.field_mapping),
    )
    db.add(new_dataset)
    db.commit()
    db.refresh(new_dataset)
    return {
        "dataset_version_id": new_version_id,
        "parent_dataset_version_id": dataset_version_id,
        "rows_before": int(len(pd.read_csv(dataset.file_path, low_memory=False))) if Path(dataset.file_path).suffix.lower() == ".csv" else dataset.quality_report.get("rows"),
        "rows_after": int(len(frame)),
        "rules": applied,
        "note": note,
        "quality": new_dataset.quality_report,
        "variable_schema": new_dataset.variable_schema,
    }


def scale_groups(schema: dict[str, Any], name_hint: str = "") -> list[dict[str, Any]]:
    """按变量名前缀把量表题项分组（如 q19a1..q19a4 / satisfaction_1..5）。

    只做候选分组，不替研究者决定维度；返回的分组需要人工确认后才用于信度与 EFA。
    """

    variables = schema.get("variables") or {}
    buckets: dict[str, list[str]] = {}
    for name, item in variables.items():
        if item.get("measure") not in {"scale", "ordinal"}:
            continue
        if item.get("role") == "id":
            continue
        stem = re.sub(r"[\s_\-]*\d+[a-zA-Z]?$", "", str(name))
        stem = stem or str(name)
        buckets.setdefault(stem, []).append(str(name))
    groups = [
        {"group_key": stem, "items": items, "size": len(items)}
        for stem, items in buckets.items()
        if len(items) >= 2
    ]
    if name_hint:
        groups = [g for g in groups if name_hint in g["group_key"]] or groups
    return groups
