import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


class TaskRecord(BaseModel):
    task_id: str
    task_type: str
    status: str = "queued"
    progress: int = Field(default=0, ge=0, le=100)
    message: str = ""
    error: str | None = None
    created_at: datetime
    updated_at: datetime


class TaskManager:
    def __init__(self) -> None:
        self._tasks: dict[str, TaskRecord] = {}

    def create(self, task_type: str) -> TaskRecord:
        now = datetime.now(UTC)
        record = TaskRecord(
            task_id=f"task_{uuid4().hex[:12]}",
            task_type=task_type,
            created_at=now,
            updated_at=now,
        )
        self._tasks[record.task_id] = record
        return record

    def get(self, task_id: str) -> TaskRecord | None:
        return self._tasks.get(task_id)

    def update(self, task_id: str, **changes: Any) -> TaskRecord:
        record = self._tasks[task_id]
        updated = record.model_copy(update={**changes, "updated_at": datetime.now(UTC)})
        self._tasks[task_id] = updated
        return updated

    def schedule(
        self,
        task_id: str,
        handler: Callable[[Callable[[int, str], None]], Awaitable[None]],
    ) -> None:
        asyncio.create_task(self._run(task_id, handler))

    async def _run(
        self,
        task_id: str,
        handler: Callable[[Callable[[int, str], None]], Awaitable[None]],
    ) -> None:
        self.update(task_id, status="running", progress=1, message="任务开始")

        def progress(value: int, message: str) -> None:
            self.update(task_id, progress=max(0, min(100, value)), message=message)

        try:
            await handler(progress)
            self.update(task_id, status="completed", progress=100, message="任务完成")
        except Exception as exc:  # noqa: BLE001 - task boundary must persist failures
            self.update(task_id, status="failed", error=str(exc), message="任务失败")


task_manager = TaskManager()
