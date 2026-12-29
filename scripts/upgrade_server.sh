#!/usr/bin/env bash
# One-shot server upgrade: rebuild images, migrate, restart, import, verify.
#
# Why this exists: extracting a new ZIP only replaces files on disk.  Docker
# keeps serving the previously built images until they are rebuilt *and* the
# containers are recreated, which is how the cloud copy drifted behind local.
#
# Usage, on the server, from the deploy directory:
#   bash scripts/upgrade_server.sh              # 重建 + 迁移 + 重启 + 导入知识 + 自检
#   bash scripts/upgrade_server.sh --skip-kb    # 跳过知识库导入（仅改代码时更快）
#   bash scripts/upgrade_server.sh --no-cache   # 完全不用构建缓存（排查疑难时用）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PROJECT="wenye_ai"
SKIP_KB=0
BUILD_FLAGS=()

for arg in "$@"; do
  case "$arg" in
    --skip-kb) SKIP_KB=1 ;;
    --no-cache) BUILD_FLAGS+=("--no-cache") ;;
    *) echo "未知参数：$arg" >&2; exit 2 ;;
  esac
done

if [[ ! -f .env ]]; then
  echo "缺少 .env：先在部署目录执行 cp .env.example .env 并填写" >&2
  exit 1
fi

compose() { docker compose -p "$PROJECT" --env-file .env "$@"; }

echo "== 1/6 校验 compose 配置 =="
compose config >/dev/null

echo "== 2/6 重建镜像（api / worker / frontend）=="
compose build ${BUILD_FLAGS[@]+"${BUILD_FLAGS[@]}"} api worker frontend

echo "== 3/6 数据库迁移 =="
compose run --rm api python scripts/migrate.py

echo "== 4/6 强制重建容器 =="
compose up -d --force-recreate --no-deps api worker frontend

echo "== 5/6 等待服务就绪 =="
for _ in $(seq 1 45); do
  if curl -fsS "http://127.0.0.1:${WEB_PORT:-8080}/api/v1/health" >/dev/null 2>&1; then
    echo "服务已就绪"
    break
  fi
  sleep 2
done

if [[ "$SKIP_KB" -eq 0 ]]; then
  echo "== 6/6 导入知识库（幂等，可重复执行）=="
  compose run --rm api python scripts/import_knowledge.py --mode all
else
  echo "== 6/6 已跳过知识库导入（--skip-kb）=="
fi

echo
echo "== 部署自检 =="
set +e
python3 scripts/deploy_check.py --url "http://127.0.0.1:${WEB_PORT:-8080}"
CHECK=$?
set -e

if [[ "$CHECK" -ne 0 ]]; then
  echo
  echo "自检未通过。先看容器状态与日志：" >&2
  echo "  docker compose -p $PROJECT --env-file .env ps" >&2
  echo "  docker compose -p $PROJECT --env-file .env logs --tail=80 api" >&2
  exit "$CHECK"
fi
