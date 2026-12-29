from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import get_agent, get_repository
from app.domain.models import AgentRequest, AgentResponse, SearchRequest, SearchResponse
from app.repositories.memory import MemoryRepository
from app.services.agent import EvidenceAgent

router = APIRouter(prefix="/projects/{project_id}", tags=["knowledge"])


@router.post("/search", response_model=SearchResponse)
def search(
    project_id: str,
    payload: SearchRequest,
    repository: MemoryRepository = Depends(get_repository),
) -> SearchResponse:
    if repository.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    results = repository.search(project_id, payload.query, payload.limit)
    return SearchResponse(query=payload.query, results=results, total=len(results))


@router.post("/chat", response_model=AgentResponse)
def chat(
    project_id: str,
    payload: AgentRequest,
    repository: MemoryRepository = Depends(get_repository),
    agent: EvidenceAgent = Depends(get_agent),
) -> AgentResponse:
    if repository.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return agent.answer(project_id, payload.question, payload.limit)
