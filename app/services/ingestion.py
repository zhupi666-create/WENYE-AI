from collections.abc import Callable

from app.domain.models import SegmentRead
from app.repositories.memory import MemoryRepository


async def process_source(
    source_id: str,
    repository: MemoryRepository,
    progress: Callable[[int, str], None],
) -> None:
    source = repository.get_source(source_id)
    if source is None:
        raise ValueError("资料不存在")

    repository.update_source(source_id, status="processing")
    progress(20, "正在读取资料")
    content = (source.content or "").replace("\r\n", "\n").strip()
    progress(50, "正在分段")

    segments: list[SegmentRead] = []
    for ordinal, raw_line in enumerate(content.split("\n"), start=1):
        text = raw_line.strip()
        if not text:
            continue
        segments.append(
            SegmentRead(
                segment_id=f"seg_{source_id}_{ordinal}",
                source_id=source_id,
                source_version=source.version,
                ordinal=ordinal,
                text=text,
                locator={"paragraph": ordinal},
            )
        )

    progress(80, "正在建立资料索引")
    repository.replace_segments(source_id, segments)
    progress(100, f"已建立 {len(segments)} 个资料段落")
