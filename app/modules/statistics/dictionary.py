"""数据字典绑定：让字典可以独立于问卷文件选择、更换或复用。

阶段五原本只在首次上传问卷时接受字典（``upload_source`` 的 ``dictionary_file``）。
研究过程中经常出现「数据先到、字典后到」或「同一份字典适用于多个批次」，
这里把绑定动作单独暴露出来：解析结果仍旧落回 ``SourceVersion.metadata_json``，
数据集只重算 ``field_mapping`` 与 ``variable_schema``，**不改动原始数据本身**。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import DatasetVersion, Source, SourceVersion
from app.core.storage import read_bytes
from app.modules.m2_data_processing.service import attach_data_dictionary, parse_data_dictionary
from app.modules.statistics.dataset import infer_variable_schema
from app.modules.statistics.runner import StatisticsError, read_dataset_frame

DICTIONARY_SUFFIXES = {".csv", ".xlsx", ".xls", ".json", ".md", ".txt"}


def _owned_dataset(db: Session, *, user_id: str, project_id: str, dataset_version_id: str) -> tuple[DatasetVersion, SourceVersion]:
    dataset = db.get(DatasetVersion, dataset_version_id)
    if dataset is None or dataset.project_id != project_id:
        raise StatisticsError("DATASET_NOT_FOUND", "数据集版本不存在")
    version = db.get(SourceVersion, dataset.source_version_id)
    source = db.get(Source, version.source_id) if version else None
    if source is None or source.project_id != project_id or source.owner_user_id != user_id or source.deleted_at is not None:
        raise StatisticsError("DATASET_FORBIDDEN", "数据集不属于当前项目或已删除")
    return dataset, version


def list_project_dictionaries(db: Session, *, user_id: str, project_id: str) -> list[dict[str, Any]]:
    """列出项目里已经上传过的字典，供其它批次复用。"""

    rows = db.scalars(
        select(SourceVersion)
        .join(Source, Source.source_id == SourceVersion.source_id)
        .where(Source.project_id == project_id, Source.owner_user_id == user_id, Source.deleted_at.is_(None))
        .order_by(SourceVersion.created_at.desc())
    ).all()
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for version in rows:
        metadata = dict(version.metadata_json or {})
        name = str(metadata.get("dictionary_file_name") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        items.append(
            {
                "source_version_id": version.source_version_id,
                "source_id": version.source_id,
                "file_name": name,
                "format": metadata.get("dictionary_format") or Path(name).suffix.lstrip("."),
                "fields": len(metadata.get("dictionary_mapping") or {}),
                "notes": metadata.get("dictionary_notes") or "",
                "created_at": version.created_at.isoformat() if version.created_at else None,
            }
        )
    return items


def bind_dictionary(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    dataset_version_id: str,
    file_name: str = "",
    data: bytes = b"",
    source_version_id: str = "",
    sheet_name: str | None = None,
) -> dict[str, Any]:
    """绑定（或更换）数据字典；``source_version_id`` 表示复用项目内已有字典。"""

    dataset, version = _owned_dataset(db, user_id=user_id, project_id=project_id, dataset_version_id=dataset_version_id)
    if source_version_id:
        donor = db.get(SourceVersion, source_version_id)
        donor_source = db.get(Source, donor.source_id) if donor else None
        if donor is None or donor_source is None or donor_source.project_id != project_id or donor_source.owner_user_id != user_id:
            raise StatisticsError("DICTIONARY_NOT_FOUND", "所选数据字典不存在或不属于当前项目")
        metadata = dict(donor.metadata_json or {})
        key = str(metadata.get("dictionary_storage_key") or "")
        if not key:
            raise StatisticsError("DICTIONARY_EMPTY", "所选资料没有可复用的数据字典")
        file_name = str(metadata.get("dictionary_file_name") or donor.file_name)
        data = read_bytes(key)
    if not data:
        raise StatisticsError("DICTIONARY_EMPTY", "数据字典文件为空")
    suffix = Path(file_name or "").suffix.lower()
    if suffix not in DICTIONARY_SUFFIXES:
        raise StatisticsError("DICTIONARY_UNSUPPORTED", f"数据字典格式不支持：{suffix or '未知'}")

    mapping = parse_data_dictionary(file_name or "dictionary.txt", data)
    attach_data_dictionary(
        db,
        version=version,
        project_id=project_id,
        file_name=file_name or "dictionary.txt",
        data=data,
        mapping=mapping,
    )
    frame = read_dataset_frame(dataset.file_path, sheet_name or None)
    dataset.field_mapping = dict(mapping.get("fields") or {})
    dataset.variable_schema = infer_variable_schema(frame, dataset.field_mapping)
    dataset.quality_report = {
        **(dataset.quality_report or {}),
        "dictionary_bound": True,
        "dictionary_file_name": Path(file_name or "").name,
    }
    db.commit()
    db.refresh(dataset)
    return {
        "dataset_version_id": dataset.dataset_version_id,
        "dictionary_file_name": Path(file_name or "").name,
        "dictionary_format": mapping.get("format"),
        "fields": len(dataset.field_mapping or {}),
        "notes": mapping.get("notes") or "",
        "dictionary_status": "已配置数据字典" if dataset.field_mapping else "未配置数据字典",
        "variables": len((dataset.variable_schema or {}).get("variables") or {}),
    }
