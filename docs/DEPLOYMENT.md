# WENYE AI 生产部署说明

本文针对当前 WENYE AI 项目，不使用旧的 baijie_zhiyi_agent 路径。目标服务器为 Ubuntu 24.04 LTS、x86_64、2 核、约 2 GB 内存，部署目录为 /home/ubuntu/apps/wenye_ai，Compose 项目名为 wenye_ai。

当前部署由五个容器组成：

| 服务 | 作用 | 对宿主机开放 |
|---|---|---|
| frontend | Nginx 托管 Vue 生产构建，并反向代理 /api/ | 仅 127.0.0.1:8080 |
| api | FastAPI 单 Worker | 不开放 |
| worker | Celery 资料处理、分析和报告 Worker，并发数 1 | 不开放 |
| postgres | 项目、资料、任务和成果数据 | 不开放 |
| redis | Celery Broker/结果后端 | 不开放 |

当前代码使用 PostgreSQL 的关系数据和本地关键词证据检索，尚未使用 pgvector。没有部署本地大模型，模型请求通过服务端访问外部 DeepSeek OpenAI 兼容接口。

## 一、Windows 本地准备

请从项目根目录打开 PowerShell。公开仓库不含案例、知识库和访谈数据。下文涉及的资源清单和校验数量仅适用于持有授权数据的部署环境。

    uv sync --frozen
    Push-Location frontend
    npm ci
    npm run build
    Pop-Location
    & .\.venv\Scripts\python.exe -m pytest -q
    docker compose --env-file .env.example config

当前项目的生产前端在 Docker 构建阶段生成，不需要把 frontend/dist 放入部署包。如果本机 Docker 可用，也可以执行 docker compose --env-file .env.example build；否则使用本文末尾的 Linux amd64 离线镜像方案。

后端 Dockerfile 已同步云端构建修复：通过 `PYPI_INDEX_URL` 传入 Python 包镜像，并在镜像内固定 `PYTHONPATH=/app`。默认使用清华 PyPI 镜像；服务器网络环境允许时可在 `.env` 中替换为企业或云厂商内部 PyPI 镜像。腾讯云 Docker Registry 加速地址属于镜像拉取配置，不应直接当作 PyPI 地址使用。

## 二、生成部署包

部署包名称固定为 wenye_ai_deploy.zip。生成包时必须排除 .env、storage、.data、node_modules、.venv、.uv-cache、缓存、字节码和历史压缩包。当前 resources 只包含显式清单中的已授权 Markdown、已授权的 12 个百街知遗项目档案和规则文件；成员2 Excel、内部访谈、内部研究稿、统计结果、未授权文献和私人资料不会进入部署包。

在项目根目录执行打包脚本。脚本使用系统临时目录作为中间目录，不会把中间目录扫描回压缩包：

    .\scripts\package_deploy.ps1

也可以直接调用底层打包器，两者结果一致：

    .\.venv\Scripts\python.exe scripts\package_deploy.py

打包必须使用上述 Python 打包器。Windows PowerShell 5.1 的 `Compress-Archive` 不写入 UTF-8 文件名标志位，Linux 的 `unzip` 会按 CP437 解码，导致 `资源/知识` 等中文路径全部变成乱码，manifest 按路径找不到任何资源。`package_deploy.py` 写入 UTF-8 标志位（general purpose bit 11），解压后中文文件名正常。

脚本会删除并重新生成项目根目录下的 `wenye_ai_deploy.zip`，并排除 `.env`、`storage`、`.data`、`node_modules`、`.venv`、`__pycache__`、测试缓存、`frontend/dist`、`*.egg-info`、历史压缩包以及已停用的旧版汇总文献；`.env.example` 会保留。

打包后可用一条命令确认中文文件名带 UTF-8 标志：

    .\.venv\Scripts\python.exe -c "import zipfile;z=zipfile.ZipFile('wenye_ai_deploy.zip');print([bool(z.getinfo(n).flag_bits & 0x800) for n in z.namelist() if any(c>chr(127) for c in n)][:5])"

预期输出为 `[True, True, True, True, True]`。

检查压缩包内部层级：

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead(".\wenye_ai_deploy.zip")
    $archive.Entries | Select-Object -ExpandProperty FullName | Sort-Object
    $archive.Dispose()

