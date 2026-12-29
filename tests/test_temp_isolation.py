"""阶段六A：测试隔离与临时目录清理。

要点：

* 每轮测试的库、存储、临时目录都在 ``.pytest_tmp/run-<时间>-<pid>`` 下，
  不写开发库；
* 清理只删历史轮次、跳过当前轮，并按条目预算分批删，不调高沙箱阈值换通过；
* 保留轮数可由 ``WENYE_TEST_KEEP_RUNS`` 调整。
"""

from __future__ import annotations

import os
from pathlib import Path

import tests.conftest as conftest


def test_current_run_paths_are_isolated() -> None:
    run_root = conftest._RUN_ROOT.resolve()
    assert conftest._TEST_STORAGE_DIR.resolve().is_relative_to(run_root)
    assert conftest._TEST_DATA_DIR.resolve().is_relative_to(run_root)
    assert Path(os.environ["STORAGE_ROOT"]).resolve() == conftest._TEST_STORAGE_DIR.resolve()
    assert str(conftest._TEST_DB_FILE.as_posix()) in Path(os.environ["DATABASE_URL"].replace("sqlite:///", "")).as_posix()
    assert ".pytest_tmp" in os.environ["STORAGE_ROOT"]


def test_application_uses_the_isolated_storage() -> None:
    from app.core.config import settings

    assert Path(settings.storage_path).resolve().is_relative_to(conftest._RUN_ROOT.resolve())


def test_prune_never_touches_current_run() -> None:
    removed = conftest._prune_old_runs(keep=0, max_entries=0)
    assert removed == []
    assert conftest._RUN_ROOT.exists()


def test_prune_keeps_requested_number_of_recent_runs(tmp_path) -> None:
    fake = []
    for index in range(6):
        directory = tmp_path / f"run-1999010{index}-1"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "payload.txt").write_text("x", encoding="utf-8")
        fake.append(directory)
    conftest._prune_old_runs(keep=2, max_entries=1000, root=tmp_path)
    remaining = [item for item in fake if item.exists()]
    assert len(remaining) == 2, f"应保留最近 2 轮，实际 {[item.name for item in remaining]}"
    assert conftest._RUN_ROOT.exists()


def test_bounded_removal_respects_budget(tmp_path) -> None:
    directory = tmp_path / "run-budget-test-1"
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(8):
        (directory / f"f{index}.txt").write_text("x", encoding="utf-8")
    remaining, cleared = conftest._remove_tree_bounded(directory, budget=3)
    assert remaining == 0
    assert cleared is False
    assert directory.exists(), "预算用尽时目录应保留，留给下一次启动继续删"
    assert len(list(directory.iterdir())) == 5
    remaining, cleared = conftest._remove_tree_bounded(directory, budget=100)
    assert cleared is True
    assert not directory.exists()
