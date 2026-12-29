"""pytest 全局配置：临时目录兜底 + 测试数据隔离。

本文件承担两件事，彼此独立。

**一、临时目录兜底（阶段二修复）**

本机 `%TEMP%\\pytest-of-<user>` 虽然存在，但其 ACL 拒绝当前进程 `os.scandir`
与写入（WinError 5），pytest 初始化 basetemp 时即抛 PermissionError，导致使用
`tmp_path` 的用例在 fixture 解析阶段 error。这里把默认 basetemp 落到项目内
`.pytest_tmp/` 下，不改动任何测试用例，也不跳过任何测试。

**二、测试数据隔离（本轮修复）**

在导入 `app` 之前改写环境变量，使测试进程连独立 SQLite 库、写独立存储目录，
不再把夹具数据灌进开发库 `storage/fieldwork.db`（此前 803 个用户里 800+ 是
测试账号、1655 个项目大部分是 `prj_*` 夹具）。

四条约束：

1. **必须在 `app` 导入前生效**。pydantic-settings 的优先级是「真实环境变量 >
   .env 文件」，因此在 conftest 模块导入期写 `os.environ` 就能覆盖
   `../.env` 里的 `DATABASE_URL`。pytest 先导入 conftest、
   后收集测试模块，测试模块里的 `from app.main import app` 才触发配置读取。
2. **每轮用全新目录，全程不做删除**。既不依赖上一轮的残留，也不调用
   `shutil.rmtree`。本机沙箱对「单次删除超过 50 个条目」有硬拦截，pytest 自己
   清理 basetemp 时会因此 `SystemExit`，所以这里刻意让 basetemp 指向一个
   尚不存在的唯一目录，pytest 只 `mkdir` 不 `rm`。
3. **关闭静默回退**。`DB_FALLBACK_TO_SQLITE=false`：即使有人把测试指向真实库
   且连不上，也要立刻报错，而不是悄悄落回开发库。
4. **钉住影响行为的开关**。`EXTERNAL_CALLS_ENABLED=false`——开发环境 `.env`
   里可能为试真实模型而打开它，若不在测试里固定，
   `test_execute_blocked_when_external_calls_disabled` 这类用例就不再自证。
   用例需要开启时自行 monkeypatch。

如需在 CI 或容器内换库，设 `WENYE_TEST_DATABASE_URL` 覆盖默认值即可。
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_PYTEST_ROOT = _PROJECT_ROOT / ".pytest_tmp"

# 每轮唯一运行标识：同一进程内多处引用同一个值。
_RUN_ID = f"{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}"
_RUN_ROOT = _PYTEST_ROOT / f"run-{_RUN_ID}"
_TEST_STORAGE_DIR = _RUN_ROOT / "storage"
_TEST_DATA_DIR = _RUN_ROOT / "data"
_BASETEMP = _RUN_ROOT / "tmp"

# 注意：`app/core/database.py::_sqlite_engine()` 是用 `settings.storage_path`
# 拼 `fieldwork.db` 的，并不解析 `DATABASE_URL` 里的路径。因此两个变量必须指向
# 同一处，否则「报告里写的库」和「实际写的库」会不一致。
_TEST_DB_FILE = _TEST_STORAGE_DIR / "fieldwork.db"


def _remove_tree_bounded(root: Path, budget: int, depth: int = 0) -> tuple[int, bool]:
    """按条目数预算递归删除一棵目录树，返回（剩余预算, 是否已删净）。

    为什么不用 ``shutil.rmtree``：本机沙箱对「单条命令内累计删除大量条目」有硬
    拦截，rmtree 会被拦成 ``SystemExit``，把一次正常的测试跑变成一堆看不懂的
    teardown 错误。这里逐条删除、到达预算就停，下一轮启动接着删——既完成清理，
    也不触碰沙箱的安全边界（不靠调高阈值换通过）。

    两个容易踩的细节：

    * ``os.scandir`` 必须用上下文管理器。Windows 上未关闭的迭代器持有目录句柄，
      随后的 ``os.rmdir`` 必然失败，空目录会一直留在那里，下一轮再扫一次；
    * 递归删除子目录后再删自己，否则父目录永远「非空」。
    """

    if depth > 12:
        return budget, False
    try:
        with os.scandir(root) as iterator:
            entries = list(iterator)
    except OSError:
        return budget, False
    cleared = True
    for entry in entries:
        if budget <= 0:
            return budget, False
        budget -= 1
        if entry.is_dir(follow_symlinks=False):
            budget, child_cleared = _remove_tree_bounded(Path(entry.path), budget, depth + 1)
            cleared = cleared and child_cleared
            continue
        try:
            os.unlink(entry.path)
        except OSError:
            cleared = False
    if cleared and budget > 0:
        try:
            os.rmdir(root)
            return budget, True
        except OSError:
            return budget, False
    return budget, False


def _prune_old_runs(keep: int | None = None, max_entries: int = 25, root: Path | None = None) -> list[str]:
    """清理历史测试运行目录，保留最近若干轮。

    约束：只动 ``.pytest_tmp`` 下的 ``run-*`` 与早期版本遗留的 ``test_*`` 目录，
    永远跳过当前运行目录；单轮最多处理 ``max_entries`` 个条目，没删完的留到下次
    启动继续，不做「一次性清空」。

    默认预算刻意压得很低（25 个条目）：本机沙箱按「单条命令累计删除数」计数，
    一次清几百个文件会被硬拦截。需要彻底清理时用
    ``scripts/prune_test_runs.py``（显式维护动作），而不是让每次跑测试都冒险。
    """

    keep = keep if keep is not None else int(os.environ.get("WENYE_TEST_KEEP_RUNS", "5") or 5)
    base = root or _PYTEST_ROOT
    if not base.exists():
        return []
    current = _RUN_ROOT.resolve()
    candidates = [
        item
        for item in base.iterdir()
        if item.is_dir() and item.resolve() != current and (item.name.startswith("run-") or item.name.startswith("test_"))
    ]
    runs = sorted((item for item in candidates if item.name.startswith("run-")), key=lambda item: item.name)
    legacy = [item for item in candidates if item.name.startswith("test_")]
    stale_runs = runs[: max(0, len(runs) - keep)] if len(runs) > keep else []
    removed: list[str] = []
    budget = max_entries
    for directory in sorted(stale_runs + legacy, key=lambda item: item.name):
        if budget <= 0:
            break
        budget, cleared = _remove_tree_bounded(directory, budget)
        if cleared:
            removed.append(directory.name)
    return removed


def _prepare_isolation() -> None:
    """建好本轮独立目录，并把环境变量指向它们。不做任何删除。"""

    for directory in (_TEST_STORAGE_DIR, _TEST_DATA_DIR):
        directory.mkdir(parents=True, exist_ok=True)

    override = os.environ.get("WENYE_TEST_DATABASE_URL", "").strip()
    os.environ["DATABASE_URL"] = override or f"sqlite:///{_TEST_DB_FILE.as_posix()}"
    os.environ["DB_FALLBACK_TO_SQLITE"] = "false"
    os.environ["STORAGE_ROOT"] = _TEST_STORAGE_DIR.as_posix()
    os.environ["DATA_DIR"] = _TEST_DATA_DIR.as_posix()
    os.environ["EXTERNAL_CALLS_ENABLED"] = "false"
    # Skill 自动同步会改动注册表状态，交给各用例显式驱动。
    os.environ["SKILLS_AUTO_SYNC_ON_STARTUP"] = "false"
    # 开发机的 .env 现在填了真实腾讯云密钥。测试必须显式关掉真实识别，
    # 否则一条走漏的用例就会真的把音频发出去、并产生费用。需要真实适配器的
    # 用例自己在 monkeypatch 里打开。
    os.environ["ASR_ENABLED"] = "false"
    os.environ["ASR_PROVIDER"] = "mock"
    os.environ["TENCENT_SECRET_ID"] = ""
    os.environ["TENCENT_SECRET_KEY"] = ""
    os.environ["ASR_PUBLIC_BASE_URL"] = ""


# 模块导入期即生效：早于任何测试模块的 `from app... import`。
# 清理默认关闭：沙箱按回合累计删除数做硬拦截，自动清理会把一次正常的测试跑
# 变成 SystemExit。需要清理时显式设置 WENYE_TEST_PRUNE=1 或运行维护脚本。
_PRUNE_ENABLED = os.environ.get("WENYE_TEST_PRUNE", "").strip().lower() in {"1", "true", "yes"}
_PRUNED_RUNS = _prune_old_runs() if _PRUNE_ENABLED else []
_prepare_isolation()


def pytest_configure(config: pytest.Config) -> None:
    if getattr(config.option, "basetemp", None):
        return
    _BASETEMP.mkdir(parents=True, exist_ok=True)
    config.option.basetemp = str(_BASETEMP)


@pytest.fixture(scope="session", autouse=True)
def _ensure_schema() -> None:
    """建表一次，让每个测试文件都能独立运行。

    此前 `test_design_studio.py` 等文件不调 `init_db()`，只能依赖「别的文件先跑过」
    才有表——单独跑就是 `no such table: users`。这里统一建表，消除文件间的顺序依赖。
    """

    from app.core.database import init_db

    init_db()


@pytest.fixture(scope="session", autouse=True)
def _preserve_skill_status():
    """整轮测试结束后，把 Skill 启用状态精确还原到测试开始前的样子。

    此前用例把状态「还原」成固定的 ``registered``，而管理员手工启用的版本并不是
    测试创建的资产：一轮测试跑完，用户自己启用的四个设计 Skill 全部退回
    registered。这里改为快照比对 + 逐条赋值（不走 ``set_status``，因为它会连带
    停用同门类的其他版本），只把被测试改动过的记录改回去。
    """

    from app.core.database import SessionLocal
    from app.skills.registry import restore_status_snapshot, status_snapshot

    with SessionLocal() as db:
        snapshot = status_snapshot(db)

    yield snapshot

    with SessionLocal() as db:
        changed = restore_status_snapshot(db, snapshot)
    if changed:
        print(f"\n[skill-status] 已还原 {len(changed)} 条 Skill 版本状态到测试前的取值")


@pytest.fixture()
def skill_state():
    """临时启用 Skill 的夹具：用例结束自动按快照还原，不覆盖管理员已有设置。"""

    from sqlalchemy import select

    from app.core.database import SessionLocal
    from app.core.db_models import SkillVersion
    from app.skills.registry import (
        restore_status_snapshot,
        set_status,
        status_snapshot,
        sync_registry,
    )

    with SessionLocal() as db:
        sync_registry(db)
        snapshot = status_snapshot(db)

    class _State:
        def __init__(self) -> None:
            self.snapshot = snapshot
            self.enabled: list[str] = []

        def enable(self, skill_id: str, version: str) -> str:
            with SessionLocal() as db:
                record = db.scalar(
                    select(SkillVersion).where(
                        SkillVersion.skill_id == skill_id, SkillVersion.version == version
                    )
                )
                if record is None:
                    raise AssertionError(f"未登记 {skill_id}@{version}，请确认 skill_definitions 已同步")
                if record.status != "enabled":
                    set_status(db, record.skill_version_id, "enabled", reviewer="pytest", note="测试临时启用")
                self.enabled.append(record.skill_version_id)
                return record.skill_version_id

    state = _State()
    yield state
    with SessionLocal() as db:
        restore_status_snapshot(db, snapshot)


def pytest_report_header(config: pytest.Config) -> list[str]:
    """把实际使用的库与目录打印在报告头部，隔离是否生效一眼可核。"""

    return [
        f"wenye test isolation: run={_RUN_ID}",
        f"wenye test isolation: db={os.environ.get('DATABASE_URL', '')}",
        f"wenye test isolation: storage={os.environ.get('STORAGE_ROOT', '')}",
        f"wenye test isolation: 历史运行目录清理={'已执行' if _PRUNE_ENABLED else '关闭（WENYE_TEST_PRUNE=1 可开启）'}，本轮清理 {len(_PRUNED_RUNS)} 个",
    ]


# ---------------------------------------------------------------------------
# 阶段三：多媒体与转写的共享夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def media_env(monkeypatch, tmp_path) -> dict[str, str]:
    """打开媒体上传，把配额压到可测的量级，并提供 FFmpeg 替身脚本。

    真实 FFmpeg 不一定装在开发机上，这里注册可执行脚本替身：既能验证命令拼装
    与超时，也不必为了让用例跑起来去装一个系统包。
    """

    from app.core.config import settings
    from tests.media_fixtures import write_fake_tools

    monkeypatch.setattr(settings, "media_upload_enabled", True, raising=False)
    monkeypatch.setattr(settings, "media_upload_max_size_mb", 5, raising=False)
    monkeypatch.setattr(settings, "media_document_max_size_mb", 5, raising=False)
    monkeypatch.setattr(settings, "media_project_quota_mb", 20, raising=False)
    monkeypatch.setattr(settings, "media_storage_quota_mb", 200, raising=False)
    monkeypatch.setattr(settings, "media_concurrent_tasks", 5, raising=False)
    # 识别任务与「转码」分属两个闸门：等待供应商不吃 CPU。测试里放宽这一档，
    # 免得前一个用例留下的「等结果」作业把后一个用例挡在 429 上——那不是被测
    # 行为，而是共享测试库的时序噪声。
    monkeypatch.setattr(settings, "asr_concurrent_tasks", 20, raising=False)
    monkeypatch.setattr(settings, "media_max_duration_seconds", 600, raising=False)
    monkeypatch.setattr(settings, "asr_auto_poll_enabled", False, raising=False)
    monkeypatch.setattr(settings, "asr_provider", "mock", raising=False)
    monkeypatch.setattr(settings, "tencent_asr_monthly_minute_cap", 120, raising=False)
    monkeypatch.setattr(settings, "asr_media_token_secret", "test-media-token-secret", raising=False)
    monkeypatch.setattr(settings, "asr_signed_url_ttl_seconds", 900, raising=False)
    probe, encode = write_fake_tools(tmp_path / "fake-tools")
    return {
        "ffprobe": str(probe),
        "ffmpeg": str(encode),
        "tmp": str(tmp_path),
    }


@pytest.fixture()
def api_client():
    from fastapi.testclient import TestClient

    from app.main import app

    return TestClient(app)


@pytest.fixture()
def media_studio(api_client) -> dict[str, object]:
    """独立用户 + 独立项目，避免用例之间互相看到对方的资料。"""

    from uuid import uuid4

    suffix = uuid4().hex[:8]
    owner = {"X-User-Id": f"user_media_{suffix}"}
    created = api_client.post(
        "/api/v1/projects",
        json={"name": "多媒体资料测试", "topic": "非遗传承"},
        headers=owner,
    )
    assert created.status_code == 201, created.text
    return {"owner": owner, "project_id": created.json()["project_id"], "suffix": suffix}


@pytest.fixture()
def other_user(api_client) -> dict[str, str]:
    from uuid import uuid4

    suffix = uuid4().hex[:8]
    headers = {"X-User-Id": f"user_outsider_{suffix}"}
    # 建一个自己的项目，确保这个用户确实存在且可登录。
    api_client.post("/api/v1/projects", json={"name": "旁观者项目"}, headers=headers)
    return headers


@pytest.fixture()
def mock_asr():
    """把 ASR 适配器换成模拟实现，用例结束恢复真实工厂。

    模拟实现保留「先 processing 再 success」的推进，轮询与超时路径才能被走到。
    """

    from app.integrations.asr import MockAsrProvider, set_provider_override

    provider = MockAsrProvider()
    set_provider_override(provider)

    class _Handle:
        def __init__(self) -> None:
            self.provider = provider

        def replace(self, candidate) -> None:
            self.provider = candidate
            set_provider_override(candidate)

        def script(self, *, pending_polls: int = 1, fail_with: str | None = None, never_finish: bool = False):
            replacement = MockAsrProvider(
                pending_polls=pending_polls, fail_with=fail_with, never_finish=never_finish
            )
            self.replace(replacement)
            return replacement

    yield _Handle()
    set_provider_override(None)
