from app.domain.models import AgentResponse
from app.repositories.memory import MemoryRepository


class EvidenceAgent:
    """首版证据检索智能体；真实模型接入后替换 answer 生成器即可。"""

    def __init__(self, repository: MemoryRepository) -> None:
        self.repository = repository

    def answer(self, project_id: str, question: str, limit: int = 6) -> AgentResponse:
        evidence = self.repository.search(project_id, question, limit=limit)
        if not evidence:
            return AgentResponse(
                question=question,
                answer="当前项目资料中没有检索到足够的直接证据，建议补充检索词或检查资料是否已经完成处理。",
                evidence=[],
                coverage="none",
                provider="deterministic-retrieval",
            )

        lines = [
            f"当前项目检索到 {len(evidence)} 条相关资料。首版系统先返回可核验证据，暂不基于未配置的模型扩展推断："
        ]
        for index, item in enumerate(evidence, start=1):
            lines.append(f"{index}. {item.quote}（来源：{item.source_title}，段落 {item.locator.get('paragraph', '?')}）")
        return AgentResponse(
            question=question,
            answer="\n".join(lines),
            evidence=evidence,
            coverage="partial" if len(evidence) < limit else "good",
            provider="deterministic-retrieval",
        )
