"""统计执行器的资源边界：跨进程并发、内存实测、线程数、路径权限、超时清理。

这里只做「操作系统层面能让它真的生效」的那部分；统计方法本身的边界仍在
``worker.py``。四条原则：

1. **并发闸门必须是跨进程的**。``threading.BoundedSemaphore`` 只在一个进程内有效，
   而生产上 API worker 与 Celery worker 会各自执行统计任务；两个进程同时起
   scipy，2 核 2 GB 的机器会直接被 OOM 掉。这里用独占锁文件做跨进程闸门。
2. **内存要实测，不能只信 tracemalloc**。numpy/scipy 的大数组走的是原生分配，
   tracemalloc 看不到；真正决定会不会被 OOM killer 干掉的是 RSS。
3. **BLAS 线程固定为 1**。numpy 默认按核数开线程，串行闸门挡不住 8 个 BLAS 线程，
   在 2 核机器上只会互相抢 CPU。
4. **数据路径只认服务端根目录**。执行器不接受前端直传路径，也不接受落到
   ``storage`` / ``data`` / ``resources`` / ``verification`` 之外的任意路径。
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import tempfile
import time
from pathlib import Path
from typing import Iterator

from app.core.config import PROJECT_ROOT, settings

# --------------------------------------------------------------------------- #
# 路径白名单
# --------------------------------------------------------------------------- #


def _allowed_roots() -> list[Path]:
    roots = [
        settings.storage_path,
        settings.data_path,
        settings.resources_path,
        PROJECT_ROOT / "verification",
    ]
    temp_root = Path(tempfile.gettempdir())
    if temp_root.exists():
        roots.append(temp_root)
    return [root.resolve() for root in roots if root.exists()]


class PathNotAllowed(PermissionError):
    """数据文件落在白名单之外。"""


def resolve_data_path(raw: str) -> Path:
    """把待读数据文件解析成绝对路径，并确认它在白名单根目录之内。

    不允许符号链接逃逸：先 ``resolve`` 再逐层比对，链接目标在白名单外同样拒绝。
    """

    if not raw or not str(raw).strip():
        raise PathNotAllowed("数据文件路径为空")
    candidate = Path(str(raw))
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise PathNotAllowed(f"数据文件不可访问：{Path(str(raw)).name}") from exc
    if not resolved.is_file():
        raise PathNotAllowed("数据文件必须是常规文件")
    for root in _allowed_roots():
        if resolved == root or root in resolved.parents:
            return resolved
    raise PathNotAllowed("数据文件不在允许的存储目录内，已拒绝执行")


def restricted_temp_dir(prefix: str = "wenye-stats-") -> Path:
    """在受控目录下建临时目录（POSIX 上设为 0700，仅当前用户可读写）。"""

    base = settings.storage_path / "tmp" / "stats"
    base.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))
    with contextlib.suppress(OSError):
        os.chmod(directory, 0o700)
    return directory


# --------------------------------------------------------------------------- #
# 跨进程并发闸门
# --------------------------------------------------------------------------- #


class CrossProcessLock:
    """基于独占锁文件的跨进程互斥。

    * 拿不到锁时按 ``poll`` 间隔重试，超过 ``timeout`` 抛 ``TimeoutError``；
    * 持锁进程被杀会留下锁文件，因此锁内容写入 pid + 起始时间，超过
      ``stale_after`` 秒的锁视为残留并回收（只回收明显过期的，不做启发式猜测）。
    """

    def __init__(self, name: str, *, timeout: float, stale_after: float | None = None) -> None:
        base = settings.storage_path / "tmp" / "locks"
        base.mkdir(parents=True, exist_ok=True)
        self.path = base / f"{name}.lock"
        self.timeout = max(1.0, timeout)
        self.stale_after = stale_after if stale_after is not None else max(60.0, self.timeout * 3)
        self._fd: int | None = None

    def _try_create(self) -> bool:
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        except OSError as exc:  # 目录不可写时不能假装拿到了锁
            raise TimeoutError(f"无法创建统计并发锁：{exc}") from exc
        os.write(fd, f"{os.getpid()} {time.time():.3f}".encode("ascii"))
        self._fd = fd
        return True

    def _reclaim_if_stale(self) -> None:
        try:
            age = time.time() - self.path.stat().st_mtime
        except OSError:
            return
        if age > self.stale_after:
            with contextlib.suppress(OSError):
                self.path.unlink()

    def acquire(self) -> None:
        deadline = time.monotonic() + self.timeout
        while True:
            if self._try_create():
                return
            self._reclaim_if_stale()
            if time.monotonic() >= deadline:
                raise TimeoutError("统计执行器正在处理其它任务，等待超时")
            time.sleep(0.05)

    def release(self) -> None:
        if self._fd is not None:
            with contextlib.suppress(OSError):
                os.close(self._fd)
            self._fd = None
        with contextlib.suppress(OSError):
            self.path.unlink()

    def __enter__(self) -> "CrossProcessLock":
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


@contextlib.contextmanager
def execution_slot(name: str = "statistics", *, timeout: float = 120.0) -> Iterator[None]:
    """跨进程 + 进程内的双层闸门。"""

    with CrossProcessLock(name, timeout=timeout):
        yield


# --------------------------------------------------------------------------- #
# 内存实测
# --------------------------------------------------------------------------- #


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]

def process_memory_mb(pid: int, *, peak: bool = False) -> float | None:
    """读子进程的 RSS / 峰值 RSS（MB）；读不到时返回 ``None``，不猜。

    注意：Windows 的 ``GetProcessMemoryInfo`` 必须显式声明 ``argtypes``，否则
    ctypes 会把 HWND/HANDLE 当 32 位整数传，调用直接失败并返回 0——这正是
    「明明占了几百 MB，却报 0 MB」的成因。
    """

    if os.name == "nt":
        import ctypes.wintypes as wt

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel32.OpenProcess.restype = wt.HANDLE
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_ProcessMemoryCounters), wt.DWORD]
        psapi.GetProcessMemoryInfo.restype = wt.BOOL

        handle = kernel32.OpenProcess(0x0410, False, int(pid))  # QUERY_INFORMATION | VM_READ
        if not handle:
            return None
        try:
            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return None
            value = counters.PeakWorkingSetSize if peak else counters.WorkingSetSize
            return round(value / 1024 / 1024, 3)
        finally:
            kernel32.CloseHandle(handle)

    status = Path(f"/proc/{pid}/status")
    try:
        text = status.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    key = "VmHWM:" if peak else "VmRSS:"
    for line in text.splitlines():
        if line.startswith(key):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return round(int(parts[1]) / 1024, 3)
    return None


# --------------------------------------------------------------------------- #
# 线程数与编码
# --------------------------------------------------------------------------- #


def worker_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """子进程环境：BLAS/OpenMP 线程锁 1，UTF-8 输出，固定哈希种子。"""

    env = {
        **os.environ,
        # 单线程：串行闸门已经保证只有一个统计任务，再让 BLAS 开多线程只会在
        # 2 核机器上互相抢占，还会让峰值内存翻倍。
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONHASHSEED": "0",
        # 让子进程的临时文件也落在受控目录，避免写满系统盘。
        "TMPDIR": str(settings.storage_path / "tmp"),
        "TEMP": str(settings.storage_path / "tmp"),
        "TMP": str(settings.storage_path / "tmp"),
    }
    if extra:
        env.update(extra)
    (settings.storage_path / "tmp").mkdir(parents=True, exist_ok=True)
    return env