解压后应直接看到 app/、frontend/、docker-compose.yml、Dockerfile、docs/DEPLOYMENT.md 和 scripts/，不能多一层 WENYE AI/ 目录。

## 三、上传和初始化服务器

以下命令在 Windows PowerShell 执行，替换 SERVER_IP：

    scp .\wenye_ai_deploy.zip ubuntu@SERVER_IP:/home/ubuntu/
    ssh ubuntu@SERVER_IP

以下命令全部在 Ubuntu 服务器执行：

    set -euo pipefail
    mkdir -p /home/ubuntu/apps/wenye_ai
    cd /home/ubuntu/apps/wenye_ai
    unzip -q -o /home/ubuntu/wenye_ai_deploy.zip
    rm -f /home/ubuntu/wenye_ai_deploy.zip
    mkdir -p storage resources/cases backups
    cp .env.example .env
    chmod 600 .env
    nano .env

至少修改以下服务器变量：

    PYPI_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
    POSTGRES_PASSWORD=一组新的数据库密码
    DATABASE_URL=postgresql+psycopg://wenye_ai:同一数据库密码@postgres:5432/wenye_ai
    LLM_API_KEY=DeepSeek真实APIKey

邮件服务（以 QQ 邮箱 465 端口为例）只写入服务器 `.env`，不要上传回本地或提交到仓库：

    SMTP_HOST=smtp.qq.com
    SMTP_PORT=465
    SMTP_USERNAME=发件人邮箱
    SMTP_PASSWORD=邮箱SMTP授权码
    SMTP_FROM=发件人邮箱
    SMTP_STARTTLS=false

465 使用隐式 TLS，587 则应配置 `SMTP_PORT=587`、`SMTP_STARTTLS=true` 使用 STARTTLS。Docker Compose 会将上述变量同时传递给 `api` 和 `worker` 容器。未配置 SMTP 或加密方式不匹配时，注册、验证邮件和密码重置接口会返回具体错误，不会伪造发送成功。

如果数据库密码含有 @、:、/ 或 #，先进行 URL 编码，或使用只包含字母、数字和安全符号的随机密码。不要把服务器 .env 上传回本地项目或提交到代码仓库。

## 四、检查、构建和启动

在服务器执行：

    cd /home/ubuntu/apps/wenye_ai
    docker compose -p wenye_ai --env-file .env config
    docker compose -p wenye_ai --env-file .env build
    docker compose -p wenye_ai --env-file .env up -d postgres redis
    docker compose -p wenye_ai --env-file .env ps
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/migrate.py
    docker compose -p wenye_ai --env-file .env up -d

导入知识资源（首次部署或资源增量更新）：

    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --dry-run
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --mode dialect
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --mode standards
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --mode cases

本轮 12 个项目档案已在 manifest 中标记为 `published`、`PASSED`、`enabled=true`。旧版汇总文档仍在 manifest 中保留停用记录，但实际文件位于受控归档目录且不在部署包内。导入脚本只读取 `resources/manifest.json` 和清单中的文件，不递归导入目录。后续新增案例文献先执行资源登记，再执行导入：

    docker compose -p wenye_ai --env-file .env run --rm api python scripts/register_case_resources.py --dry-run
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/register_case_resources.py
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --mode cases --dry-run
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --mode cases

更新知识 Markdown 时，先备份数据库和 resources，再通过 SSH/SCP 单独上传获授权文件到对应目录，执行登记和 dry-run 后再执行目标 mode；不需要重新构建前端镜像，也通常不需要重启 API/Worker。只有修改 Python 解析器、路由或模型代码时才需要重新构建并重启。成员2 Excel 不得上传到 resources。

本轮授权档案的云端增量更新（Windows PowerShell）：

    scp .\wenye_ai_deploy.zip ubuntu@SERVER_IP:/home/ubuntu/
    ssh ubuntu@SERVER_IP

服务器端执行：

    set -euo pipefail
    cd /home/ubuntu/apps/wenye_ai
    unzip -q -o /home/ubuntu/wenye_ai_deploy.zip
    rm -f /home/ubuntu/wenye_ai_deploy.zip
    docker compose -p wenye_ai --env-file .env config
    docker compose -p wenye_ai --env-file .env build api frontend
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/migrate.py
    docker compose -p wenye_ai --env-file .env up -d
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --mode cases --dry-run
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --path cases/baijiezhiyi/project_profiles/case_catalog.json
    docker compose -p wenye_ai --env-file .env ps
    curl -fsS http://127.0.0.1:8080/api/v1/cases

