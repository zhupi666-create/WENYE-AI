"""项目资料选择器接口：统一列表、粘贴文本登记与授权状态。

三个端点只做一件事——让「选了哪些资料、授权了什么、能不能用」在服务端有据可查。
前端选择器只是这些字段的展示层，最终判定仍由
:mod:`app.modules.s0_shared.materials` 在做生成时重做一遍，不信任前端申报。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.db_models import Project
from app.core.security import get_user_id
from app.modules.s0_shared.materials import (
    PURPOSE_CLOUD,
    PURPOSE_LLM,
    project_materials,
    register_text_material,
)

router = APIRouter(prefix="/api/v1", tags=["materials"])

PURPOSE = Literal["llm", "cloud", "display"]


class TextMaterialRequest(BaseModel):
    title: str = Field(default="粘贴参考资料", max_length=300)
    text: str = Field(min_length=1)
    source_type: str = Field(default="reference_text", max_length=50)
    allow_llm: bool = False
    sensitivity: str = Field(default="normal", max_length=30)
    note: str = ""


def _project_or_404(db: Session, project_id: str, user_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id or project.status == "deleted":
        raise HTTPException(
            status_code=404,
            detail={"error_code": "PROJECT_NOT_FOUND", "message": "项目不存在或不属于当前用户"},
        )
    return project


@router.get("/projects/{project_id}/materials")
def list_project_materials(
    project_id: str,
    purpose: PURPOSE = Query("llm"),
    source_type: str | None = Query(None, max_length=50),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """资料选择器的数据源：文件类型、解析状态、模型处理授权状态一次返回。

    ``usable`` 是给前端置灰用的（已解析且已授权），真正的拦截在生成时再做一次。
    """

    _project_or_404(db, project_id, user_id)
    purpose_value = {"llm": PURPOSE_LLM, "cloud": PURPOSE_CLOUD, "display": "display"}[purpose]
    items = project_materials(db, project_id=project_id, purpose=purpose_value)
    if source_type:
        items = [item for item in items if item["source_type"] == source_type]
    return {
        "project_id": project_id,
        "purpose": purpose,
        "count": len(items),
        "usable_count": sum(1 for item in items if item["usable"]),
        "items": items,
    }


@router.post("/projects/{project_id}/sources/text", status_code=201)
def create_text_material(
    project_id: str,
    request: TextMaterialRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """把粘贴的参考资料登记为项目资料。

    这是替代 ``existing_protocol`` 等字段的唯一路径：先落成 ``Source`` +
    ``SourceVersion``，再由用户在这里确认模型处理授权。未勾选授权时照常登记，
    但 ``allow_llm=False``，生成时会被拦下并提示去授权。
    """

    _project_or_404(db, project_id, user_id)
    try:
        record = register_text_material(
            db,
            project_id=project_id,
            user_id=user_id,
            title=request.title,
            text=request.text,
            source_type=request.source_type,
            allow_llm=request.allow_llm,
            sensitivity=request.sensitivity,
            note=request.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "TEXT_MATERIAL_INVALID", "message": str(exc)}) from exc
    return record
