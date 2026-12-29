"""测试临时目录的显式清理工具（维护动作，不参与测试运行）。

为什么单独做成脚本：

* 测试进程里自动清理会让「跑测试」和「删文件」两件事绑在一起。本机沙箱对
  「单条命令累计删除数」有硬拦截，一次清几百个历史目录会把测试跑成
  ``SystemExit``，看着像测试坏了；
* 清理是低频维护动作，应该由人显式触发，并且能看清删了多少、保留了什么。

用法：

```
python scripts/prune_test_runs.py                 # 保留最近 5 轮，单次最多处理 200 条
python scripts/prune_test_runs.py --keep 2 --max 500
python scripts/prune_test_runs.py --dry-run       # 只报告，不删除
```

只处理项目内 ``.pytest_tmp/run-*`` 与早期遗留的 ``.pytest_tmp/test_*``，
不碰任何其它目录。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASE = PROJECT_ROOT / ".pytest_tmp"


def _size(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def _remove_tree_bounded(root: Path, budget: int, depth: int = 0) -> tuple[int, bool]:
    """按条目预算递归删除，返回（剩余预算, 是否删净）。

    ``os.scandir`` 必须用上下文管理器：Windows 上未关闭的句柄会让 ``os.rmdir``
    失败，空目录留在原地，下一轮又被扫一次。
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


def main() -> int:
    parser = argparse.ArgumentParser(description="清理历史测试临时目录")
    parser.add_argument("--keep", type=int, default=5, help="保留最近几轮 run-*（默认 5）")
    parser.add_argument("--max", type=int, default=200, help="本次最多处理多少个条目（默认 200）")
    parser.add_argument("--dry-run", action="store_true", help="只报告，不删除")
    args = parser.parse_args()

    if not BASE.exists():
        print(f"没有需要清理的目录：{BASE}")
        return 0

    candidates = sorted(
        (item for item in BASE.iterdir() if item.is_dir() and (item.name.startswith("run-") or item.name.startswith("test_"))),
        key=lambda item: item.name,
    )
    runs = [item for item in candidates if item.name.startswith("run-")]
    legacy = [item for item in candidates if item.name.startswith("test_")]
    stale = runs[: max(0, len(runs) - args.keep)] if len(runs) > args.keep else []
    targets = sorted(stale + legacy, key=lambda item: item.name)

    total_bytes = sum(_size(item) for item in targets)
    print(f"目录：{BASE}")
    print(f"共 {len(candidates)} 个运行目录，其中待清理 {len(targets)} 个（约 {total_bytes / 1024 / 1024:.1f} MB），保留最近 {args.keep} 轮")
    if args.dry_run:
        for item in targets[:20]:
            print(f"  - {item.name}")
        if len(targets) > 20:
            print(f"  … 其余 {len(targets) - 20} 个")
        return 0

    budget = args.max
    removed = 0
    for item in targets:
        if budget <= 0:
            break
        budget, cleared = _remove_tree_bounded(item, budget)
        if cleared:
            removed += 1
    print(f"已删除 {removed} 个目录；本次预算剩余 {budget} 条。若仍有残留，再次运行本脚本即可继续。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
