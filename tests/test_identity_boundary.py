"""普通用户身份下的完整链路与越权边界。

本文件全程**不注入** ``X-User-Id``：账号走真实注册 → 邮箱验证 → 登录，拿到会话
Cookie 与 CSRF 令牌，之后每个写请求都带 ``X-CSRF-Token``。这正是浏览器里页面实际
走的那条链路，而不是「把开发身份头换个名字」。

三组断言：

1. 普通用户在自己项目里能从提交跑到导出（异步提交 → 轮询进度 → 取结果 → 审核 →
   复现校验 → 导出 Markdown），且 ``/auth/me`` 明确报告自己不是开发身份；
2. 另一个普通用户对这些运行、任务、项目的读 / 改 / 导出全部被拒；
3. ``APP_ENV=production`` 时开发身份通道彻底失效：``X-User-Id`` 被忽略，没有会话
   一律 401，而真实会话照常可用。

第 3 条是「正式部署前必须能关掉」的可执行证据：`dev_identity_enabled` 是
`allow_dev_user_header and not production_auth_required` 的派生属性，所以只要
`APP_ENV=production` 或 `AUTH_REQUIRED=true`，即便有人把 `ALLOW_DEV_USER_HEADER`
留在 `true`，通道也不会打开。这里就把这个组合钉住。
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import (
    AnalysisRun,
    DatasetVersion,
    Project,
    Source,
    SourceVersion,
    Task,
    User,
)
from app.main import app

PASSWORD = "Password123"


# --------------------------------------------------------------------------- #
# 夹具：普通用户（真实注册 + 登录）与真实数据集
# --------------------------------------------------------------------------- #


def _frame(rows: int = 30, seed: int = 20261213) -> pd.DataFrame:
    import numpy as np

    rng = np.random.default_rng(seed)
    latent = rng.normal(0, 1, rows)
    return pd.DataFrame(
        {
            "respondent_id": [f"r{i:03d}" for i in range(rows)],
            "group": ["传承人"] * (rows // 2) + ["村民"] * (rows - rows // 2),
            "q1": np.round(3 + latent + rng.normal(0, 0.3, rows), 2),
            "q2": np.round(3 + latent + rng.normal(0, 0.3, rows), 2),
        }
    )


@pytest.fixture()
def normal_user(api_client, monkeypatch):
    """返回一个「造普通用户」的工厂：注册、验证、登录全部走真实接口。

    每次调用产生独立邮箱与独立 TestClient（独立 Cookie 罐），因此两个用户可以
    真正并存。限流阈值抬高只是为了避免同一进程里多个用例互相挤占窗口——限流本身
    在 `test_auth.py` 里有单独用例，这里不重复验证。
    """

    monkeypatch.setattr(settings, "registration_enabled", True, raising=False)
    monkeypatch.setattr(settings, "auth_test_mode", True, raising=False)
    monkeypatch.setattr(settings, "registration_rate_limit_per_hour", 500, raising=False)
    monkeypatch.setattr(settings, "login_rate_limit_per_minute", 500, raising=False)

    def _create(label: str) -> dict[str, object]:
        email = f"{label}_{uuid.uuid4().hex[:8]}@example.org"
        client = TestClient(app)
        registered = client.post(
            "/api/v1/auth/register",
            json={
                "email": email,
                "password": PASSWORD,
                "display_name": f"{label}研究者",
                "accept_terms": True,
                "privacy_policy_version": settings.privacy_policy_version,
            },
        )
        assert registered.status_code == 201, registered.text
        token = registered.json().get("test_token")
        assert token, "测试模式应返回验证凭证，否则本用例无法完成真实登录"
        verified = client.post("/api/v1/auth/verify-email", json={"token": token})
        assert verified.status_code == 200, verified.text
        logged = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert logged.status_code == 200, logged.text
        csrf = client.cookies.get(settings.csrf_cookie_name)
        assert csrf, "登录后必须下发 CSRF Cookie，否则页面无法发起写请求"
        return {
            "client": client,
            "user_id": logged.json()["user"]["user_id"],
            "email": email,
            "csrf": csrf,
            "write_headers": {"X-CSRF-Token": csrf},
        }

    return _create


def _make_dataset(user: dict, project_id: str) -> str:
    """给用户的项目挂一份真实 CSV 数据集。

    文件落在 ``settings.storage_path`` 下——统计执行器只接受白名单根目录里的
    真实文件，写到别处会被 403 挡掉（那是 `test_stats_resources.py` 的断言）。
    """

    suffix = uuid.uuid4().hex[:8]
    directory = settings.storage_path / "datasets"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"identity_{suffix}.csv"
    _frame().to_csv(path, index=False, encoding="utf-8-sig")
    with SessionLocal() as db:
        source = Source(
            source_id=f"src_{suffix}",
            resource_scope="project",
            owner_user_id=str(user["user_id"]),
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
            content_hash=f"hash-{suffix}",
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
        return dataset.dataset_version_id


def _run_body(dataset_id: str) -> dict[str, object]:
    return {
        "dataset_version_id": dataset_id,
        "analysis_unit": "受访者",
        "estimand": "组间均值差",
        "design": "confirmatory",
        "alpha": 0.05,
        "missing_policy": "listwise",
        "steps": [
            {
                "step_id": "d1",
                "method": "descriptive",
                "purpose": "了解传承意愿分布",
                "params": {"variables": ["q1", "q2"]},
            },
            {
                "step_id": "t1",
                "method": "ttest_ind",
                "purpose": "比较两组均值",
                "params": {"outcome": "q1", "group": "group"},
            },
        ],
        "research_question": "传承人与村民在传承意愿上是否有差异？",
        # 不解释：本用例验证的是身份与链路，不消耗模型额度。
        "with_interpretation": False,
        "async_mode": True,
    }


def _wait(client: TestClient, headers: dict[str, str], task_id: str, timeout: float = 180.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return last
        time.sleep(0.3)
    raise AssertionError(f"任务未在 {timeout}s 内结束，最后状态：{last}")


# --------------------------------------------------------------------------- #
# 1) 普通用户的定量分析全流程（不使用 X-User-Id）
# --------------------------------------------------------------------------- #


def test_normal_login_runs_full_quantitative_flow(api_client, normal_user) -> None:
    user = normal_user("quant")
    client: TestClient = user["client"]

    # 登录态自证：/auth/me 认的是会话，且明确报告不是开发身份。
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["user"]["user_id"] == user["user_id"]
    assert me.json()["user"]["is_dev_identity"] is False

    # 不带 CSRF 的写请求必须被挡：前台页面若漏带令牌，不能静默通过。
    blocked = client.post("/api/v1/projects", json={"name": "缺令牌的项目"})
    assert blocked.status_code == 403, blocked.text

    created = client.post(
        "/api/v1/projects",
        json={"name": "普通用户验收项目", "topic": "非遗传承"},
        headers=user["write_headers"],
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["project_id"]

    with SessionLocal() as db:
        project = db.get(Project, project_id)
        assert project is not None and project.owner_user_id == user["user_id"]

    dataset_id = _make_dataset(user, project_id)

    # 异步提交：接口立刻返回任务句柄，不等待子进程算完。
    submitted = client.post(
        f"/api/v1/projects/{project_id}/statistics/run",
        json=_run_body(dataset_id),
        headers=user["write_headers"],
    )
    assert submitted.status_code == 200, submitted.text
    body = submitted.json()
    assert body["async"] is True and body["task_id"].startswith("task_")

    task = _wait(client, {}, body["task_id"])
    assert task["status"] == "SUCCEEDED", task
    assert task["phase"] == "completed" and task["progress"] == 100
    run_id = task["result_id"]
    assert run_id and run_id.startswith("ar_")

    detail = client.get(f"/api/v1/statistics/runs/{run_id}")
    assert detail.status_code == 200, detail.text
    output = detail.json()["output"]
    assert [step["step_id"] for step in output["steps"]] == ["d1", "t1"]
    # 数值确实来自 StatResult，不是占位。
    assert output["steps"][1]["result"]["result"]["p_value"] is not None

    reviewed = client.post(
        f"/api/v1/statistics/runs/{run_id}/review",
        json={"decision": "ACCEPTED", "note": "人工核对通过"},
        headers=user["write_headers"],
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["review_status"] == "ACCEPTED"

    verified = client.post(
        f"/api/v1/statistics/runs/{run_id}/verify", headers=user["write_headers"]
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["reproducible"] is True, verified.json()

    exported = client.get(f"/api/v1/statistics/runs/{run_id}/export")
    assert exported.status_code == 200, exported.text
    markdown = exported.content.decode("utf-8")
    assert "# 统计分析报告" in markdown and "普通用户验收项目" in markdown
    assert "## 分析计划" in markdown


# --------------------------------------------------------------------------- #
# 2) 跨用户越权：读、改、导出、任务，一律拒绝
# --------------------------------------------------------------------------- #


@pytest.fixture()
def owned_run(api_client, normal_user) -> dict[str, object]:
    """用户 A 的一条已完成的统计运行 + 一条混合整合运行 + 一个任务句柄。"""

    owner = normal_user("owner")
    client: TestClient = owner["client"]
    created = client.post(
        "/api/v1/projects",
        json={"name": "A 的项目", "topic": "非遗传承"},
        headers=owner["write_headers"],
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["project_id"]
    dataset_id = _make_dataset(owner, project_id)

    submitted = client.post(
        f"/api/v1/projects/{project_id}/statistics/run",
        json=_run_body(dataset_id),
        headers=owner["write_headers"],
    )
    assert submitted.status_code == 200, submitted.text
    task_id = submitted.json()["task_id"]
    task = _wait(client, {}, task_id)
    assert task["status"] == "SUCCEEDED", task

    # 混合整合运行只用于「能不能被外人读到」，因此直接落一行已审核记录；
    # 整合本身的完整链路（模型调用、联合展示、元推论）由 test_mixed_methods.py
    # 与网页验收覆盖，这里不重复付一次模型成本。
    mixed_id = f"ar_mixed_{uuid.uuid4().hex[:10]}"
    with SessionLocal() as db:
        db.add(
            AnalysisRun(
                analysis_run_id=mixed_id,
                project_id=project_id,
                analysis_type="mixed_methods",
                method="mixed_methods_integration",
                output_json={"design_type": "convergent", "joint_display": [], "meta_inferences": []},
                review_status="ACCEPTED",
            )
        )
        db.commit()

    return {
        "user": owner,
        "project_id": project_id,
        "run_id": task["result_id"],
        "task_id": task_id,
        "mixed_id": mixed_id,
    }


def test_other_user_cannot_touch_runs_tasks_or_project(api_client, normal_user, owned_run) -> None:
    outsider = normal_user("outsider")
    client: TestClient = outsider["client"]
    project_id = owned_run["project_id"]
    run_id = owned_run["run_id"]
    mixed_id = owned_run["mixed_id"]
    task_id = owned_run["task_id"]
    headers = outsider["write_headers"]

    # 项目本身：读、列、改都是 404（不泄露项目是否存在）。
    assert client.get(f"/api/v1/projects/{project_id}").status_code == 404
    assert client.get(f"/api/v1/projects/{project_id}/statistics/runs").status_code == 403
    assert client.get(f"/api/v1/projects/{project_id}/mixed-methods").status_code == 404
    assert client.delete(f"/api/v1/projects/{project_id}", headers=headers).status_code == 404

    # 统计运行：详情 403，审核 / 复现 / 导出同样被拒，且不能改到别人的状态。
    assert client.get(f"/api/v1/statistics/runs/{run_id}").status_code == 403
    assert (
        client.post(
            f"/api/v1/statistics/runs/{run_id}/review",
            json={"decision": "REJECTED", "note": "越权"},
            headers=headers,
        ).status_code
        == 403
    )
    assert client.post(f"/api/v1/statistics/runs/{run_id}/verify", headers=headers).status_code == 403
    assert client.get(f"/api/v1/statistics/runs/{run_id}/export").status_code == 403

    # 混合整合：详情 403，审核与导出被拒（项目不属于他）。
    assert client.get(f"/api/v1/mixed-methods/{mixed_id}").status_code == 403
    assert (
        client.post(
            f"/api/v1/mixed-methods/{mixed_id}/review",
            json={"decision": "REJECTED", "note": "越权"},
            headers=headers,
        ).status_code
        == 404
    )
    assert client.get(f"/api/v1/mixed-methods/{mixed_id}/export").status_code == 404

    # 任务：轮询、取消、重试都看不到别人的任务。
    assert client.get(f"/api/v1/tasks/{task_id}").status_code == 404
    assert client.post(f"/api/v1/tasks/{task_id}/cancel", headers=headers).status_code == 404
    assert client.post(f"/api/v1/statistics/tasks/{task_id}/retry", headers=headers).status_code == 404

    # 越权尝试之后，原记录状态未被改动。
    with SessionLocal() as db:
        run = db.get(AnalysisRun, run_id)
        task_row = db.get(Task, task_id)
        mixed = db.get(AnalysisRun, mixed_id)
    assert run.review_status == "PENDING"
    assert mixed.review_status == "ACCEPTED"
    assert task_row.status == "SUCCEEDED"


def test_dev_header_cannot_override_a_real_session(api_client, normal_user, owned_run) -> None:
    """带会话时 `X-User-Id` 必须被忽略，否则「多写一个头就变别人」是提权洞。"""

    owner_id = str(owned_run["user"]["user_id"])
    outsider = normal_user("spoof")
    client: TestClient = outsider["client"]
    spoof = {**outsider["write_headers"], "X-User-Id": owner_id}

    me = client.get("/api/v1/auth/me", headers={"X-User-Id": owner_id})
    assert me.status_code == 200
    assert me.json()["user"]["user_id"] == outsider["user_id"], "会话身份不得被请求头覆盖"
    assert me.json()["user"]["is_dev_identity"] is False

    # 写请求同样按会话身份落库：新项目必须归冒用者自己，而不是被冒用者。
    created = client.post(
        "/api/v1/projects", json={"name": "冒用身份尝试"}, headers=spoof
    )
    assert created.status_code == 201, created.text
    with SessionLocal() as db:
        project = db.get(Project, created.json()["project_id"])
    assert project is not None and project.owner_user_id == outsider["user_id"]

    # 拿别人的 run_id 配上自己的会话 + 别人的 X-User-Id，仍然 403。
    assert (
        client.get(
            f"/api/v1/statistics/runs/{owned_run['run_id']}", headers={"X-User-Id": owner_id}
        ).status_code
        == 403
    )


# --------------------------------------------------------------------------- #
# 3) 正式部署：开发身份通道彻底关闭
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "env",
    ["production", "prod"],
)
def test_production_ignores_dev_identity_header(monkeypatch, env) -> None:
    monkeypatch.setattr(settings, "app_env", env)
    monkeypatch.setattr(settings, "auth_required", True)
    # 即便运维把开关留在 true，也不得打开通道——这一点是本用例的重点。
    monkeypatch.setattr(settings, "allow_dev_user_header", True)
    assert settings.dev_identity_enabled is False

    client = TestClient(app)
    spoof = {"X-User-Id": "dev-user", "X-User-ID": "dev-user"}
    assert client.get("/api/v1/projects", headers=spoof).status_code == 401
    assert client.get("/api/v1/auth/me", headers=spoof).status_code == 401
    assert (
        client.post(
            "/api/v1/projects", json={"name": "开发通道残留"}, headers=spoof
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/projects/prj_none/statistics/run",
            json={"dataset_version_id": "dv_x", "research_question": "x"},
            headers=spoof,
        ).status_code
        == 401
    )
    config = client.get("/api/v1/auth/config")
    assert config.status_code == 200
    assert config.json()["auth_required"] is True


def test_production_still_serves_real_sessions(api_client, normal_user, monkeypatch) -> None:
    """关掉开发通道不等于关掉服务：已登录会话在 production 下照常工作。"""

    user = normal_user("prod")
    client: TestClient = user["client"]
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_required", True)

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["user"]["is_dev_identity"] is False

    created = client.post(
        "/api/v1/projects",
        json={"name": "生产模式下的真实会话", "topic": "非遗传承"},
        headers=user["write_headers"],
    )
    assert created.status_code == 201, created.text

    # 同一时刻，没有会话的人即便伪造开发身份头也进不来。
    assert TestClient(app).get("/api/v1/projects").status_code == 401


def test_dev_identity_works_only_in_local_environment(monkeypatch) -> None:
    """本地开发仍可用 `X-User-Id`，但记录里必须标成开发身份。

    这条不是为了「保留后门」，而是把边界写清楚：通道只在非生产环境存在，且
    `/auth/me` 会自报 `is_dev_identity: true`，验收截图无法把它当成真实登录。
    """

    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "auth_required", False)
    monkeypatch.setattr(settings, "allow_dev_user_header", True)
    assert settings.dev_identity_enabled is True

    client = TestClient(app)
    me = client.get("/api/v1/auth/me", headers={"X-User-Id": "dev-user"})
    assert me.status_code == 200, me.text
    assert me.json()["user"]["user_id"] == "dev-user"
    assert me.json()["user"]["is_dev_identity"] is True

    with SessionLocal() as db:
        assert db.get(User, "dev-user") is not None
