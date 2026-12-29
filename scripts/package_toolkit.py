"""Build the competition tool-kit ZIP (可运行工具包).

与 ``package_deploy.py``（云端部署包）不同，本脚本面向比赛提交：
评委拿到后应能"本地一键运行"。因此：

* 包含 ``frontend/dist``（预构建前端），后端启动后 http://localhost:8000/ 直接可用；
* 包含 ``tool_kit/`` 下的一键启动脚本（run.bat / run.ps1 / stop.ps1 / .env / RUN.md）；
* 包含 ``resources/``（知识库、案例档案、标准文件）作为内置演示数据；
* 排除 ``.venv``、``node_modules``、``storage``（运行期数据）、``.git`` 等；
* 压缩后需 ≤ 50MB（当前约 8MB，余量充足）。

Usage (from repo root):
    python scripts/package_toolkit.py
    python scripts/package_toolkit.py --output wenye_ai_toolkit.zip
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLKIT_DIR = ROOT / "tool_kit"

EXCLUDED_DIRS = {
    ".git", ".venv", ".data", "storage", ".uv-cache", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", "coverage",
    ".workbuddy", ".codex_docx_render_check", "tmp_kb_merge",
    "tmp_kb_normalized", "smtp_email_update_increment", "backups",
    "tool_kit",  # 其内容在最后统一写入，避免重复
}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".zip"}
SKIP_LEAF_NAMES = {".env.example"}  # 生产模板不进工具包，用 tool_kit/.env 替代


def should_skip(path: Path) -> bool:
    if path.name in SKIP_LEAF_NAMES:
        return True
    if path.suffix.lower() in EXCLUDED_SUFFIXES:
        return True
    relative = path.relative_to(ROOT)
    for part in relative.parts:
        if part.endswith(".egg-info"):
            return True
        if part in EXCLUDED_DIRS:
            return True
    return False


def normalised_digest(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()[:12]


def build(output: Path) -> tuple[int, int, dict]:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    files: dict[str, str] = {}
    count = 0

    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        # 1. 项目源码 + resources + frontend(含 dist)
        for directory, dirnames, filenames in os.walk(ROOT):
            current = Path(directory)
            dirnames[:] = sorted(
                name for name in dirnames
                if not should_skip(current / name)
                and not name.endswith(".egg-info")
            )
            for name in sorted(filenames):
                path = current / name
                if should_skip(path):
                    continue
                relative = path.relative_to(ROOT).as_posix()
                archive.write(path, relative)
                files[relative] = normalised_digest(path)
                count += 1

        # 2. tool_kit 目录（一键启动脚本等，写入包根）
        for directory, dirnames, filenames in os.walk(TOOLKIT_DIR):
            current = Path(directory)
            dirnames[:] = sorted(
                name for name in dirnames if name not in {"__pycache__", ".venv"}
            )
            for name in sorted(filenames):
                path = current / name
                if path.suffix.lower() in EXCLUDED_SUFFIXES:
                    continue
                relative = path.relative_to(TOOLKIT_DIR).as_posix()
                archive.write(path, relative)
                files[relative] = normalised_digest(path)
                count += 1

        # 3. 空 storage 占位目录（运行时自动建库，保证解压后即有写入位置）
        archive.writestr("storage/.gitkeep", "")

        # 4. 打包清单
        manifest = {
            "kind": "competition-toolkit",
            "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "file_count": count,
            "frontend_dist_included": "frontend/dist/index.html" in files,
            "resources_included": any(k.startswith("resources/") for k in files),
        }
        archive.writestr(
            "TOOLKIT_MANIFEST.json",
            json.dumps(manifest, ensure_ascii=False, indent=1),
        )

    return count, output.stat().st_size, manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Package the WENYE AI competition toolkit")
    parser.add_argument("--output", default=str(ROOT / "wenye_ai_toolkit.zip"))
    args = parser.parse_args()

    target = Path(args.output)
    count, size, manifest = build(target)
    print(f"{target}")
    print(
        f"files={count} size={size / 1048576:.2f}MB "
        f"dist={'yes' if manifest['frontend_dist_included'] else 'NO'} "
        f"resources={'yes' if manifest['resources_included'] else 'NO'}"
    )
    if size > 50 * 1048576:
        print("[警告] 工具包超过 50MB 限制！", flush=True)
    else:
        print("[通过] 工具包在 50MB 限制内。")


if __name__ == "__main__":
    main()
