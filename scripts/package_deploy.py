"""Build the deployable ZIP with UTF-8 file names and a build manifest.

Why not Compress-Archive: PowerShell 5.1 writes entries without the UTF-8
flag (general purpose bit 11).  Linux ``unzip`` then decodes the Chinese
file names as CP437 and extracts mojibake names, which breaks every
manifest-driven resource lookup.  Python's ``zipfile`` sets the flag for
non-ASCII names, so the archive unpacks correctly on Ubuntu.

Two things make the package self-describing:

* ``frontend/dist`` ships along (rebuilt first when sources are newer), so a
  deployment that serves Vue from the API process -- not from the nginx
  container -- still gets the current UI.
* ``BUILD_MANIFEST.json`` records the build id of the backend and a hash per
  file.  ``scripts/deploy_check.py`` compares that against the files on the
  server and against the running container, which is how "the ZIP was
  extracted but the images were never rebuilt" becomes detectable.

Usage (from the repository root):
    python scripts/package_deploy.py
    python scripts/package_deploy.py --output dist/wenye_ai_deploy.zip
    python scripts/package_deploy.py --no-dist        # Docker 部署可省 1.6 MB
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.build_info import PACKAGE_VERSION, build_id  # noqa: E402

EXCLUDED_DIRS = {
    ".git", ".venv", ".data", ".tmp", "storage", ".uv-cache", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", "coverage", "dist",
    ".deploy_staging", ".workbuddy", ".codex_docx_render_check",
    "tmp_kb_merge", "tmp_kb_normalized", "smtp_email_update_increment",
    "backups", "tool_kit", ".asr_sdk_probe", ".pytest_tmp", "verification",
    "third_party_refs", "output", ".venv-stats",
}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".zip", ".miora"}
SKIP_LEAF_NAMES = {".env"}
LEGACY_LITERATURE_ROOT = ROOT / "resources" / "cases" / "baijiezhiyi" / "literature"
FRONTEND_DIST = ROOT / "frontend" / "dist"


def should_skip(path: Path, *, include_dist: bool) -> bool:
    if path.name in SKIP_LEAF_NAMES:
        return True
    if path.suffix.lower() in EXCLUDED_SUFFIXES:
        return True
    relative = path.relative_to(ROOT)
    for part in relative.parts:
        if part.endswith(".egg-info"):
            return True
        if part in EXCLUDED_DIRS:
            # ``dist`` is excluded globally except for the built frontend.
            if part == "dist" and include_dist and relative.parts[:2] == ("frontend", "dist"):
                continue
            return True
    # Legacy summary documents live directly under the literature root; only
    # per-project TPxx_* subdirectories may ship.
    if path.parent == LEGACY_LITERATURE_ROOT and path.suffix.lower() == ".md":
        return True
    return False


def normalised_digest(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()[:12]


def newest_mtime(directory: Path, pattern: str) -> float:
    return max((p.stat().st_mtime for p in directory.rglob(pattern)), default=0.0)


def ensure_frontend_build(force: bool) -> bool:
    """Rebuild ``frontend/dist`` when it is missing or older than the sources."""

    index = FRONTEND_DIST / "index.html"
    src_root = ROOT / "frontend" / "src"
    stale = force or not index.is_file()
    if not stale and src_root.is_dir():
        dist_time = index.stat().st_mtime
        stale = max(
            newest_mtime(src_root, "*"),
            newest_mtime(src_root.parent / "public", "*"),
            (src_root.parent / "index.html").stat().st_mtime,
        ) > dist_time
    if not stale:
        print("[前端] dist 已是最新，跳过构建")
        return True

    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        print("[前端] 未找到 npm，跳过构建；Docker 部署仍会在镜像内构建", file=sys.stderr)
        return False
    print("[前端] 重新构建 dist ...")
    result = subprocess.run(
        [npm, "run", "build"],
        cwd=ROOT / "frontend",
        text=True,
        capture_output=True,
        shell=os.name == "nt",
    )
    if result.returncode != 0:
        print(result.stdout[-2000:], file=sys.stderr)
        print(result.stderr[-2000:], file=sys.stderr)
        print("[前端] 构建失败，本次包将不含 dist", file=sys.stderr)
        return False
    return (FRONTEND_DIST / "index.html").is_file()


def serveable_dist(include_dist: bool) -> bool:
    return include_dist and (FRONTEND_DIST / "index.html").is_file()


def build(output: Path, *, include_dist: bool, seed_dir: Path | None = None) -> tuple[int, int, dict]:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    files: dict[str, str] = {}
    count = 0
    seed_files: dict[str, str] = {}
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for directory, dirnames, filenames in os.walk(ROOT):
            current = Path(directory)
            dirnames[:] = sorted(
                name for name in dirnames
                if not should_skip(current / name, include_dist=include_dist)
                and not name.endswith(".egg-info")
            )
            for name in sorted(filenames):
                path = current / name
                if should_skip(path, include_dist=include_dist):
                    continue
                relative = path.relative_to(ROOT).as_posix()
                archive.write(path, relative)
                files[relative] = normalised_digest(path)
                count += 1

        if seed_dir is not None:
            seed_root = Path(seed_dir).resolve()
            if not (seed_root / "cloud_seed.json").is_file():
                raise SystemExit(f"seed 目录缺少 cloud_seed.json：{seed_root}")
            for path in sorted(seed_root.rglob("*")):
                if not path.is_file() or path.name == ".env" or "__pycache__" in path.parts:
                    continue
                relative = "seed/" + path.relative_to(seed_root).as_posix()
                archive.write(path, relative)
                digest = normalised_digest(path)
                files[relative] = digest
                seed_files[relative] = digest
                count += 1

        from app.core.build_info import frontend_asset

        manifest = {
            "package_version": PACKAGE_VERSION,
            "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "build_id": build_id(),
            "frontend_asset": frontend_asset(),
            "frontend_dist_included": serveable_dist(include_dist),
            "file_count": count,
            "seed": {
                "included": bool(seed_files),
                "file_count": len(seed_files),
                "project_id": (json.loads((Path(seed_dir) / "cloud_seed.json").read_text(encoding="utf-8")).get("project_id") if seed_files and seed_dir else None),
            },
            "backend_files": {k: v for k, v in files.items() if k.startswith("app/") and k.endswith(".py")},
            "skill_files": {k: v for k, v in files.items() if k.startswith("skill_definitions/")},
            "files": files,
        }
        archive.writestr(
            "BUILD_MANIFEST.json",
            json.dumps(manifest, ensure_ascii=False, indent=1),
        )

    return count, output.stat().st_size, manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Package the WENYE AI deploy ZIP")
    parser.add_argument("--output", default=str(ROOT / "wenye_ai_deploy.zip"))
    parser.add_argument("--no-dist", action="store_true", help="不打包 frontend/dist（纯 Docker 部署）")
    parser.add_argument("--rebuild-frontend", action="store_true", help="强制重新构建前端")
    parser.add_argument("--seed-dir", default=None, help="把云端种子目录（cloud_seed.json + files/）一并写入包内 seed/")
    args = parser.parse_args()

    include_dist = not args.no_dist
    if include_dist:
        ensure_frontend_build(force=args.rebuild_frontend)
    elif args.rebuild_frontend:
        print("[前端] --no-dist 与 --rebuild-frontend 同时出现，只构建不打包", file=sys.stderr)
        ensure_frontend_build(force=True)

    target = Path(args.output)
    count, size, manifest = build(target, include_dist=include_dist, seed_dir=Path(args.seed_dir) if args.seed_dir else None)
    print(f"{target}")
    print(
        f"files={count} size={size / 1048576:.2f}MB "
        f"package={manifest['package_version']} build_id={manifest['build_id']} "
        f"frontend_asset={manifest['frontend_asset'] or 'none'}"
    )
    if not manifest["frontend_dist_included"]:
        print("提示：包内无 frontend/dist，部署时必须由 nginx 容器在构建阶段生成前端", file=sys.stderr)
    seed_info = manifest.get("seed") or {}
    if seed_info.get("included"):
        print(f"seed={seed_info.get('file_count')} 个文件（project_id={seed_info.get('project_id')}）")
    skill_files = manifest.get("skill_files") or {}
    if skill_files:
        print(f"skills={len(skill_files)} 个文件随包发布（skill_definitions/）")
    else:
        print("警告：包内没有 skill_definitions/ 文件，容器将无法识别任何 Skill", file=sys.stderr)


if __name__ == "__main__":
    main()
