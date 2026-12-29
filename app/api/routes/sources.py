from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.api.dependencies import get_repository
from app.core.config import settings
from app.core.task_manager import task_manager
from app.domain.models import SourceCreate, SourceRead, SourceType, TaskAccepted
from app.repositories.memory import MemoryRepository
from app.services.ingestion import process_source

router = APIRouter(prefix="/projects/{project_id}/sources", tags=["sources"])


def _ensure_project(project_id: str, repository: MemoryRepository) -> None:
    if repository.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="项目不存在")


@router.post("", response_model=SourceRead, status_code=status.HTTP_201_CREATED)
def create_source(
    project_id: str,
    payload: SourceCreate,
    repository: MemoryRepository = Depends(get_repository),
) -> SourceRead:
    _ensure_project(project_id, repository)
    return repository.create_source(project_id, payload)


@router.post("/upload", response_model=SourceRead, status_code=status.HTTP_201_CREATED)
async def upload_source(
    project_id: str,
    file: UploadFile = File(...),
    source_type: SourceType = Form(SourceType.other),
    title: str | None = Form(None),
    repository: MemoryRepository = Depends(get_repository),
) -> SourceRead:
    _ensure_project(project_id, repository)
    raw = await file.read()
    max_bytes = settings.upload_max_size_mb * 1024 * 1024
    if len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail="文件超过大小限制")

    file_name = Path(file.filename or "unnamed").name
    extension = Path(file_name).suffix.lower()
    allowed = {item.strip().lower() for item in settings.allowed_file_extensions.split(",")}
    if extension and extension not in allowed:
        raise HTTPException(status_code=415, detail=f"暂不支持文件类型：{extension}")

    target_dir = settings.data_path / "uploads" / project_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / file_name
    target_path.write_bytes(raw)

    text_extensions = {".txt", ".md", ".csv"}
    content = raw.decode("utf-8", errors="replace") if extension in text_extensions else None
    payload = SourceCreate(
        source_type=source_type,
        title=title or Path(file_name).stem,
        file_name=file_name,
        content=content,
    )
    return repository.create_source(project_id, payload, stored_path=str(target_path))


@router.get("", response_model=list[SourceRead])
def list_sources(
    project_id: str,
    repository: MemoryRepository = Depends(get_repository),
) -> list[SourceRead]:
    _ensure_project(project_id, repository)
    return repository.list_sources(project_id)


@router.post("/{source_id}/process", response_model=TaskAccepted, status_code=status.HTTP_202_ACCEPTED)
async def process_source_route(
    project_id: str,
    source_id: str,
    repository: MemoryRepository = Depends(get_repository),
) -> TaskAccepted:
    _ensure_project(project_id, repository)
    source = repository.get_source(source_id)
    if source is None or source.project_id != project_id:
        raise HTTPException(status_code=404, detail="资料不存在")

    task = task_manager.create("source_ingestion")
    task_manager.schedule(
        task.task_id,
        lambda progress: process_source(source_id, repository, progress),
    )
    return TaskAccepted(task_id=task.task_id, status=task.status)
