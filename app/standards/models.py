"""标准体系的数据结构（运行时使用，不建库表；落库表见改造方案 C10，后续阶段实施）。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class StandardDoc:
    """一份已注册的标准规范。"""

    standard_id: str
    title: str
    version: str
    status: str
    path: str                      # 相对 resources 目录的路径
    applies_to: list[str] = field(default_factory=list)
    load_mode: str = "digest"      # digest / full / none
    budget_chars: int = 500
    checks: list[str] = field(default_factory=list)
    effective_from: str = ""
    checksum: str = ""             # 文件 sha256 前 16 位，空表示文件缺失
    file_exists: bool = True

    def as_dict(self) -> dict:
        return {
            "standard_id": self.standard_id,
            "title": self.title,
            "version": self.version,
            "status": self.status,
            "path": self.path,
            "applies_to": list(self.applies_to),
            "load_mode": self.load_mode,
            "budget_chars": self.budget_chars,
            "checks": list(self.checks),
            "effective_from": self.effective_from,
            "checksum": self.checksum,
            "file_exists": self.file_exists,
        }