该流程只会更新 manifest 中已授权项目档案的知识条目，不会导入文献空目录、待补充索引、内部访谈或统计结果。更新前应保留服务器端 `.env`、`storage/` 和数据库卷，不要执行 `docker compose down -v`。

注意：`scripts/package_deploy.ps1` 默认按项目目录递归复制文件；manifest 中标记为停用/受限的资源虽然不会被 `import_knowledge.py` 启用，但可能仍以原文件形式进入部署压缩包。上传前应逐项复核压缩包内容；未经授权的访谈、问卷原始数据和附件不得发送到云端。

scripts/migrate.py 当前调用 SQLAlchemy Base.metadata.create_all()，并执行幂等的增量兼容迁移。此次资料逻辑删除新增 `sources.deleted_at`（可空）及索引；已有 PostgreSQL/SQLite 数据库会通过 `ALTER TABLE ... ADD COLUMN` 补齐，不删除资料、不重建数据卷。项目目前没有 Alembic 版本迁移文件；后续较复杂的结构变更仍应补充正式的 Alembic revision，并在生产更新前执行迁移。

检查状态和日志：

    docker compose -p wenye_ai --env-file .env ps
    docker compose -p wenye_ai --env-file .env logs --tail=100 api
    docker compose -p wenye_ai --env-file .env logs --tail=100 worker
    docker compose -p wenye_ai --env-file .env logs --tail=100 frontend
    docker compose -p wenye_ai --env-file .env exec api python scripts/check_db.py

只有 frontend 绑定了宿主机回环地址。API、PostgreSQL 和 Redis 没有 ports 配置，不应通过公网访问。

## PostgreSQL 知识库导入错误的最小修复

如果正式导入出现 `knowledge_entries_resource_id_fkey` 或类似父表资源不存在错误，只需同步本次修复的两个 Python 文件，不需要重新部署前端、PostgreSQL 或 Redis。修复内容是在 `autoflush=False` 下先 `flush()` 新建的 `knowledge_resources` 父记录，再写入 `knowledge_entries`，并在异常时回滚整个事务。

Windows PowerShell：

    scp .\app\knowledge\service.py ubuntu@SERVER_IP:/home/ubuntu/apps/wenye_ai/app/knowledge/service.py
    scp .\app\core\database.py ubuntu@SERVER_IP:/home/ubuntu/apps/wenye_ai/app/core/database.py
    ssh ubuntu@SERVER_IP

Ubuntu 服务器：

    set -euo pipefail
    cd /home/ubuntu/apps/wenye_ai
    docker compose -p wenye_ai --env-file .env build api worker
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/migrate.py
    docker compose -p wenye_ai --env-file .env up -d --no-deps api worker
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --dry-run
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --mode all
    docker compose -p wenye_ai --env-file .env ps

该流程不修改 `.env`，不删除数据库卷，不执行 `docker compose down -v`。如果 dry-run 或正式导入失败，应停止后续操作并检查 API 容器日志；事务失败会自动 rollback，不会提交半套知识条目。

## 资料逻辑删除的增量更新

本轮新增 `DELETE /api/v1/projects/{project_id}/sources/{source_id}`。接口只接受服务端会话对应用户所属项目的用户上传资料；仅在显式本地开发模式下才兼容 `X-User-ID`，生产模式会拒绝该身份头，不会删除专业知识库或百街知遗案例资源。删除只写入 `sources.deleted_at`，原始文件仍保留在受控 `storage/`；资料列表、项目统计、版本/原文/证据/下载、关键词检索和访谈归纳都会排除已删除资料。正在排队或运行的处理任务会标记为 `CANCELLED/SOURCE_DELETED`，Worker 在解析开始及写入结果前再次检查删除状态。

更新后的 Windows PowerShell 命令（不上传 `.env`）：

    scp .\wenye_ai_deploy.zip ubuntu@SERVER_IP:/home/ubuntu/
    ssh ubuntu@SERVER_IP

