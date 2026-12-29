"""镜像内 Skill 运行自检（阶段一 P0 部署验收）。

用途：在 API 容器内确认「skill_definitions 已随镜像发布、路径可解析、manifest
合规、注册表可同步」。它只做只读扫描与登记，不启用 Skill、不调用外部服务。

用法（服务器上）：
    docker compose -p wenye_ai --env-file .env exec api python scripts/verify_skills_runtime.py
    docker compose -p wenye_ai --env-file .env exec api python scripts/verify_skills_runtime.py --no-db

退出码：0 = 通过；1 = 存在阻断问题。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.core.config import settings
from app.skills.registry import (
    iter_skill_packages,
    read_manifest,
    skills_root,
    sync_registry,
)


def _scan(root: Path) -> tuple[list[dict[str, object]], list[str]]:
    ok: list[dict[str, object]] = []
    problems: list[str] = []
    for package_dir in sorted(iter_skill_packages(root)):
        try:
            manifest = read_manifest(package_dir)
        except Exception as exc:  # noqa: BLE001 - 自检需要逐包报告，而非整体中断
            problems.append(f"{package_dir.relative_to(root)}: {type(exc).__name__}: {exc}")
            continue
        ok.append(
            {
                "skill_id": manifest.skill_id,
                "version": manifest.version,
                "license": manifest.license,
                "status": manifest.status,
                "tools": list(manifest.allowed_tools),
                "skill_md": (package_dir / "SKILL.md").is_file(),
            }
        )
    return ok, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify skills inside the container image")
    parser.add_argument("--no-db", action="store_true", help="只做静态扫描，不写注册表")
    args = parser.parse_args(argv)

    root = skills_root()
    print(f"[env] SKILLS_ENABLED={settings.skills_enabled} SKILLS_ROOT={settings.skills_root}")
    print(f"[path] resolved={root} exists={root.is_dir()}")

    blocking: list[str] = []
    if not settings.skills_enabled:
        print("[warn] SKILLS_ENABLED=false：Skill 路由不可用，这属于显式关闭，不是部署缺陷")
    if not root.is_dir():
        print("[fail] SKILLS_ROOT 不存在：镜像未包含 skill_definitions，Skill 将全部不可用")
        return 1

    packages, problems = _scan(root)
    print(f"[scan] packages={len(packages)} problems={len(problems)}")
    for item in packages:
        print(
            "  - {skill_id}/{version} license={license} status={status} skill_md={skill_md} tools={tools}".format(
                **item
            )
        )
    for problem in problems:
        print(f"  ! {problem}")
    if problems:
        blocking.extend(problems)
    if not packages:
        blocking.append("未扫描到任何 Skill 包（目录存在但缺少 <skill_id>/<version>/manifest.json）")

    if not args.no_db:
        try:
            from app.core.database import SessionLocal, init_db

            # 与容器启动命令一致：先保证表结构存在（幂等），再登记。
            init_db()
            with SessionLocal() as db:
                result = sync_registry(db, root=root)
            print(f"[registry] {result.as_dict()}")
            if result.conflicts:
                blocking.append(f"注册表存在 {len(result.conflicts)} 个版本冲突：{result.conflicts}")
        except Exception as exc:  # noqa: BLE001
            print(f"[fail] 注册表同步失败：{type(exc).__name__}: {exc}")
            blocking.append("无法写入 Skill 注册表（检查数据库连接与迁移）")

    if blocking:
        print(f"\n结果：失败（{len(blocking)} 项阻断）")
        return 1
    print("\n结果：通过（镜像可识别 Skill，未经管理员启用仍不可执行）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
