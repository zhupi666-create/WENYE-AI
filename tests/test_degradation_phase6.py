"""阶段六A：降级机制实测。

系统要能「缺什么就诚实地说缺什么」，而不是整站不可用。这里逐项验证：

1. 模型关闭 → 统计表照常产出，解释明确标记为未生成；
2. 外部模型调用失败 → 解释失败但统计结果不受影响（数值本来就不经过模型）；
3. 统计环境缺失 → 只挡统计执行，返回 503 与可读原因，其他接口照常；
4. ASR 关闭 → 转写入口 503，资料与项目接口不受影响。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pandas as pd
import pytest

from app.agent.adapter import LLMError
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import (
    DatasetVersion,
    Project,
    Source,
    SourcePolicy,
    SourceVersion,
)
from app.core.security import ensure_user
from app.modules.statistics import service as stat_service
from app.modules.statistics.runner import StatisticsError


def _frame(rows: int = 36, seed: int = 61213) -> pd.DataFrame:
    import numpy as np

    rng = np.random.default_rng(seed)
    base = rng.normal(0, 1, rows)
    return pd.DataFrame(
        {
            "respondent_id": [f"r{i:03d}" for i in range(rows)],
            "group": ["传承人"] * (rows // 2) + ["村民"] * (rows - rows // 2),
            "q1": np.floor(np.clip(3 + base + rng.normal(0, 0.4, rows), 1, 5)),
            "q2": np.floor(np.clip(3 + base + rng.normal(0, 0.4, rows), 1, 5)),
        }
    )


@pytest.fixture()
def degraded_studio(tmp_path: Path) -> dict[str, object]:
    suffix = uuid.uuid4().hex[:8]
    path = tmp_path / f"问卷_{suffix}.csv"
    _frame().to_csv(path, index=False, encoding="utf-8-sig")
    with SessionLocal() as db:
        user = ensure_user(db, f"user_degrade_{suffix}")
        project = Project(
            project_id=f"prj_deg_{suffix}",
            owner_user_id=user.user_id,
            name="降级测试",
            topic="非遗传承",
            status="active",
        )
        db.add(project)
        db.flush()
        source = Source(
            source_id=f"src_{suffix}",
            resource_scope="project",
            owner_user_id=user.user_id,
            project_id=project.project_id,
            source_type="questionnaire",
            title="问卷",
        )
        db.add(source)
        db.flush()
        version = SourceVersion(
            source_version_id=f"sv_{suffix}",
            source_id=source.source_id,
            version_number=1,
            file_name=path.name,
            storage_key=str(path),
            content_hash="hash",
            process_status="READY",
        )
        db.add(version)
        db.flush()
        dataset = DatasetVersion(
            dataset_version_id=f"dv_{suffix}",
            source_version_id=version.source_version_id,
            project_id=project.project_id,
            file_path=str(path),
        )
        db.add(dataset)
        db.commit()
        return {
            "user_id": user.user_id,
            "project_id": project.project_id,
            "dataset_id": dataset.dataset_version_id,
            "headers": {"X-User-Id": user.user_id},
        }


def _payload(studio: dict) -> dict:
    return {
        "dataset_version_id": studio["dataset_id"],
        "analysis_unit": "受访者",
        "estimand": "组间均值差",
        "design": "confirmatory",
        "alpha": 0.05,
        "missing_policy": "listwise",
        "steps": [
            {"step_id": "d1", "method": "descriptive", "purpose": "分布", "params": {"variables": ["q1"]}},
            {"step_id": "t1", "method": "ttest_ind", "purpose": "组间比较", "params": {"outcome": "q1", "group": "group"}},
        ],
        "research_question": "两组在传承意愿上是否有差异？",
    }


def test_model_off_still_produces_statistics(degraded_studio, monkeypatch, skill_state) -> None:
    skill_state.enable("wenye-statistical-analysis", "1.0.0")
    monkeypatch.setattr(settings, "llm_api_key", "", raising=False)
    monkeypatch.setattr(settings, "external_calls_enabled", False, raising=False)
    with SessionLocal() as db:
        project = db.get(Project, degraded_studio["project_id"])
        run = __import__("asyncio").run(
            stat_service.run_analysis(
                db,
                user_id=degraded_studio["user_id"],
                project=project,
                payload={**_payload(degraded_studio), "with_interpretation": True},
                with_interpretation=True,
            )
        )
        output = run.output_json
        completed = [step for step in output["steps"] if step["status"] == "completed"]
        assert completed, output
        assert output["interpretation"]["status"] == "skipped"
        assert output["interpretation"]["code"] == "LLM_NOT_CONFIGURED"
        assert output["interpretation_steps"] if "interpretation_steps" in output else True


def test_external_failure_does_not_damage_statistics(degraded_studio, monkeypatch, skill_state) -> None:
    skill_state.enable("wenye-statistical-analysis", "1.0.0")
    monkeypatch.setattr(settings, "llm_api_key", "test-key", raising=False)
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:9", raising=False)
    monkeypatch.setattr(settings, "llm_model", "test-model", raising=False)

    async def _boom(self, **kwargs):  # noqa: ANN001
        raise LLMError("模拟外部服务故障")

    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", _boom)
    with SessionLocal() as db:
        project = db.get(Project, degraded_studio["project_id"])
        run = __import__("asyncio").run(
            stat_service.run_analysis(
                db,
                user_id=degraded_studio["user_id"],
                project=project,
                payload={**_payload(degraded_studio), "with_interpretation": True},
                with_interpretation=True,
            )
        )
        output = run.output_json
        assert [step for step in output["steps"] if step["status"] == "completed"]
        assert output["interpretation"]["status"] == "failed"
        assert output["interpretation"]["code"] == "LLM_CALL_FAILED"


def test_stats_environment_missing_is_reported_not_hidden(degraded_studio, monkeypatch) -> None:
    from app.modules.statistics import runner

    monkeypatch.setattr(runner, "STATS_PYTHON", Path("definitely-not-a-python.exe"))
    with SessionLocal() as db:
        project = db.get(Project, degraded_studio["project_id"])
        with pytest.raises(StatisticsError) as exc:
            __import__("asyncio").run(
                stat_service.run_analysis(
                    db,
                    user_id=degraded_studio["user_id"],
                    project=project,
                    payload=_payload(degraded_studio),
                    with_interpretation=False,
                )
            )
    assert exc.value.code == "STATS_ENV_MISSING"
    assert exc.value.status_code == 503

    status = runner.stats_environment_status()
    assert status["ready"] is False


def test_asr_disabled_returns_503_but_other_features_work(api_client, degraded_studio, monkeypatch) -> None:
    monkeypatch.setattr(settings, "asr_enabled", False, raising=False)
    monkeypatch.setattr(settings, "asr_provider", "tencent", raising=False)
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        source = Source(
            source_id=f"src_audio_{suffix}",
            resource_scope="project",
            owner_user_id=degraded_studio["user_id"],
            project_id=degraded_studio["project_id"],
            source_type="audio",
            title="访谈录音",
        )
        db.add(source)
        db.flush()
        version = SourceVersion(
            source_version_id=f"sv_audio_{suffix}",
            source_id=source.source_id,
            version_number=1,
            file_name="访谈.wav",
            storage_key="storage/访谈.wav",
            content_hash="hash",
            process_status="READY",
            metadata_json={"media": {"duration_ms": 3000}},
        )
        db.add(version)
        db.add(
            SourcePolicy(
                policy_id=f"pol_audio_{suffix}",
                source_id=source.source_id,
                consent_status="granted",
                allow_cloud=True,
                allow_llm=False,
                allow_display=True,
            )
        )
        db.commit()
        version_id = version.source_version_id

    response = api_client.post(
        f"/api/v1/source-versions/{version_id}/transcriptions",
        json={"language": "zh", "confirm_cloud": True},
        headers=degraded_studio["headers"],
    )
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["error_code"] == "ASR_NOT_CONFIGURED"

    # 转写不可用不影响资料列表与项目读取。
    assert api_client.get(f"/api/v1/projects/{degraded_studio['project_id']}", headers=degraded_studio["headers"]).status_code == 200
    assert api_client.get(f"/api/v1/projects/{degraded_studio['project_id']}/sources", headers=degraded_studio["headers"]).status_code == 200


def test_mock_asr_provider_keeps_poll_state_across_requests(monkeypatch) -> None:
    """mock 提供方必须是进程内单例。

    它靠实例上的 ``_polls`` 计数把「提交 → doing → success」推进下去。如果每次
    ``get_provider()`` 都新建一个实例，计数每轮归零，任务会永远停在
    ``waiting_provider``——本地联调与自动化测试都会卡在这里，而真实供应商不受影响，
    所以只有单例这条断言能提前发现它。
    """

    from app.integrations import asr as asr_module

    monkeypatch.setattr(settings, "asr_provider", "mock", raising=False)
    monkeypatch.setattr(asr_module, "_override", None, raising=False)
    monkeypatch.setattr(asr_module, "_mock_instance", None, raising=False)

    first = asr_module.get_provider()
    second = asr_module.get_provider()
    assert first is second, "mock 提供方被重复实例化，轮询状态会丢失"

    task_ref = first.submit_task(engine="16k_zh", media_data=b"\x00" * 32)
    assert first.describe_task(task_ref).status == "processing"
    # 换一次调用拿到的仍是同一个实例，计数才继续往下走。
    assert asr_module.get_provider().describe_task(task_ref).status == "success"
