"""Verify that package, on-disk sources and the running service are one build.

Usage, on the server, from the deploy directory:

    python3 scripts/deploy_check.py
    python3 scripts/deploy_check.py --url http://127.0.0.1:8080
    python3 scripts/deploy_check.py --manifest BUILD_MANIFEST.json

The script answers the question a bare ``/health`` cannot: is the *running*
container the same build as the ZIP that was just uploaded?

Exit code 0 means all three layers agree.  Exit code 1 means at least one layer
is stale, and the script prints the command that fixes exactly that layer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()[:12]


def fetch(url: str, timeout: float = 5.0) -> tuple[int, str]:
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - reported to the operator
        return 0, f"{type(exc).__name__}: {exc}"


def fetch_json(url: str) -> dict:
    status, body = fetch(url)
    if status != 200:
        raise RuntimeError(f"{url} -> HTTP {status} {body[:200]}")
    return json.loads(body)


def asset_from_html(html: str) -> str:
    marker = "/assets/"
    start = html.find(marker)
    if start == -1:
        return ""
    start += len(marker)
    end = html.find('"', start)
    return html[start:end] if end != -1 else ""


def check_manifest(manifest_path: Path) -> tuple[bool, list[str], list[str], dict]:
    if not manifest_path.is_file():
        print(f"[跳过] 未找到 {manifest_path.name}，无法校验磁盘文件")
        return True, [], [], {}

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files: dict[str, str] = manifest.get("files", {})
    changed: list[str] = []
    missing: list[str] = []
    for relative, expected in sorted(files.items()):
        target = ROOT / relative
        if not target.is_file():
            missing.append(relative)
        elif digest(target) != expected:
            changed.append(relative)

    print(f"[包内清单] {manifest.get('package_version', '?')}  生成于 {manifest.get('generated_at', '?')}")
    print(f"[包内清单] 共 {len(files)} 个文件")
    if missing:
        print(f"[磁盘] 缺少 {len(missing)} 个文件（解压不完整？）")
        for name in missing[:10]:
            print(f"   - {name}")
    if changed:
        print(f"[磁盘] {len(changed)} 个文件与包内不一致（被改动或解压到旧目录）")
        for name in changed[:10]:
            print(f"   ~ {name}")
    if not missing and not changed:
        print("[磁盘] 与包内清单完全一致")
    return not missing and not changed, missing, changed, manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="校验部署包 / 磁盘 / 运行中服务的一致性")
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="站点入口，默认 127.0.0.1:8080")
    parser.add_argument("--manifest", default="BUILD_MANIFEST.json", help="包内清单路径")
    parser.add_argument("--skip-http", action="store_true", help="只校验磁盘，不访问运行中的服务")
    args = parser.parse_args()

    base = args.url.rstrip("/")
    ok = True
    problems: list[str] = []

    disk_ok, missing, changed, manifest = check_manifest(ROOT / args.manifest)
    if not disk_ok:
        ok = False
        problems.append("磁盘内容与部署包不一致")

    if args.skip_http:
        print("\n[结果] 仅完成磁盘校验" if ok else "\n[结果] 磁盘校验未通过")
        return 0 if ok else 1

    print()
    try:
        version = fetch_json(f"{base}/api/v1/health/version")
    except Exception as exc:  # noqa: BLE001
        print(f"[服务] 无法读取 /api/v1/health/version：{exc}")
        print("[服务] 检查容器是否启动：docker compose -p wenye_ai ps")
        return 1

    running_id = version.get("build_id", "unknown")
    print(f"[服务] package_version={version.get('package_version')} build_id={running_id}")
    print(f"[服务] 后端文件数={version.get('backend_file_count')} 前端产物={version.get('frontend_asset') or '（由 nginx 容器提供）'}")

    expected_id = manifest.get("build_id")
    if expected_id and running_id != expected_id:
        ok = False
        problems.append(f"运行中的镜像 build_id={running_id} ≠ 包内 {expected_id}")
        files = version.get("files", {})
        expected_files = manifest.get("backend_files", {})
        diff = [name for name, value in expected_files.items() if files.get(name) != value]
        if diff:
            print(f"[服务] 与包内不一致的后端文件 {len(diff)} 个：")
            for name in diff[:10]:
                print(f"   - {name}")
        print("[服务] 结论：磁盘/包已是新版，但容器仍在跑旧代码 —— 必须重建镜像并强制重建容器")
    elif expected_id:
        print("[服务] build_id 与包内一致")

    try:
        features = fetch_json(f"{base}/api/v1/health/features")
    except Exception as exc:  # noqa: BLE001
        print(f"[功能] 无法读取 /api/v1/health/features：{exc}")
        return 1

    routes = features.get("routes", {})
    missing_routes = [name for name, present in routes.items() if not present]
    print("[功能] 路由：" + "，".join(f"{k}={'有' if v else '缺'}" for k, v in routes.items()))
    if missing_routes:
        ok = False
        problems.append("运行中的镜像缺少路由：" + "、".join(missing_routes))

    knowledge = features.get("knowledge", {})
    if knowledge.get("status") == "ok":
        print(
            f"[功能] 知识库：方言 {knowledge.get('dialect_total')} 条 / 地区 {knowledge.get('dialect_regions')} 个，"
            f"对照语料 {knowledge.get('parallel_total')} 条，免关键词浏览={'可用' if knowledge.get('browse_without_query') else '不可用'}"
        )
        if knowledge.get("dialect_total") == 0:
            ok = False
            problems.append("知识库无可浏览条目：需在服务器执行 import_knowledge.py --mode all")
    else:
        ok = False
        problems.append(f"知识库探测失败：{knowledge.get('detail')}")

    ich = features.get("ich_archive", {})
    if ich.get("status") == "ok":
        report = ich.get("report", {})
        print(f"[功能] 非遗配置：{json.dumps(report, ensure_ascii=False)[:220]}")
    else:
        ok = False
        problems.append(f"非遗配置探测失败：{ich.get('detail')}")

    status, html = fetch(f"{base}/")
    served_asset = asset_from_html(html) if status == 200 else ""
    expected_asset = manifest.get("frontend_asset", "")
    print(f"[前端] 页面返回 HTTP {status}，线上 JS={served_asset or '未识别'}")
    if expected_asset and served_asset and served_asset != expected_asset:
        ok = False
        problems.append(f"线上前端 {served_asset} ≠ 包内 {expected_asset}")
        print(f"[前端] 结论：nginx 容器仍是旧构建（包内应为 {expected_asset}），需要 build frontend 并重建容器")
    elif expected_asset and not served_asset:
        ok = False
        problems.append("线上首页未引用任何 /assets/ 产物")

    print()
    if ok:
        print("[结果] 三个环节一致：包内 = 磁盘 = 运行中的服务")
        return 0

    print("[结果] 不一致，需要修复：")
    for item in problems:
        print(f"  - {item}")
    print(
        "\n推荐一条命令修复（在 /home/ubuntu/apps/wenye_ai 执行）：\n"
        "  bash scripts/upgrade_server.sh\n"
        "或手动执行：\n"
        "  docker compose -p wenye_ai --env-file .env build api worker frontend\n"
        "  docker compose -p wenye_ai --env-file .env up -d --force-recreate --no-deps api worker frontend"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
