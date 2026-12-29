from fastapi import APIRouter, Depends, HTTPException, status

from app.api.dependencies import get_repository
from app.domain.models import ProjectCreate, ProjectRead
from app.repositories.memory import MemoryRepository

router = APIRouter(prefix="/projects", tags=["projects"])


@router.post("", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
def create_project(
    payload: ProjectCreate,
    repository: MemoryRepository = Depends(get_repository),
) -> ProjectRead:
    return repository.create_project(payload)


@router.get("", response_model=list[ProjectRead])
def list_projects(repository: MemoryRepository = Depends(get_repository)) -> list[ProjectRead]:
    return repository.list_projects()


@router.get("/{project_id}", response_model=ProjectRead)
def get_project(
    project_id: str,
    repository: MemoryRepository = Depends(get_repository),
) -> ProjectRead:
    project = repository.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    project.source_count = len(repository.list_sources(project_id))
    return project
