from datetime import datetime
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db_models import CaseCollection, ChatMessage, ChatSession, Project, Source, SourceVersion, Task, User
from app.modules.m4_case_library.service import get_case
from app.schemas.v2 import ProjectCreateRequest


def create_project(db: Session, user_id: str, request: ProjectCreateRequest) -> Project:
    project = Project(
        project_id=f"prj_{uuid4().hex[:12]}",
        owner_user_id=user_id,
        name=request.name,
        topic=request.topic,
        description=request.description,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def get_owned_project(db: Session, project_id: str, user_id: str) -> Project | None:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id or project.status == "deleted":
        return None
    return project


def project_source_count(db: Session, project_id: str) -> int:
    return int(db.scalar(select(func.count(Source.source_id)).where(Source.project_id == project_id, Source.deleted_at.is_(None))) or 0)


def ensure_case_collection(db: Session, case_id: str | None) -> bool:
    """Register a known case before it is referenced by a chat session.

    Case IDs shown in the UI come from the case catalog on disk, while
    ``chat_sessions.case_id`` is a foreign key to ``case_collections``.  Without
    this registration, selecting a case and then sending a message fails with a
    foreign key violation (HTTP 500).  Unknown case IDs are rejected by the
    API layer instead of being silently inserted here.
    """

    if not case_id:
        return False
    if db.get(CaseCollection, case_id) is not None:
        return True
    item = get_case(case_id)
    if item is None:
        return False
    metadata = item.get("metadata") or {}
    db.add(
        CaseCollection(
            case_id=case_id,
            title=str(item.get("title") or case_id),
            root_path=str(item.get("root_path") or ""),
            status=str(item.get("status") or "published"),
            metadata_json=dict(metadata) if isinstance(metadata, dict) else {},
        )
    )
    db.commit()
    return True


def list_chat_history(db: Session, session_id: str, limit: int = 8) -> list[dict[str, object]]:
    """Return recent turns in chronological order for context-aware answering."""

    rows = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.message_id.desc())
        .limit(limit)
    ).all()
    history: list[dict[str, object]] = []
    for row in reversed(rows):
        result = row.result_json if isinstance(row.result_json, dict) else {}
        history.append({"role": row.role, "content": row.content, "intent": result.get("intent")})
    return history


def create_chat_session(db: Session, user_id: str, project_id: str | None, case_id: str | None, title: str) -> ChatSession:
    session = ChatSession(
        session_id=f"ses_{uuid4().hex[:12]}",
        owner_user_id=user_id,
        project_id=project_id,
        case_id=case_id,
        title=title,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def get_chat_session(db: Session, session_id: str, user_id: str) -> ChatSession | None:
    session = db.get(ChatSession, session_id)
    if session is None or session.owner_user_id != user_id:
        return None
    return session


def save_chat_message(db: Session, session_id: str, role: str, content: str, result_json: dict) -> ChatMessage:
    message = ChatMessage(
        message_id=f"msg_{uuid4().hex[:12]}",
        session_id=session_id,
        role=role,
        content=content,
        result_json=result_json,
    )
    db.add(message)
    db.commit()
    db.refresh(message)
    return message
