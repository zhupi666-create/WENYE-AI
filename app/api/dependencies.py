from app.repositories.memory import MemoryRepository, repository
from app.services.agent import EvidenceAgent


def get_repository() -> MemoryRepository:
    return repository


def get_agent() -> EvidenceAgent:
    return EvidenceAgent(repository)