服务器端命令：

    set -euo pipefail
    cd /home/ubuntu/apps/wenye_ai
    unzip -q -o /home/ubuntu/wenye_ai_deploy.zip
    rm -f /home/ubuntu/wenye_ai_deploy.zip
    docker compose -p wenye_ai --env-file .env config
    docker compose -p wenye_ai --env-file .env build api worker frontend
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/migrate.py
    docker compose -p wenye_ai --env-file .env up -d --no-deps api worker frontend
    docker compose -p wenye_ai --env-file .env ps
    curl -fsS http://127.0.0.1:8080/api/v1/health

使用脱敏测试资料验收删除：先按“资料上传测试”创建项目并上传文件，调用 `DELETE` 后确认项目资料列表为空、对应版本接口返回 404；不要在云端验收中使用真实未脱敏调查资料。整个过程保留 `.env`、`storage/` 和 PostgreSQL/Redis 命名卷，不执行 `docker compose down -v`。

## 五、SSH 隧道和基础检查

在 Windows PowerShell 新开窗口：

    ssh -N -L 8080:127.0.0.1:8080 ubuntu@SERVER_IP

保持该窗口运行，然后打开 http://127.0.0.1:8080/。

服务器端检查：

    curl -fsS http://127.0.0.1:8080/api/v1/health
    docker stats --no-stream
    free -h
    df -h
    docker system df

2 GB 内存服务器的 Compose 配置已经限制各容器的内存与 CPU；Redis 使用 AOF 和 96 MB 上限，PostgreSQL 使用 40 个连接和 64 MB shared buffers，Celery 并发数为 1。分析/报告重型任务默认全站并发 1、单用户并发 1，超时 900 秒、最多重试 2 次；容器日志按 10 MB、3 个文件轮转。

## 六、DeepSeek 和业务测试

模型请求测试：

    curl -fsS http://127.0.0.1:8080/api/v1/research-design \
      -H 'Content-Type: application/json' \
      -d '{"message":"请用三句话说明如何设计社区治理半结构化访谈"}'

当前 API 使用 OpenAI 兼容的 /chat/completions 协议，LLM_BASE_URL 应填到 /v1，不要重复填写 /chat/completions。

