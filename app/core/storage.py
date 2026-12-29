import hashlib
import os
import re
from collections.abc import Iterator
from pathlib import Path

from app.core.config import settings

CHUNK_SIZE = 1024 * 1024
STREAM_CHUNK_SIZE = 256 * 1024


def safe_filename(name: str) -> str:
    base = Path(name or "unnamed").name
    base = re.sub(r"[^\w.\-\u4e00-\u9fff ]", "_", base).strip()
    return base or "unnamed"


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def storage_target(scope: str, owner_id: str, resource_id: str, version: int, file_name: str) -> Path:
    """受控存储的最终路径。目录由系统生成，文件名只作展示用。"""

    safe_name = safe_filename(file_name)
    directory = settings.storage_path / scope / owner_id / resource_id
    return directory / f"v{version}_{safe_name}"


def save_bytes(scope: str, owner_id: str, resource_id: str, version: int, file_name: str, data: bytes) -> str:
    path = storage_target(scope, owner_id, resource_id, version, file_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def resolve_storage_path(storage_key: str) -> Path:
    """把存储键解析成受控目录内的绝对路径；越界一律拒绝。"""

    path = Path(storage_key).resolve()
    root = settings.storage_path.resolve()
    if root not in path.parents and path != root:
        raise ValueError("文件路径超出受控存储目录")
    return path


def read_bytes(storage_key: str) -> bytes:
    return resolve_storage_path(storage_key).read_bytes()


def stream_range(path: Path, start: int, end: int) -> Iterator[bytes]:
    """按块读取 [start, end] 字节，避免把整段视频读进内存。"""

    remaining = max(0, end - start + 1)
    with open(path, "rb") as handle:
        handle.seek(start)
        while remaining > 0:
            chunk = handle.read(min(STREAM_CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def atomic_move(temp_path: Path, target: Path) -> None:
    """同盘原子改名：中途崩溃只会留下 .part，不会留下「看起来完整」的版本。"""

    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(temp_path, target)


def disk_free_bytes() -> int:
    import shutil

    try:
        return shutil.disk_usage(settings.storage_path).free
    except OSError:
        return 0
