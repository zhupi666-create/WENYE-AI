"""校验 third_party_refs 下第三方参考资源的完整性与版本一致性。

用途：确认保留文件未被改动、commit 与 ``_meta/sources.json`` 记录一致。
本脚本只读，不联网，不修改任何文件。

用法：
    .venv/Scripts/python.exe scripts/verify_third_party_refs.py
    .venv/Scripts/python.exe scripts/verify_third_party_refs.py --file-hashes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REFS_ROOT = PROJECT_ROOT / "third_party_refs"
SOURCES = REFS_ROOT / "_meta" / "sources.json"
HASH_FILE = REFS_ROOT / "_meta" / "source-hashes.txt"


def tree_hash(root: Path) -> tuple[str, int, int]:
    """与生成清单时相同的算法：按相对路径排序，路径与内容共同进入摘要。"""

    digest = hashlib.sha256()
    files = sorted(p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)
    total = 0
    for path in files:
        data = path.read_bytes()
        total += len(data)
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(data)
        digest.update(b"\0")
    return digest.hexdigest(), len(files), total


def head_commit(root: Path) -> str | None:
    if not (root / ".git").exists():
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def main() -> int:
    parser = argparse.ArgumentParser(description="校验第三方参考资源")
    parser.add_argument("--file-hashes", action="store_true", help="同时逐文件比对 source-hashes.txt")
    args = parser.parse_args()

    if not SOURCES.is_file():
        print(f"[FAIL] 缺少版本记录：{SOURCES}")
        return 2

    resources = json.loads(SOURCES.read_text(encoding="utf-8"))["resources"]
    failures = 0

    for name, meta in resources.items():
        root = REFS_ROOT / name
        if not root.is_dir():
            print(f"[FAIL] {name}: 目录不存在")
            failures += 1
            continue

        actual_hash, files, total = tree_hash(root)
        hash_ok = actual_hash == meta["tree_sha256"]
        commit = head_commit(root)
        commit_ok = commit == meta["commit"] if commit else None

        status = "OK  " if hash_ok and commit_ok is not False else "FAIL"
        print(f"[{status}] {name}")
        print(f"        license={meta['license_risk']}  files={files}/{meta['files']}  bytes={total}/{meta['bytes']}")
        print(f"        tree_sha256={actual_hash[:16]} (expected {meta['tree_sha256'][:16]})")
        if commit is None:
            print("        commit 未校验（无 .git，可能已手工复制）")
        elif commit_ok:
            print(f"        commit={commit[:12]} 匹配")
        else:
            print(f"        commit={commit} 与记录 {meta['commit']} 不符")
            failures += 1
        if not hash_ok:
            failures += 1

    if args.file_hashes:
        if not HASH_FILE.is_file():
            print(f"[FAIL] 缺少逐文件哈希：{HASH_FILE}")
            failures += 1
        else:
            print("\n逐文件哈希比对：")
            current_lines = HASH_FILE.read_text(encoding="utf-8").splitlines()
            expected = {}
            section = None
            for line in current_lines:
                if line.startswith("## "):
                    section = line[3:].split("  (")[0].strip()
                elif line and not line.startswith("#") and "  " in line:
                    digest, rel = line.split("  ", 1)
                    expected[(section, rel)] = digest
            mismatched = 0
            for (section, rel), digest in expected.items():
                path = REFS_ROOT / section / rel
                if not path.is_file():
                    print(f"  缺失 {section}/{rel}")
                    mismatched += 1
                    continue
                actual = hashlib.sha256(path.read_bytes()).hexdigest()
                if actual != digest:
                    print(f"  变更 {section}/{rel}")
                    mismatched += 1
            print(f"  比对 {len(expected)} 个文件，异常 {mismatched} 个")
            failures += 1 if mismatched else 0

    print("\n结论：", "全部通过" if failures == 0 else f"{failures} 项异常")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    raise SystemExit(main())