基础业务测试：

    project_json=$(curl -fsS http://127.0.0.1:8080/api/v1/projects \
      -H 'Content-Type: application/json' \
      -d '{"name":"部署验收项目","topic":"社区治理"}')
    project_id=$(printf '%s' "$project_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["project_id"])')
    session_json=$(curl -fsS http://127.0.0.1:8080/api/v1/chat/sessions \
      -H 'Content-Type: application/json' \
      -d "{\"project_id\":\"$project_id\",\"title\":\"部署验收\"}")
    session_id=$(printf '%s' "$session_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["session_id"])')
    curl -fsS "http://127.0.0.1:8080/api/v1/chat/sessions/$session_id/messages" \
      -H 'Content-Type: application/json' \
      -d '{"message":"如何设计一份社区治理访谈提纲？"}'

资料上传测试使用脱敏文本：

    printf '受访者认为社区服务需要更清晰的反馈渠道。\n' > /tmp/wenye_smoke.txt
    curl -fsS "http://127.0.0.1:8080/api/v1/projects/$project_id/sources" \
      -F 'file=@/tmp/wenye_smoke.txt' \
      -F 'source_type=interview' \
      -F 'title=部署验收访谈'

当前版本已提供邮箱注册/验证、Argon2id 密码哈希、服务端会话 Cookie、CSRF、普通用户/管理员角色、用户/项目资料隔离、全站/用户额度和异步分析任务。生产上线前仍应保持公开注册关闭，配置 HTTPS、SMTP、PostgreSQL 和 Redis，按 [`docs/AUTH_AND_SECURITY.md`](AUTH_AND_SECURITY.md) 初始化首个管理员并完成双账号浏览器验收；本轮未直接连接腾讯云。综合验收记录见 [`docs/PRE_RELEASE_ACCEPTANCE.md`](PRE_RELEASE_ACCEPTANCE.md)。

## 七、本轮资料详情和访谈归纳接口

本轮新增的接口均执行当前用户及项目资料权限检查：

    GET /api/v1/source-versions/{source_version_id}/segments?page=1&page_size=20&query=
    GET /api/v1/source-versions/{source_version_id}/tasks
    GET /api/v1/evidence/{evidence_id}
    DELETE /api/v1/projects/{project_id}/sources/{source_id}

专业知识和案例接口：

    GET /api/v1/knowledge/resources
    GET /api/v1/knowledge/search?kind=dialect&query=倾偈
    GET /api/v1/knowledge/entries/{entry_id}
    POST /api/v1/cases/{case_id}/search
    GET /api/v1/cases/{case_id}/resources

访谈归纳、主题分析和多份访谈对照会读取当前项目选定资料的最新已就绪版本；短文本全文分析，长文本按完整片段分批分析后综合。模型失败会返回明确的 `error_code`，不会把关键词检索片段伪装成分析结论。本轮新增 `knowledge_resources` 和 `knowledge_entries` 两张表；现有数据库用 `scripts/migrate.py` 只会新增缺失表，不删除数据。生产更新前仍应先备份 PostgreSQL；后续需要修改已有字段时应使用正式 Alembic revision。

研究分析与成果中心的新增接口、数据口径和本地验收记录见 [`RESEARCH_ANALYSIS_ARTIFACTS.md`](RESEARCH_ANALYSIS_ARTIFACTS.md)。如只需要服务器增量更新，可在 Windows 本地执行：

    .\scripts\package_update.ps1

该脚本生成 `wenye_ai_update.zip`，仅包含 app、frontend/src、测试、文档、脚本和依赖/Compose 配置，不包含 `.env`、storage、数据库、缓存、node_modules、frontend/dist 或生产密钥。上传增量包后仍按备份、`docker compose config`、`migrate.py`、重建 api/frontend/worker、健康检查的顺序执行；不要执行 `docker compose down -v`。

## 八、备份和更新

备份前加载服务器 .env，不要把 .env 写入备份包：

    cd /home/ubuntu/apps/wenye_ai
    set -a
    . ./.env
    set +a
    mkdir -p backups
    docker compose -p wenye_ai --env-file .env exec -T postgres \
      pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" | gzip > "backups/postgres_$(date +%Y%m%d_%H%M%S).sql.gz"
    tar -czf "backups/storage_$(date +%Y%m%d_%H%M%S).tar.gz" storage resources

更新代码时先备份，然后上传新包并覆盖代码文件，保留 .env、storage、resources：

    docker compose -p wenye_ai --env-file .env build
    docker compose -p wenye_ai --env-file .env run --rm api python scripts/migrate.py
    docker compose -p wenye_ai --env-file .env up -d
    docker compose -p wenye_ai --env-file .env ps

资源增量更新时不要采用会删除 resources 的 rsync。推荐：

    scp .\resources\knowledge\dialect\01地域方言词汇表.md ubuntu@SERVER_IP:/home/ubuntu/apps/wenye_ai/resources/knowledge/dialect/
    ssh ubuntu@SERVER_IP "cd /home/ubuntu/apps/wenye_ai && docker compose -p wenye_ai --env-file .env run --rm api python scripts/import_knowledge.py --mode dialect"

若导入报告异常，保留旧数据库记录，恢复备份的 Markdown 后重新执行导入；不要执行 `docker compose down -v`。

不要执行 docker compose down -v，否则会删除 PostgreSQL 和 Redis 命名卷。

## 九、无法在服务器构建时的 Linux amd64 方案

在有 Docker Buildx 的本地环境执行：

    docker buildx build --platform linux/amd64 -f Dockerfile -t wenye_ai-api:local --load .
    docker buildx build --platform linux/amd64 -f frontend/Dockerfile -t wenye_ai-frontend:local --load .
    docker save wenye_ai-api:local wenye_ai-frontend:local | gzip > wenye_ai_images_linux_amd64.tar.gz
    scp .\wenye_ai_images_linux_amd64.tar.gz ubuntu@SERVER_IP:/home/ubuntu/

服务器执行：

    docker load < /home/ubuntu/wenye_ai_images_linux_amd64.tar.gz

然后把 docker-compose.yml 中 api 和 frontend 的 build 部分替换为对应的 image，再运行 docker compose up -d。PostgreSQL 和 Redis 仍由服务器直接拉取小型官方镜像；如果服务器也无法拉取基础镜像，需要单独保存并导入这两个镜像。
