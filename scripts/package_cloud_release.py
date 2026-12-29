"""Build the cloud deploy ZIP that also carries the admin project seed.

Steps:
1. Export the admin account + one project closure (sources, analyses, chat
   history, artifacts, storage files) with ``scripts/export_cloud_seed.py``.
2. Call ``scripts/package_deploy.py`` to build the regular deploy ZIP and add
   the seed under ``seed/``.  The manifest records every seed file hash.
3. Remove the temporary seed directory from ``.deploy_staging/``.

Usage (from the repository root):
    python scripts/package_cloud_release.py
    python scripts/package_cloud_release.py --project-id prj_d6785f324375 \
        --output wenye_ai_deploy.zip
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.export_cloud_seed import export_seed  # noqa: E402
from scripts.package_deploy import build, ensure_frontend_build  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass


def _remove_tree(path: Path) -> None:
    if not path.exists():
        return
    try:
        shutil.rmtree(path)
        return
    except Exception:
        pass
    if sys.platform.startswith("win"):
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"Remove-Item -LiteralPath '{str(path)}' -Recurse -Force -Confirm:$false"],
            check=False,
            capture_output=True,
        )
        return
    subprocess.run(["rm", "-rf", str(path)], check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build cloud deploy ZIP with admin project seed")
    parser.add_argument("--project-id", default="prj_d6785f324375")
    parser.add_argument("--db", default=str(ROOT / "storage" / "fieldwork.db"))
    parser.add_argument("--output", default=str(ROOT / "wenye_ai_deploy.zip"))
    parser.add_argument("--staging", default=str(ROOT / ".deploy_staging"))
    parser.add_argument("--rebuild-frontend", action="store_true")
    parser.add_argument("--keep-seed", action="store_true", help="构建后保留 .deploy_staging/seed 以便检查")
    args = parser.parse_args()

    staging = Path(args.staging).resolve()
    seed_dir = staging / "seed"
    if seed_dir.exists():
        _remove_tree(seed_dir)
    staging.mkdir(parents=True, exist_ok=True)

    print("[1/3] 导出项目与管理员账号种子 ...")
    summary = export_seed(Path(args.db), args.project_id, seed_dir)
    print(f"      项目：{summary['project_name']}（{summary['project_id']}）")
    print(f"      表行数：{ {k: v for k, v in summary['tables'].items() if v} }")
    print(f"      文件：{summary['file_count']} 个，{summary['file_bytes'] / 1048576:.1f} MB")
    if summary["missing_storage_files"]:
        print(f"[错误] 有 {len(summary['missing_storage_files'])} 个引用文件不存在：{summary['missing_storage_files'][:5]}", file=sys.stderr)
        return 2

    print("[2/3] 构建部署包 ...")
    ensure_frontend_build(force=args.rebuild_frontend)
    output = Path(args.output).resolve()
    count, size, manifest = build(output, include_dist=True, seed_dir=seed_dir)
    print(f"      {output}")
    print(f"      files={count} size={size / 1048576:.2f}MB package={manifest['package_version']} build_id={manifest['build_id']}")

    print("[3/3] 清理临时种子目录 ...")
    if not args.keep_seed:
        _remove_tree(seed_dir)

    info = {
        "output": str(output),
        "size_bytes": size,
        "file_count": count,
        "package_version": manifest["package_version"],
        "build_id": manifest["build_id"],
        "project_id": summary["project_id"],
        "project_name": summary["project_name"],
        "chat_sessions": summary["tables"].get("chat_sessions", 0),
        "chat_messages": summary["tables"].get("chat_messages", 0),
        "seed_tables": {k: v for k, v in summary["tables"].items() if v},
        "seed_files": summary["file_count"],
        "seed_bytes": summary["file_bytes"],
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
