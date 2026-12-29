"""统计执行与混合方法整合的异步任务机制：提交、进度、幂等、取消、重试。

这些用例走真实 HTTP 接口与真实调度路径（本地线程 + 独立会话），不使用桩：
统计量仍由 Python 3.13 子进程算，任务状态真的落在 ``tasks`` 表里。
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.db_models import AnalysisRun, Task
from app.modules.statistics.cancellation import JobCancelled
from app.modules.statistics.service import run_analysis


def _frame(rows: int = 40, seed: int = 20261213) -> pd.DataFrame:
    import numpy as np

    rng = np.random.default_rng(seed)
    f1 = rng.normal(0, 1, rows)
    return pd.DataFrame(
        {
            "respondent_id": [f"r{i:03d}" for i in range(rows)],
            "group": ["传承人"] * (rows // 2) + ["村民"] * (rows - rows // 2),
            "q1": np.floor(np.clip(3 + f1 + rng.normal(0, 0.4, rows), 1, 5)),
            "q2": np.floor(np.clip(3 + f1 + rng.normal(0, 0.4, rows), 1, 5)),
            "q3": np.floor(np.clip(3 + f1 + rng.normal(0, 0.4, rows), 1, 5)),
        }
    )


@pytest.fixture()
def studio(api_client, tmp_path: Path) -> dict[str, object]:
    """独立用户 + 独立项目 + 一份真实 CSV 数据集（直接落库，不依赖解析流水线）。"""

    from app.core.db_models import DatasetVersion, Source, SourceVersion

    suffix = uuid.uuid4().hex[:8]
    user_id = f"user_async_{suffix}"
    headers = {"X-User-Id": user_id}
    created = api_client.post(
        "/api/v1/projects", json={"name": "异步任务测试", "topic": "非遗传承"}, headers=headers
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["project_id"]

    path = tmp_path / f"questionnaire_{suffix}.csv"
    _frame().to_csv(path, index=False, encoding="utf-8-sig")
    with SessionLocal() as db:
        source = Source(
            source_id=f"src_{suffix}",
            resource_scope="project",
            owner_user_id=user_id,
            project_id=project_id,
            source_type="questionnaire",
            title="匿名问卷",
        )
        version = SourceVersion(
            source_version_id=f"sv_{suffix}",
            source_id=source.source_id,
            version_number=1,
            file_name=path.name,
            storage_key=str(path),
            content_hash="hash",
            process_status="READY",
        )
        db.add_all([source, version])
        db.flush()
        dataset = DatasetVersion(
            dataset_version_id=f"dv_{suffix}",
            source_version_id=version.source_version_id,
            project_id=project_id,
            file_path=str(path),
            field_mapping={},
            quality_report={},
        )
        db.add(dataset)
        db.commit()
        dataset_id = dataset.dataset_version_id
    return {"user_id": user_id, "headers": headers, "project_id": project_id, "dataset_id": dataset_id}


def test_sqlite_pragmas_keep_polling_reads_alive() -> None:
    """轮询读与任务写必须能并存。

    网页验收时踩过：任务在后台写进度，前端 1.5 秒轮询一次 `/tasks/{id}`，SQLite
    回滚日志模式下读被写挡住，轮询收到 500，一次已经跑完的计算白费。这里把两条
    前提钉住：库开 WAL（读不阻塞写），连接带 busy_timeout（真撞锁时等待而非立刻
    失败）。生产用 PostgreSQL，不受这一条约束，但开发/演示环境必须成立。
    """

    from sqlalchemy import text

    from app.core.database import db_backend

    if not db_backend.startswith("sqlite"):
        pytest.skip("当前后端不是 SQLite")

    with SessionLocal() as db:
        journal = str(db.execute(text("PRAGMA journal_mode")).scalar() or "").lower()
        busy = int(db.execute(text("PRAGMA busy_timeout")).scalar() or 0)
    assert journal == "wal", f"journal_mode 应为 wal，实际 {journal}"
    assert busy >= 5000, f"busy_timeout 应放宽到 5 秒以上，实际 {busy}ms"


def _run_body(studio: dict, *, async_mode: bool = True) -> dict:
    return {
        "dataset_version_id": studio["dataset_id"],
        "analysis_unit": "受访者",
        "estimand": "组间均值差",
        "design": "confirmatory",
        "alpha": 0.05,
        "missing_policy": "listwise",
        "steps": [
            {
                "step_id": "d1",
                "method": "descriptive",
                "purpose": "了解意愿分布",
                "params": {"variables": ["q1", "q2"]},
            },
            {
                "step_id": "t1",
                "method": "ttest_ind",
                "purpose": "比较两组",
                "params": {"outcome": "q1", "group": "group"},
            },
        ],
        "research_question": "两组在传承意愿上是否有差异？",
        "with_interpretation": False,
        "async_mode": async_mode,
    }


def _wait(api_client, headers: dict, task_id: str, timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        response = api_client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return last
        time.sleep(0.3)
    raise AssertionError(f"任务未在 {timeout}s 内结束，最后状态：{last}")


def test_async_submit_returns_immediately_and_completes(api_client, studio) -> None:
    started = time.monotonic()
    response = api_client.post(
        f"/api/v1/projects/{studio['project_id']}/statistics/run",
        json=_run_body(studio),
        headers=studio["headers"],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["async"] is True
    assert body["task_id"].startswith("task_")
    # 提交必须立即返回：真正的计算在后台线程里，接口不等结果。
    assert time.monotonic() - started < 10, "异步提交不应阻塞到计算结束"

    task = _wait(api_client, studio["headers"], body["task_id"])
    assert task["status"] == "SUCCEEDED", task
    assert task["progress"] == 100
    assert task["phase"] == "completed"
    assert task["result_id"].startswith("ar_")

    detail = api_client.get(f"/api/v1/statistics/runs/{task['result_id']}", headers=studio["headers"])
    assert detail.status_code == 200, detail.text
    payload = detail.json()
    assert payload["analysis_run_id"] == task["result_id"]
    output = payload["output"]
    assert [step["step_id"] for step in output["steps"]] == ["d1", "t1"]
    assert output["steps"][1]["result"]["result"]["p_value"] is not None


def test_async_submit_is_idempotent(api_client, studio) -> None:
    body = _run_body(studio)
    first = api_client.post(
        f"/api/v1/projects/{studio['project_id']}/statistics/run", json=body, headers=studio["headers"]
    )
    second = api_client.post(
        f"/api/v1/projects/{studio['project_id']}/statistics/run", json=body, headers=studio["headers"]
    )
    assert first.status_code == second.status_code == 200
    assert first.json()["task_id"] == second.json()["task_id"], "同一份请求重复提交必须复用任务"

    with SessionLocal() as db:
        rows = db.scalars(
            select(Task).where(
                Task.owner_user_id == studio["user_id"], Task.task_type == "statistics_run"
            )
        ).all()
        assert len(rows) == 1
    _wait(api_client, studio["headers"], first.json()["task_id"])


def test_explicit_idempotency_key_wins(api_client, studio) -> None:
    body = _run_body(studio)
    headers = {**studio["headers"], "Idempotency-Key": "ui-retry-001"}
    first = api_client.post(
        f"/api/v1/projects/{studio['project_id']}/statistics/run", json=body, headers=headers
    )
    changed = {**body, "alpha": 0.01}
    second = api_client.post(
        f"/api/v1/projects/{studio['project_id']}/statistics/run", json=changed, headers=headers
    )
    assert first.json()["task_id"] == second.json()["task_id"], "显式幂等键相同时必须命中同一任务"
    _wait(api_client, studio["headers"], first.json()["task_id"])


def test_retry_requeues_failed_task(api_client, studio) -> None:
    body = _run_body(studio)
    submitted = api_client.post(
        f"/api/v1/projects/{studio['project_id']}/statistics/run", json=body, headers=studio["headers"]
    ).json()
    task_id = submitted["task_id"]
    _wait(api_client, studio["headers"], task_id)

    # 手工制造一次失败，模拟「执行过程中抛错且自动重试用尽」。
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        task.status = "FAILED"
        task.phase = "failed"
        task.error_code = "STATS_TIMEOUT"
        task.error_message = "模拟超时"
        db.commit()

    refused = api_client.post(
        f"/api/v1/statistics/tasks/{task_id}/retry",
        headers=studio["headers"],
    )
    assert refused.status_code in (200, 202), refused.text
    again = _wait(api_client, studio["headers"], task_id)
    assert again["status"] == "SUCCEEDED", again
    assert again["attempt_count"] >= 1


def test_cancel_is_honoured_before_compute(api_client, studio) -> None:
    """服务层在阶段边界检查取消信号：取消后不得落库任何运行记录。"""

    with SessionLocal() as db:
        from app.core.db_models import Project

        project = db.get(Project, studio["project_id"])
        before = db.scalar(
            select(AnalysisRun).where(AnalysisRun.project_id == studio["project_id"]).with_only_columns(
                AnalysisRun.analysis_run_id
            )
        )
        with pytest.raises(JobCancelled):
            import asyncio

            asyncio.run(
                run_analysis(
                    db,
                    user_id=studio["user_id"],
                    project=project,
                    payload=_run_body(studio, async_mode=False),
                    with_interpretation=False,
                    is_cancelled=lambda: True,
                )
            )
        db.rollback()
        after = db.scalar(
            select(AnalysisRun).where(AnalysisRun.project_id == studio["project_id"]).with_only_columns(
                AnalysisRun.analysis_run_id
            )
        )
        assert before == after, "取消后不得留下运行记录"


def test_cancel_endpoint_marks_task_cancelled(api_client, studio) -> None:
    body = _run_body(studio)
    submitted = api_client.post(
        f"/api/v1/projects/{studio['project_id']}/statistics/run", json=body, headers=studio["headers"]
    ).json()
    cancelled = api_client.post(
        f"/api/v1/tasks/{submitted['task_id']}/cancel", headers=studio["headers"]
    )
    assert cancelled.status_code == 200, cancelled.text
    final = _wait(api_client, studio["headers"], submitted["task_id"], timeout=120)
    assert final["status"] in {"CANCELLED", "SUCCEEDED"}, final
    if final["status"] == "CANCELLED":
        assert final["result_id"] is None
