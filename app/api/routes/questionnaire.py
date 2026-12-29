"""问卷研究助手接口：对话、计划、结果播报与数据字典绑定。

* 计划与执行分离：这里只产出可确认的计划，真正计算仍走
  ``POST /api/v1/projects/{id}/statistics/run``（Python 3.13 执行器）；
* 统计数值一律来自 ``StatResult``，本模块不写任何统计量；
* 会话与访谈助手共用 ``chat_sessions`` / ``chat_messages``，用 workspace 隔离。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_user_id
from app.modules.statistics import dictionary as dictionary_service
from app.modules.statistics import questionnaire as qa_service
from app.modules.statistics.runner import StatisticsError

router = APIRouter(prefix="/api/v1", tags=["questionnaire"])


def _error(code: str, message: str, status_code: int) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"error_code": code, "message": message})


def _wrap(exc: Exception) -> HTTPException:
    if isinstance(exc, StatisticsError):
        return _error(exc.code, exc.message, exc.status_code)
    return _error("QUESTIONNAIRE_FAILED", str(exc), 400)


class TurnRequest(qa_service.Turn):
    pass


class AnnounceRequest(BaseModel):
    session_id: str = ""


class DictionaryAttachRequest(BaseModel):
    source_version_id: str = ""
    sheet_name: str = ""


@router.get("/projects/{project_id}/questionnaire/sessions")
def questionnaire_history(
    project_id: str,
    session_id: str = "",
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Any:
    try:
        return qa_service.history(db, project_id, user_id, session_id)
    except ValueError as exc:
        raise _error("SESSION_NOT_FOUND", str(exc), 404) from exc


@router.post("/projects/{project_id}/questionnaire/turns")
def questionnaire_turn(
    project_id: str,
    request: TurnRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Any:
    try:
        return qa_service.turn(db, project_id, user_id, request)
    except ValueError as exc:
        raise _wrap(exc) from exc
    except StatisticsError as exc:
        raise _wrap(exc) from exc


@router.post("/projects/{project_id}/questionnaire/runs/{run_id}/announce")
def questionnaire_announce(
    project_id: str,
    run_id: str,
    request: AnnounceRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Any:
    try:
        return qa_service.announce(db, project_id, user_id, run_id, request.session_id)
    except ValueError as exc:
        raise _wrap(exc) from exc


@router.get("/projects/{project_id}/questionnaire/overview")
def questionnaire_overview(
    project_id: str,
    dataset_version_id: str = Query(..., min_length=1),
    sheet_name: str = "",
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Any:
    try:
        return qa_service.overview(
            db, user_id=user_id, project_id=project_id, dataset_version_id=dataset_version_id, sheet_name=sheet_name
        )
    except ValueError as exc:
        raise _wrap(exc) from exc
    except StatisticsError as exc:
        raise _wrap(exc) from exc


@router.get("/projects/{project_id}/data-dictionaries")
def list_dictionaries(
    project_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Any:
    return {"dictionaries": dictionary_service.list_project_dictionaries(db, user_id=user_id, project_id=project_id)}


@router.post("/projects/{project_id}/datasets/{dataset_version_id}/dictionary")
async def bind_dictionary_file(
    project_id: str,
    dataset_version_id: str,
    dictionary_file: UploadFile = File(...),
    sheet_name: str = Form(""),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Any:
    data = await dictionary_file.read()
    if len(data) > settings.upload_max_size_mb * 1024 * 1024:
        raise _error("DICTIONARY_TOO_LARGE", "数据字典文件超过上传上限", 413)
    try:
        return dictionary_service.bind_dictionary(
            db,
            user_id=user_id,
            project_id=project_id,
            dataset_version_id=dataset_version_id,
            file_name=dictionary_file.filename or "dictionary.txt",
            data=data,
            sheet_name=sheet_name or None,
        )
    except StatisticsError as exc:
        raise _wrap(exc) from exc
    except ValueError as exc:
        raise _wrap(exc) from exc


@router.post("/projects/{project_id}/datasets/{dataset_version_id}/dictionary/attach")
def attach_existing_dictionary(
    project_id: str,
    dataset_version_id: str,
    request: DictionaryAttachRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Any:
    try:
        return dictionary_service.bind_dictionary(
            db,
            user_id=user_id,
            project_id=project_id,
            dataset_version_id=dataset_version_id,
            source_version_id=request.source_version_id,
            sheet_name=request.sheet_name or None,
        )
    except StatisticsError as exc:
        raise _wrap(exc) from exc
    except ValueError as exc:
        raise _wrap(exc) from exc
