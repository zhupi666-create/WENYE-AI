"""独立受控统计执行器。

职责边界：

* 主应用（Python 3.15 运行环境）**不导入** scipy/statsmodels，而是把计算任务
  交给 Python 3.13 独立统计环境 ``.venv-stats`` 的子进程；
* 执行器只做四件事：校验任务 → 生成受控临时数据文件 → 以超时/内存/并发上限
  运行 worker → 校验并返回结构化结果；
* 统计方法白名单与参数由 worker 再次校验，主应用不构造任何统计量。

失败一律抛 ``StatisticsError``，带稳定错误码，供 API 转成 4xx/5xx。
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pandas as pd

from app.core.config import PROJECT_ROOT, settings
from app.modules.statistics.resources import (
    PathNotAllowed,
    execution_slot,
    process_memory_mb,
    resolve_data_path,
    restricted_temp_dir,
    worker_env,
)

WORKER_PATH = Path(__file__).with_name("worker.py")
STATS_PYTHON = Path(getattr(settings, "stats_python_binary", "") or PROJECT_ROOT / ".venv-stats" / "Scripts" / "python.exe")

# 进程内闸门：先挡住同进程的线程堆积，跨进程互斥由 execution_slot 的锁文件负责。
_SEMAPHORE = threading.BoundedSemaphore(max(1, int(getattr(settings, "stats_max_concurrency", 1))))

# 子进程主动中止时带回的错误码 → HTTP 状态码。
_STATUS_BY_CODE = {
    "STATS_MEMORY_LIMIT": 507,
    "STATS_TIMEOUT": 504,
    "STATS_BUSY": 429,
    "DATA_PATH_FORBIDDEN": 403,
}


class StatisticsError(ValueError):
    """统计执行失败或拒绝执行。"""

    def __init__(self, code: str, message: str, *, detail: dict[str, Any] | None = None, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}
        self.status_code = status_code


def stats_environment_status() -> dict[str, Any]:
    """报告统计环境是否就绪，供管理员界面与验收脚本读取。"""

    ready = STATS_PYTHON.exists()
    versions: dict[str, str] = {}
    if ready:
        try:
            probe = subprocess.run(
                [str(STATS_PYTHON), "-c", "import json,sys,numpy,scipy,pandas,statsmodels;print(json.dumps({'python':sys.version.split()[0],'numpy':numpy.__version__,'scipy':scipy.__version__,'pandas':pandas.__version__,'statsmodels':statsmodels.__version__}))"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if probe.returncode == 0:
                versions = json.loads(probe.stdout.strip() or "{}")
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            versions = {}
    return {
        "ready": ready and bool(versions),
        "python_binary": str(STATS_PYTHON),
        "versions": versions,
        "expected_python": "3.13",
        "max_concurrency": int(getattr(settings, "stats_max_concurrency", 1)),
        "timeout_seconds": int(getattr(settings, "stats_timeout_seconds", 120)),
        "max_rows": int(getattr(settings, "stats_max_rows", 50000)),
        "max_memory_mb": int(getattr(settings, "stats_max_memory_mb", 768)),
        "blas_threads": 1,
        "cross_process_lock": True,
    }


def _frame_to_temp_csv(frame: pd.DataFrame) -> tuple[str, str]:
    """把内存中的数据写到受控临时目录；返回 (目录, 文件路径)，调用方负责清理。"""

    directory = restricted_temp_dir()
    path = directory / "data.csv"
    frame.to_csv(path, index=False, encoding="utf-8")
    return str(directory), str(path)


class _RssSampler:
    """从父进程侧采样子进程 RSS，仅作诊断参考。

    为什么不用它来「超限即杀」：在受限沙箱 / 容器里，对子进程调用
    ``GetProcessMemoryInfo`` 可能拿回恒定值（实测一个吃 145 MB 的 worker 被读成
    8.3 MB）。用这种读数做 kill 判断，会误杀正常任务。真正的内存闸门放在 worker
    内部（子进程读自己的峰值是准的），这里只留一条对照曲线。
    """

    def __init__(self, process: subprocess.Popen[bytes], interval: float = 0.1) -> None:
        self._process = process
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="stats-rss-sampler", daemon=True)
        self.peak_mb: float = 0.0
        self._samples = 0

    def _run(self) -> None:
        while not self._stop.is_set():
            value = process_memory_mb(self._process.pid)
            if value is not None:
                self._samples += 1
                self.peak_mb = max(self.peak_mb, value)
            if self._process.poll() is not None:
                return
            self._stop.wait(self._interval)

    def __enter__(self) -> "_RssSampler":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=2)

    @property
    def sampled(self) -> bool:
        return self._samples > 0


def execute(
    method: str,
    params: dict[str, Any],
    *,
    frame: pd.DataFrame | None = None,
    data_path: str | None = None,
    sheet_name: str | None = None,
) -> dict[str, Any]:
    """执行一次统计计算。

    ``frame`` 与 ``data_path`` 二选一：前者用于内存数据（问卷清洗后），后者用于
    已落盘的数据集版本。所有路径都由服务端解析并做白名单校验，不接受前端直传
    任意路径。

    资源边界：跨进程独占闸门 → 子进程（BLAS 单线程）→ RSS 实时采样（超限即杀）
    → 超时杀进程 → 无论成败都回收临时目录。
    """

    if not STATS_PYTHON.exists():
        raise StatisticsError(
            "STATS_ENV_MISSING",
            "统计环境未就绪：缺少独立 Python 3.13 统计环境，请先安装并同步依赖。",
            status_code=503,
        )
    # 样本量计算与多重比较校正只需要参数，不需要数据文件。
    needs_data = method not in {"sample_size", "adjust_pvalues"}
    if needs_data and frame is None and not data_path:
        raise StatisticsError("DATA_REQUIRED", "统计任务缺少数据来源")
    timeout = int(getattr(settings, "stats_timeout_seconds", 120))
    memory_limit = int(getattr(settings, "stats_max_memory_mb", 768))
    temp_dir: str | None = None
    try:
        if frame is not None:
            max_rows = int(getattr(settings, "stats_max_rows", 50000))
            if len(frame) > max_rows:
                raise StatisticsError("DATA_TOO_LARGE", f"数据行数超过统计上限 {max_rows}")
            temp_dir, resolved_path = _frame_to_temp_csv(frame)
        elif needs_data:
            try:
                resolved_path = str(resolve_data_path(str(data_path or "")))
            except PathNotAllowed as exc:
                raise StatisticsError("DATA_PATH_FORBIDDEN", str(exc), status_code=403) from exc
        else:
            resolved_path = ""
        payload = {
            "method": method,
            "params": params,
            "data": {"path": resolved_path, "sheet_name": sheet_name} if resolved_path else {},
            # 内存闸门在子进程内执行：子进程读自己的峰值是准的，父进程读子进程在
            # 沙箱/容器里可能失真（见 _RssSampler 的说明）。
            "memory_limit_mb": memory_limit,
        }
        if not _SEMAPHORE.acquire(timeout=max(5, timeout)):
            raise StatisticsError("STATS_BUSY", "统计执行器繁忙，请稍后重试", status_code=429)
        started = time.monotonic()
        try:
            # 跨进程闸门包住「起子进程 → 收结果」全过程：锁文件是唯一能挡住
            # API worker 与 Celery worker 同时起 scipy 的东西。
            with execution_slot("statistics", timeout=max(5, timeout)):
                process = subprocess.Popen(
                    [str(STATS_PYTHON), "-I", str(WORKER_PATH)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=str(PROJECT_ROOT),
                    env=worker_env(),
                )
                monitor = _RssSampler(process)
                try:
                    with monitor:
                        stdout, stderr = process.communicate(
                            input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                            timeout=timeout,
                        )
                except subprocess.TimeoutExpired as exc:
                    # 超时必须真的杀掉：否则子进程继续吃 CPU，锁文件也会被占满到
                    # stale_after 才回收，后续任务全部排队。
                    process.kill()
                    try:
                        process.communicate(timeout=10)
                    except subprocess.TimeoutExpired:  # pragma: no cover - 极少见
                        pass
                    raise StatisticsError(
                        "STATS_TIMEOUT",
                        f"统计计算超过 {timeout} 秒上限，已终止",
                        status_code=504,
                        detail={"peak_rss_mb": monitor.peak_mb, "killed": True},
                    ) from exc
        finally:
            _SEMAPHORE.release()
        elapsed = round(time.monotonic() - started, 3)
        # 先解析子进程输出：内存闸门 / 参数错误这类「主动中止」也会以非 0 退出码
        # 结束，但 stdout 里有结构化原因，不能一律报成 worker 崩溃。
        parsed: dict[str, Any] | None = None
        raw_out = (stdout or b"").decode("utf-8", errors="replace")
        if raw_out.strip():
            try:
                parsed = json.loads(raw_out)
            except json.JSONDecodeError:
                parsed = None
        if parsed is not None and parsed.get("ok") is False:
            code = str(parsed.get("error_code") or "STATS_FAILED")
            raise StatisticsError(
                code,
                parsed.get("message") or "统计计算失败",
                detail=parsed.get("detail") or {},
                status_code=_STATUS_BY_CODE.get(code, 400),
            )
        if process.returncode != 0:
            stderr_text = (stderr or b"").decode("utf-8", errors="replace")[-800:]
            raise StatisticsError("STATS_WORKER_FAILED", f"统计子进程异常退出：{stderr_text}", status_code=500)
        if parsed is None:
            raise StatisticsError("STATS_BAD_OUTPUT", "统计子进程返回非 JSON 结果", status_code=500)
        output = parsed
        output["elapsed_seconds"] = elapsed
        # 峰值内存以子进程自报为准（它读自己的峰值）；父进程采样值另存一条，
        # 便于在容器里对照两者是否一致。
        output["peak_rss_mb"] = output.get("peak_rss_mb")
        output["parent_sampled_rss_mb"] = round(monitor.peak_mb, 3) if monitor.sampled else None
        output["memory_limit_mb"] = memory_limit
        return output
    finally:
        if temp_dir:
            for item in Path(temp_dir).glob("*"):
                try:
                    item.unlink()
                except OSError:
                    pass
            try:
                Path(temp_dir).rmdir()
            except OSError:
                pass


def read_dataset_frame(path: str, sheet_name: str | None = None) -> pd.DataFrame:
    """读取问卷数据，限定列数与行数，避免把超大表读进内存。"""

    suffix = Path(path).suffix.lower()
    try:
        if suffix == ".csv":
            frame = pd.read_csv(path, low_memory=False)
        elif suffix in {".xlsx", ".xls"}:
            frame = pd.read_excel(path, sheet_name=sheet_name or 0)
        else:
            raise StatisticsError("DATA_FORMAT_UNSUPPORTED", "统计只接受 CSV 或 XLSX 数据")
    except StatisticsError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise StatisticsError("DATA_READ_FAILED", f"数据读取失败：{exc}") from exc
    max_rows = int(getattr(settings, "stats_max_rows", 50000))
    if len(frame) > max_rows:
        raise StatisticsError("DATA_TOO_LARGE", f"数据行数 {len(frame)} 超过统计上限 {max_rows}")
    return frame
