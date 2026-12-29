import json
from datetime import datetime
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.db_models import DatasetVersion, Project, Segment, Source, SourceVersion
from app.core.storage import content_hash, read_bytes, save_bytes
from app.schemas.v2 import ResourceScope, SourceCreateRequest
from app.tools.parsers import parse_document


class SourceDeletedError(ValueError):
    """Raised when a queued processor reaches a logically deleted source."""


def create_source_version(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    request: SourceCreateRequest,
    file_name: str,
    data: bytes,
) -> tuple[Source, SourceVersion]:
    if request.resource_scope != ResourceScope.project:
        raise ValueError("用户上传资料首版必须属于 project 范围")
    source = Source(
        source_id=f"src_{uuid4().hex[:12]}",
        resource_scope="project",
        owner_user_id=user_id,
        project_id=project_id,
        source_type=request.source_type,
        title=request.title,
        sensitivity=request.sensitivity,
        permission_status=request.permission_status,
    )
    db.add(source)
    db.flush()
    previous = db.scalar(
        select(SourceVersion)
        .where(SourceVersion.source_id == source.source_id)
        .order_by(SourceVersion.version_number.desc())
    )
    version_number = (previous.version_number + 1) if previous else 1
    storage_key = save_bytes("projects", project_id, source.source_id, version_number, file_name, data)
    version = SourceVersion(
        source_version_id=f"sv_{uuid4().hex[:12]}",
        source_id=source.source_id,
        version_number=version_number,
        file_name=file_name,
        storage_key=storage_key,
        content_hash=content_hash(data),
        process_status="UPLOADED",
        review_status="NOT_REQUIRED",
        index_status="NOT_INDEXED",
    )
    db.add(version)
    project = db.get(Project, project_id)
    if project is not None:
        project.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(source)
    db.refresh(version)
    return source, version


def process_source_version(db: Session, source_version_id: str) -> dict[str, object]:
    version = db.get(SourceVersion, source_version_id)
    if version is None:
        raise ValueError("资料版本不存在")
    source = db.get(Source, version.source_id)
    if source is None:
        raise ValueError("资料不存在")
    if source.deleted_at is not None:
        raise SourceDeletedError("资料已删除，未继续处理")
    version.process_status = "PROCESSING"
    db.commit()
    try:
        parsed = parse_document(version.file_name, read_bytes(version.storage_key))
        # A delete may have committed while parsing was in progress. Refresh
        # before writing any derived segments so a deleted source cannot regain
        # an active index.
        db.refresh(source)
        if source.deleted_at is not None:
            raise SourceDeletedError("资料已删除，未写入解析结果")
        db.execute(delete(Segment).where(Segment.source_version_id == version.source_version_id))
        for item in parsed.segments:
            db.add(
                Segment(
                    segment_id=f"seg_{uuid4().hex[:12]}",
                    source_version_id=version.source_version_id,
                    ordinal=item.ordinal,
                    locator=item.locator,
                    original_text=item.text,
                    normalized_text=item.text,
                    review_status="NOT_REQUIRED",
                    index_version="keyword-v2",
                )
            )
        version.metadata_json = {**(version.metadata_json or {}), **parsed.metadata}
        version.process_status = "READY"
        version.index_status = "INDEXED" if parsed.segments else "NOT_INDEXED"
        if source.source_type in {"questionnaire", "dataset"} and Path(version.file_name).suffix.lower() in {".csv", ".xlsx", ".xls"}:
            dataset = _create_dataset_version(db, source, version)
        else:
            dataset = None
        db.commit()
        return {"source_version_id": version.source_version_id, "segment_count": len(parsed.segments), "dataset_version_id": getattr(dataset, "dataset_version_id", None)}
    except SourceDeletedError:
        db.rollback()
        deleted_version = db.get(SourceVersion, source_version_id)
        if deleted_version is not None:
            deleted_version.process_status = "DELETED"
            deleted_version.index_status = "NOT_INDEXED"
            db.commit()
        raise
    except Exception:
        db.rollback()
        failed_version = db.get(SourceVersion, source_version_id)
        if failed_version is None:
            raise
        failed_version.process_status = "FAILED"
        failed_version.index_status = "FAILED"
        db.commit()
        raise


def _create_dataset_version(db: Session, source: Source, version: SourceVersion) -> DatasetVersion:
    metadata = dict(version.metadata_json or {})
    dataset = DatasetVersion(
        dataset_version_id=f"dv_{uuid4().hex[:12]}",
        source_version_id=version.source_version_id,
        project_id=source.project_id,
        case_id=source.case_id,
        file_path=version.storage_key,
        field_mapping=dict(metadata.get("dictionary_mapping") or {}),
        quality_report=_quality_report(version.storage_key),
    )
    db.add(dataset)
    return dataset


