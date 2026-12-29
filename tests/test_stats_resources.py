"""统计执行器的资源边界：路径白名单、跨进程并发、BLAS 线程、内存实测、超时清理。

这些用例不验证统计量，只验证「不会把机器拖垮、不会被前端借道读任意文件」。
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from app.core.config import PROJECT_ROOT, settings
from app.modules.statistics import runner
from app.modules.statistics.resources import (
    CrossProcessLock,
    PathNotAllowed,
    process_memory_mb,
    resolve_data_path,
    restricted_temp_dir,
    worker_env,
)
from app.modules.statistics.runner import StatisticsError, execute

DATA = PROJECT_ROOT / "verification" / "phase5" / "data" / "likert.csv"


# ---------------------------------------------------------------- 路径权限


@pytest.mark.parametrize(
    "raw",
    [
        "C:/Windows/win.ini",
        "app/core/config.py",
        "../../etc/passwd",
        "",
    ],
)
def test_data_path_outside_whitelist_is_rejected(raw: str) -> None:
    with pytest.raises(PathNotAllowed):
        resolve_data_path(raw)


def test_execute_rejects_foreign_path_with_403() -> None:
    with pytest.raises(StatisticsError) as excinfo:
        execute("descriptive", {"variables": ["q1"]}, data_path="app/core/config.py")
    assert excinfo.value.code == "DATA_PATH_FORBIDDEN"
    assert excinfo.value.status_code == 403


def test_dataset_under_allowed_root_is_accepted() -> None:
    resolved = resolve_data_path(str(DATA))
    assert resolved.is_file()
    assert resolved.name == "likert.csv"


def test_temp_dir_is_private_and_under_storage() -> None:
    directory = restricted_temp_dir()
    try:
        assert settings.storage_path in directory.parents
        if os.name != "nt":
            assert directory.stat().st_mode & 0o077 == 0
    finally:
        for item in directory.glob("*"):
            item.unlink()
        directory.rmdir()


# ---------------------------------------------------------------- 并发


def test_cross_process_lock_blocks_second_holder() -> None:
    holder = CrossProcessLock("pytest-slot", timeout=5)
    holder.acquire()
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            CrossProcessLock("pytest-slot", timeout=1).acquire()
        assert time.monotonic() - started >= 0.9
    finally:
        holder.release()
    # 释放后必须能立刻再拿到，否则说明锁文件没清干净。
    with CrossProcessLock("pytest-slot", timeout=2):
        pass


def test_lock_is_visible_across_real_processes(tmp_path: Path) -> None:
    """另一个进程（不是线程）也必须被挡在闸门外。"""

    holder = CrossProcessLock("pytest-multiprocess", timeout=5)
    holder.acquire()
    script = textwrap.dedent(
        """
        import sys
        from app.modules.statistics.resources import CrossProcessLock
        try:
            CrossProcessLock("pytest-multiprocess", timeout=1).acquire()
        except TimeoutError:
            print("blocked")
            sys.exit(0)
        print("acquired")
        sys.exit(3)
        """
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "blocked" in result.stdout
    finally:
        holder.release()


def test_stale_lock_is_reclaimed() -> None:
    lock = CrossProcessLock("pytest-stale", timeout=1, stale_after=0.5)
    lock.acquire()
    lock.release()
    # 模拟上一次进程被杀留下的锁文件
    lock.path.parent.mkdir(parents=True, exist_ok=True)
    lock.path.write_text("999999 0.000", encoding="ascii")
    old = time.time() - 10
    os.utime(lock.path, (old, old))
    with CrossProcessLock("pytest-stale", timeout=2, stale_after=0.5):
        pass


# ---------------------------------------------------------------- 线程与内存


def test_worker_env_pins_blas_threads() -> None:
    env = worker_env()
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        assert env[key] == "1", f"{key} 必须锁为 1，否则 2 核机器上会互相抢 CPU"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_worker_reports_real_peak_rss() -> None:
    output = execute("descriptive", {"variables": ["q1"]}, data_path=str(DATA))
    peak = output["peak_rss_mb"]
    assert isinstance(peak, float) and peak > 0
    # scipy/statsmodels 一整套导入就要几十 MB，读成个位数说明读到的是别的进程。
    assert peak > 40, f"峰值内存 {peak} MB 不合理，疑似测错了进程"
    assert output["memory_limit_mb"] == int(settings.stats_max_memory_mb)
    assert "parent_sampled_rss_mb" in output


def test_memory_limit_aborts_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "stats_max_memory_mb", 40, raising=False)
    with pytest.raises(StatisticsError) as excinfo:
        execute("efa", {"items": ["q1", "q2", "q3", "q4", "q5"], "rotation": "varimax"}, data_path=str(DATA))
    assert excinfo.value.code == "STATS_MEMORY_LIMIT"
    assert excinfo.value.status_code == 507


def test_process_memory_of_current_process_is_readable() -> None:
    value = process_memory_mb(os.getpid(), peak=True)
    assert value is not None and value > 0


# ---------------------------------------------------------------- 超时清理


def test_timeout_kills_worker_and_cleans_temp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    slow = tmp_path / "slow_worker.py"
    slow.write_text("import sys, time\nsys.stdin.buffer.read()\ntime.sleep(120)\n", encoding="utf-8")
    monkeypatch.setattr(runner, "WORKER_PATH", slow)
    monkeypatch.setattr(settings, "stats_timeout_seconds", 2, raising=False)

    before = set((settings.storage_path / "tmp" / "stats").glob("wenye-stats-*")) if (settings.storage_path / "tmp" / "stats").exists() else set()
    started = time.monotonic()
    with pytest.raises(StatisticsError) as excinfo:
        execute("descriptive", {"variables": ["q1"]}, data_path=str(DATA))
    elapsed = time.monotonic() - started
    assert excinfo.value.code == "STATS_TIMEOUT"
    assert excinfo.value.status_code == 504
    assert elapsed < 30, f"超时后没有及时返回（{elapsed:.1f}s）"

    after = set((settings.storage_path / "tmp" / "stats").glob("wenye-stats-*"))
    assert after <= before, "超时后必须回收临时目录"
    # 超时也不能把跨进程锁留在磁盘上，否则后续任务要等到 stale 才恢复。
    assert not (settings.storage_path / "tmp" / "locks" / "statistics.lock").exists()


def test_successful_run_leaves_no_temp_dirs() -> None:
    base = settings.storage_path / "tmp" / "stats"
    before = set(base.glob("wenye-stats-*")) if base.exists() else set()
    execute("descriptive", {"variables": ["q1"]}, data_path=str(DATA))
    after = set(base.glob("wenye-stats-*"))
    assert after <= before, "正常结束后不得残留临时目录"