def parse_data_dictionary(file_name: str, data: bytes) -> dict[str, object]:
    """Parse an optional questionnaire dictionary into a safe field mapping.

    Dictionaries are guidance only: they never replace the uploaded data and
    are not used to invent respondent records.  CSV/XLSX/JSON tables are
    normalized into variable labels and option-code mappings; Markdown/TXT is
    retained as a bounded note for human review.
    """

    suffix = Path(file_name).suffix.lower()
    if not data:
        raise ValueError("数据字典文件为空")
    if suffix == ".json":
        try:
            payload = json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("数据字典 JSON 格式无效") from exc
        return {"format": "json", "fields": _dictionary_fields_from_json(payload)}
    if suffix in {".csv", ".xlsx", ".xls"}:
        try:
            if suffix == ".csv":
                frame = pd.read_csv(BytesIO(data))
            else:
                frame = pd.read_excel(BytesIO(data))
        except Exception as exc:  # pragma: no cover - pandas supplies format-specific details
            raise ValueError("数据字典表格无法解析") from exc
        return {"format": suffix.lstrip("."), "fields": _dictionary_fields_from_frame(frame)}
    if suffix in {".md", ".txt"}:
        text = data.decode("utf-8-sig", errors="replace").strip()
        if not text:
            raise ValueError("数据字典文件为空")
        return {"format": suffix.lstrip("."), "fields": {}, "notes": text[:12000]}
    raise ValueError("数据字典仅支持 CSV、XLSX、JSON、Markdown 或 TXT")


def _dictionary_fields_from_json(payload: object) -> dict[str, object]:
    if isinstance(payload, dict) and isinstance(payload.get("fields"), dict):
        return {str(key): value for key, value in payload["fields"].items()}
    if isinstance(payload, dict):
        return {str(key): value for key, value in payload.items()}
    if isinstance(payload, list):
        rows = [item for item in payload if isinstance(item, dict)]
        return _dictionary_fields_from_rows(rows)
    raise ValueError("数据字典 JSON 必须是对象或对象数组")


def _dictionary_fields_from_frame(frame: pd.DataFrame) -> dict[str, object]:
    rows = frame.fillna("").to_dict(orient="records")
    return _dictionary_fields_from_rows(rows)


def _dictionary_fields_from_rows(rows: list[dict[str, object]]) -> dict[str, object]:
    if not rows:
        return {}
    normalized = [{str(key).strip().lower(): value for key, value in row.items()} for row in rows]
    variable_keys = ("变量名", "字段名", "变量", "字段", "题号", "题目编号", "name", "field", "column", "variable")
    label_keys = (
        "题目", "题目文本", "题目内容", "标签", "变量标签", "中文标签", "中文名", "释义",
        "含义说明", "字段说明", "变量说明", "含义", "说明", "label", "question", "description",
    )
    code_keys = ("选项编码", "编码", "代码", "code", "value")
    option_keys = ("选项", "选项文本", "编码含义", "code_label", "option", "choice")
    result: dict[str, dict[str, object]] = {}
    for row in normalized:
        variable = next((str(row[key]).strip() for key in variable_keys if key in row and str(row[key]).strip()), "")
        if not variable:
            continue
        item = result.setdefault(variable, {"label": "", "options": {}})
        label = next((str(row[key]).strip() for key in label_keys if key in row and str(row[key]).strip()), "")
        if label:
            item["label"] = label
        code = next((str(row[key]).strip() for key in code_keys if key in row and str(row[key]).strip()), "")
        option = next((str(row[key]).strip() for key in option_keys if key in row and str(row[key]).strip()), "")
        if code and option:
            options = item.setdefault("options", {})
            if isinstance(options, dict):
                options[code] = option
    return result


def attach_data_dictionary(
    db: Session,
    *,
    version: SourceVersion,
    project_id: str,
    file_name: str,
    data: bytes,
    mapping: dict[str, object],
) -> None:
    """Persist dictionary metadata beside the source version in controlled storage."""

    dictionary_key = save_bytes("data-dictionaries", project_id, version.source_id, version.version_number, file_name, data)
    version.metadata_json = {
        **(version.metadata_json or {}),
        "dictionary_file_name": Path(file_name).name,
        "dictionary_storage_key": dictionary_key,
        "dictionary_content_hash": content_hash(data),
        "dictionary_mapping": mapping.get("fields", {}),
        "dictionary_format": mapping.get("format", Path(file_name).suffix.lower().lstrip(".")),
        "dictionary_notes": mapping.get("notes", ""),
    }


def _quality_report(path: str) -> dict[str, object]:
    suffix = Path(path).suffix.lower()
    frame = pd.read_csv(path) if suffix == ".csv" else pd.read_excel(path)
    return {
        "rows": int(len(frame)),
        "columns": list(frame.columns.astype(str)),
        "missing_by_column": {str(key): int(value) for key, value in frame.isna().sum().to_dict().items()},
    }
